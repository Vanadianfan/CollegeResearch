"""Shared SQLAlchemy engine, SQLite PRAGMA, and DDL helper utilities."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy import URL, Connection, Engine, create_engine, event
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import DDLElement
from sqlalchemy.sql.elements import ClauseElement
from sqlalchemy.sql.selectable import Executable

_SAFE_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _validate_pragma_identifier(value: str) -> str:
    if not _SAFE_IDENTIFIER_RE.match(value):
        raise ValueError(f"invalid SQLite PRAGMA identifier: {value!r}")
    return value


class PragmaRead(Executable, ClauseElement):
    """SQLite PRAGMA query construct compiled through SQLAlchemy."""

    inherit_cache = False

    def __init__(self, name: str) -> None:
        self.name = _validate_pragma_identifier(name)


@compiles(PragmaRead, "sqlite")
def _compile_pragma_read(element: PragmaRead, compiler: Any, **kw: Any) -> str:
    return f"PRAGMA {element.name}"


class PragmaSet(Executable, ClauseElement):
    """SQLite PRAGMA assignment construct compiled through SQLAlchemy."""

    inherit_cache = False

    def __init__(self, name: str, value: int | str) -> None:
        self.name = _validate_pragma_identifier(name)
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            raise TypeError(f"unsupported SQLite PRAGMA value: {value!r}")
        if isinstance(value, str):
            _validate_pragma_identifier(value)
        self.value = value


@compiles(PragmaSet, "sqlite")
def _compile_pragma_set(element: PragmaSet, compiler: Any, **kw: Any) -> str:
    return f"PRAGMA {element.name} = {element.value}"


class AddColumn(DDLElement):
    """SQLite ALTER TABLE ... ADD COLUMN DDL construct for schema evolution."""

    inherit_cache = False

    def __init__(
        self,
        column: sa.Column[Any],
        *,
        check: sa.ColumnElement[bool] | None = None,
    ) -> None:
        self.column = column
        self.check = check


@compiles(AddColumn, "sqlite")
def _compile_add_column(element: AddColumn, compiler: Any, **kw: Any) -> str:
    table_name = compiler.preparer.format_table(element.column.table)
    col_spec = compiler.get_column_specification(element.column)
    if element.check is not None:
        check_expr = compiler.sql_compiler.process(
            element.check,
            include_table=False,
            literal_binds=True,
        )
        col_spec = f"{col_spec} CHECK ({check_expr})"
    return f"ALTER TABLE {table_name} ADD COLUMN {col_spec}"


class RenameColumn(DDLElement):
    """SQLite ALTER TABLE ... RENAME COLUMN ... TO ... DDL construct."""

    inherit_cache = False

    def __init__(self, table: sa.Table, old_name: str, new_name: str) -> None:
        self.table = table
        self.old_name = _validate_pragma_identifier(old_name)
        self.new_name = _validate_pragma_identifier(new_name)


@compiles(RenameColumn, "sqlite")
def _compile_rename_column(element: RenameColumn, compiler: Any, **kw: Any) -> str:
    table_name = compiler.preparer.format_table(element.table)
    old_col = compiler.preparer.quote(element.old_name)
    new_col = compiler.preparer.quote(element.new_name)
    return f"ALTER TABLE {table_name} RENAME COLUMN {old_col} TO {new_col}"


class DropColumn(DDLElement):
    """SQLite ALTER TABLE ... DROP COLUMN ... DDL construct."""

    inherit_cache = False

    def __init__(self, table: sa.Table, column_name: str) -> None:
        self.table = table
        self.column_name = _validate_pragma_identifier(column_name)


@compiles(DropColumn, "sqlite")
def _compile_drop_column(element: DropColumn, compiler: Any, **kw: Any) -> str:
    table_name = compiler.preparer.format_table(element.table)
    col_name = compiler.preparer.quote(element.column_name)
    return f"ALTER TABLE {table_name} DROP COLUMN {col_name}"


def get_user_version(connection: Connection) -> int:
    """Return SQLite PRAGMA user_version for an active SQLAlchemy connection."""
    return int(connection.execute(PragmaRead("user_version")).scalar_one())


def set_user_version(connection: Connection, version: int) -> None:
    """Set SQLite PRAGMA user_version on an active SQLAlchemy connection."""
    connection.execute(PragmaSet("user_version", int(version)))


def check_foreign_keys(connection: Connection) -> list[tuple[Any, ...]]:
    """Run SQLite PRAGMA foreign_key_check and return any violation rows."""
    return [tuple(row) for row in connection.execute(PragmaRead("foreign_key_check")).all()]


def create_sqlite_engine(
    path: str | Path,
    *,
    readonly: bool = False,
    foreign_keys: bool = False,
    build_pragmas: bool = False,
) -> Engine:
    """Create a NullPool SQLAlchemy Engine for a local SQLite database file."""
    database_path = Path(path).expanduser().resolve()
    if readonly:
        url = URL.create(
            "sqlite",
            database=database_path.as_uri(),
            query={"mode": "ro", "uri": "true"},
        )
    else:
        url = URL.create("sqlite", database=str(database_path))

    engine = create_engine(url, poolclass=NullPool)

    if foreign_keys or build_pragmas:

        @event.listens_for(engine, "connect")
        def _configure_sqlite_connection(dbapi_connection: Any, _record: Any) -> None:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys = ON")
                if build_pragmas:
                    # Keep all pages in the temporary file so atomic os.replace
                    # never leaves WAL/SHM sidecar files behind.
                    cursor.execute("PRAGMA journal_mode = DELETE")
                    cursor.execute("PRAGMA synchronous = NORMAL")
            finally:
                cursor.close()

    return engine
