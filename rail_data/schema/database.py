"""Read-only SQLAlchemy connection, compatibility checks, and row conversion helpers."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import fields
from pathlib import Path
from typing import Any, TypeVar, cast

from sqlalchemy import Connection, Row, inspect, select

from shared.db import create_sqlite_engine, get_user_version

from .models import TABLE_MODELS
from .records import (
    REQUIRED_TABLES,
    SCHEMA_VERSION,
    TABLE_RECORD_TYPES,
    DatabaseRecord,
)

RecordT = TypeVar("RecordT", bound=DatabaseRecord)


class SchemaMismatchError(ValueError):
    """Raised when a database does not match this downstream schema."""


def column_names(record_type: type[DatabaseRecord]) -> tuple[str, ...]:
    """Return the persisted column names for a record type in DB order."""

    return tuple(field.name for field in fields(record_type))


def validate_database_schema(connection: Connection) -> None:
    """Check schema version, required tables, and exact ordered columns."""

    problems: list[str] = []
    actual_version = get_user_version(connection)
    if actual_version != SCHEMA_VERSION:
        problems.append(
            f"schema version is {actual_version}; expected {SCHEMA_VERSION}"
        )

    inspector = inspect(connection)
    actual_tables = set(inspector.get_table_names())
    missing_tables = sorted(REQUIRED_TABLES - actual_tables)
    if missing_tables:
        problems.append(f"missing tables: {', '.join(missing_tables)}")

    for table_name, record_type in TABLE_RECORD_TYPES.items():
        if table_name not in actual_tables:
            continue
        actual_columns = tuple(
            col["name"] for col in inspector.get_columns(table_name)
        )
        expected_columns = column_names(record_type)
        if actual_columns != expected_columns:
            problems.append(
                f"{table_name} columns are {actual_columns!r}; "
                f"expected {expected_columns!r}"
            )

    if problems:
        raise SchemaMismatchError("; ".join(problems))


def connect_database(
    path: str | Path,
    *,
    validate: bool = True,
) -> Connection:
    """Open an existing railway DB read-only via SQLAlchemy."""

    database_path = Path(path).expanduser().resolve()
    if not database_path.is_file():
        raise FileNotFoundError(f"database not found: {database_path}")

    engine = create_sqlite_engine(
        database_path,
        readonly=True,
        foreign_keys=True,
    )
    connection = engine.connect()
    try:
        if validate:
            validate_database_schema(connection)
    except Exception:
        connection.close()
        raise
    return connection


def row_to_record(
    record_type: type[RecordT],
    row: Row[Any] | Mapping[str, object],
) -> RecordT:
    """Convert a SQLAlchemy Row or mapping into one schema record."""

    mapping: Mapping[str, object] = row._mapping if isinstance(row, Row) else row
    names = column_names(record_type)
    try:
        values = {name: mapping[name] for name in names}
    except (IndexError, KeyError) as error:
        raise SchemaMismatchError(
            f"row does not provide every column for {record_type.__name__}"
        ) from error
    # The concrete dataclass and its keyword names are both selected at runtime.
    # Express that dynamic constructor boundary without weakening RecordT for callers.
    constructor = cast(Callable[..., RecordT], record_type)
    return constructor(**values)


def iter_table_records(
    connection: Connection,
    table_name: str,
) -> Iterator[DatabaseRecord]:
    """Yield all rows of a declared table as typed records without buffering."""

    try:
        record_type = TABLE_RECORD_TYPES[table_name]
        model_type = TABLE_MODELS[table_name]
    except KeyError as error:
        raise ValueError(f"unknown schema table: {table_name}") from error

    names = column_names(record_type)
    stmt = select(*(getattr(model_type, name) for name in names))
    for row in (
        connection.execution_options(stream_results=True).execute(stmt).mappings()
    ):
        yield row_to_record(record_type, row)
