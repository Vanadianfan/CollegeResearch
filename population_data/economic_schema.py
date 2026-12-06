"""Read-only downstream contract and SQLAlchemy models for economic_mesh.sqlite."""

from __future__ import annotations

from dataclasses import dataclass, fields
from pathlib import Path

from sqlalchemy import CheckConstraint, Connection, Index, func, inspect
from sqlalchemy.dialects.sqlite import INTEGER, REAL, TEXT
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from shared.db import create_sqlite_engine, get_user_version

ECONOMIC_SCHEMA_VERSION = 1


class EconomicBase(DeclarativeBase):
    """Declarative base for ``economic_mesh.sqlite`` tables."""


class EconomicMetadata(EconomicBase):
    __tablename__ = "metadata"

    key: Mapped[str] = mapped_column(TEXT, primary_key=True)
    value: Mapped[str] = mapped_column(TEXT, nullable=False)


class EconomicMesh(EconomicBase):
    __tablename__ = "economic_mesh"

    mesh_code: Mapped[str] = mapped_column(TEXT, primary_key=True)
    primary_mesh_code: Mapped[str] = mapped_column(TEXT, nullable=False)
    employees: Mapped[int] = mapped_column(INTEGER, nullable=False)
    west_lon: Mapped[float] = mapped_column(REAL, nullable=False)
    south_lat: Mapped[float] = mapped_column(REAL, nullable=False)
    east_lon: Mapped[float] = mapped_column(REAL, nullable=False)
    north_lat: Mapped[float] = mapped_column(REAL, nullable=False)

    __table_args__ = (
        CheckConstraint(func.length(mesh_code) == 9),
        CheckConstraint(func.length(primary_mesh_code) == 4),
        CheckConstraint(employees >= 0),
        CheckConstraint(west_lon < east_lon),
        CheckConstraint(south_lat < north_lat),
        Index("idx_economic_mesh_primary", primary_mesh_code),
        Index("idx_economic_mesh_employees", employees),
    )


@dataclass(frozen=True, slots=True)
class EconomicMeshRecord:
    mesh_code: str
    primary_mesh_code: str
    employees: int
    west_lon: float
    south_lat: float
    east_lon: float
    north_lat: float


ECONOMIC_MESH_COLUMNS = tuple(field.name for field in fields(EconomicMeshRecord))


class EconomicSchemaMismatchError(ValueError):
    """Raised when an economic mesh database does not match this contract."""


def validate_economic_database_schema(connection: Connection) -> None:
    problems: list[str] = []
    version = get_user_version(connection)
    if version != ECONOMIC_SCHEMA_VERSION:
        problems.append(
            f"schema version is {version}; expected {ECONOMIC_SCHEMA_VERSION}"
        )
    inspector = inspect(connection)
    if not inspector.has_table("economic_mesh"):
        problems.append("missing table: economic_mesh")
    else:
        actual_columns = tuple(
            col["name"] for col in inspector.get_columns("economic_mesh")
        )
        if actual_columns != ECONOMIC_MESH_COLUMNS:
            problems.append(
                f"economic_mesh columns are {actual_columns!r}; "
                f"expected {ECONOMIC_MESH_COLUMNS!r}"
            )
    if problems:
        raise EconomicSchemaMismatchError("; ".join(problems))


def connect_economic_database(
    path: str | Path,
    *,
    validate: bool = True,
) -> Connection:
    database_path = Path(path).expanduser().resolve()
    if not database_path.is_file():
        raise FileNotFoundError(
            f"economic mesh database not found: {database_path}"
        )
    engine = create_sqlite_engine(database_path, readonly=True)
    connection = engine.connect()
    try:
        if validate:
            validate_economic_database_schema(connection)
    except Exception:
        connection.close()
        raise
    return connection
