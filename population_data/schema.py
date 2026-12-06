"""Read-only downstream contract and SQLAlchemy models for population_mesh.sqlite."""

from __future__ import annotations

from dataclasses import dataclass, fields
from pathlib import Path

from sqlalchemy import CheckConstraint, Connection, Index, func, inspect
from sqlalchemy.dialects.sqlite import INTEGER, REAL, TEXT
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from shared.db import create_sqlite_engine, get_user_version

POPULATION_SCHEMA_VERSION = 1


class PopulationBase(DeclarativeBase):
    """Declarative base for ``population_mesh.sqlite`` tables."""


class PopulationMetadata(PopulationBase):
    __tablename__ = "metadata"

    key: Mapped[str] = mapped_column(TEXT, primary_key=True)
    value: Mapped[str] = mapped_column(TEXT, nullable=False)


class PopulationMesh(PopulationBase):
    __tablename__ = "population_mesh"

    mesh_code: Mapped[str] = mapped_column(TEXT, primary_key=True)
    primary_mesh_code: Mapped[str] = mapped_column(TEXT, nullable=False)
    population: Mapped[int] = mapped_column(INTEGER, nullable=False)
    disclosure_status: Mapped[int] = mapped_column(INTEGER, nullable=False)
    aggregation_target_mesh_code: Mapped[str | None] = mapped_column(TEXT)
    aggregated_mesh_codes: Mapped[str | None] = mapped_column(TEXT)
    west_lon: Mapped[float] = mapped_column(REAL, nullable=False)
    south_lat: Mapped[float] = mapped_column(REAL, nullable=False)
    east_lon: Mapped[float] = mapped_column(REAL, nullable=False)
    north_lat: Mapped[float] = mapped_column(REAL, nullable=False)

    __table_args__ = (
        CheckConstraint(func.length(mesh_code) == 10),
        CheckConstraint(func.length(primary_mesh_code) == 4),
        CheckConstraint(population >= 0),
        CheckConstraint(disclosure_status.in_((0, 1, 2))),
        CheckConstraint(west_lon < east_lon),
        CheckConstraint(south_lat < north_lat),
        Index("idx_population_mesh_primary", primary_mesh_code),
        Index("idx_population_mesh_population", population),
    )


@dataclass(frozen=True, slots=True)
class PopulationMeshRecord:
    mesh_code: str
    primary_mesh_code: str
    population: int
    disclosure_status: int
    aggregation_target_mesh_code: str | None
    aggregated_mesh_codes: str | None
    west_lon: float
    south_lat: float
    east_lon: float
    north_lat: float


POPULATION_MESH_COLUMNS = tuple(
    field.name for field in fields(PopulationMeshRecord)
)


class PopulationSchemaMismatchError(ValueError):
    """Raised when a population database does not match this contract."""


def validate_database_schema(connection: Connection) -> None:
    problems: list[str] = []
    version = get_user_version(connection)
    if version != POPULATION_SCHEMA_VERSION:
        problems.append(
            f"schema version is {version}; expected {POPULATION_SCHEMA_VERSION}"
        )
    inspector = inspect(connection)
    if not inspector.has_table("population_mesh"):
        problems.append("missing table: population_mesh")
    else:
        actual_columns = tuple(
            col["name"] for col in inspector.get_columns("population_mesh")
        )
        if actual_columns != POPULATION_MESH_COLUMNS:
            problems.append(
                f"population_mesh columns are {actual_columns!r}; "
                f"expected {POPULATION_MESH_COLUMNS!r}"
            )
    if problems:
        raise PopulationSchemaMismatchError("; ".join(problems))


def connect_database(
    path: str | Path,
    *,
    validate: bool = True,
) -> Connection:
    database_path = Path(path).expanduser().resolve()
    if not database_path.is_file():
        raise FileNotFoundError(
            f"population database not found: {database_path}"
        )
    engine = create_sqlite_engine(database_path, readonly=True)
    connection = engine.connect()
    try:
        if validate:
            validate_database_schema(connection)
    except Exception:
        connection.close()
        raise
    return connection
