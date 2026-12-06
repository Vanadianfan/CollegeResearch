"""Read and validate the official e-Stat T001162 ZIP archives."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from rail_data.paths import ECONOMIC_EMPLOYEES_FIELD, ECONOMIC_STATS_ID

STATS_ID = ECONOMIC_STATS_ID
EMPLOYEES_FIELD = ECONOMIC_EMPLOYEES_FIELD
EXPECTED_PREFIX = f"tbl{STATS_ID}H"
ARCHIVE_PATTERN = re.compile(rf"^tbl{STATS_ID}H(?P<code>\d{{4}})\.zip$")


@dataclass(frozen=True, slots=True)
class RawEconomicMesh:
    mesh_code: str
    employees: int
    source_archive: str


def economic_archives(raw_root: Path) -> list[Path]:
    root = raw_root.expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(
            f"経済センサスメッシュの保存先が見つかりません: {root}\n"
            "shared/scripts/download_economic_data.py を先に実行してください。"
        )
    archives = sorted(path for path in root.glob(f"{EXPECTED_PREFIX}*.zip"))
    if not archives:
        raise FileNotFoundError(f"{root} に {EXPECTED_PREFIX}*.zip がありません。")
    return archives


def iter_economic_archive_rows(archive: Path) -> Iterator[RawEconomicMesh]:
    match = ARCHIVE_PATTERN.fullmatch(archive.name)
    if match is None:
        raise ValueError(f"経済センサスメッシュ ZIP の名前が不正です: {archive.name}")
    primary_code = match.group("code")
    if not zipfile.is_zipfile(archive):
        raise ValueError(f"有効な ZIP ではありません: {archive}")

    expected_member = f"{archive.stem}.txt"
    with zipfile.ZipFile(archive) as zipped:
        members = [item for item in zipped.infolist() if not item.is_dir()]
        if len(members) != 1 or members[0].filename != expected_member:
            raise ValueError(
                f"{archive.name}: {expected_member} だけを含む必要があります。"
            )
        with zipped.open(members[0]) as binary:
            text = io.TextIOWrapper(binary, encoding="cp932", newline="")
            reader = csv.DictReader(text)
            required = {"KEY_CODE", EMPLOYEES_FIELD}
            actual = set(reader.fieldnames or ())
            missing = required - actual
            if missing:
                raise ValueError(
                    f"{archive.name}: 必要列がありません: {sorted(missing)}"
                )
            for row_no, row in enumerate(reader, start=2):
                mesh_code = (row.get("KEY_CODE") or "").strip()
                if not mesh_code:
                    # The official file has a second, Japanese-title header row.
                    continue
                if (
                    len(mesh_code) != 9
                    or not mesh_code.isdigit()
                    or not mesh_code.startswith(primary_code)
                ):
                    raise ValueError(
                        f"{archive.name}:{row_no}: KEY_CODE が不正です: "
                        f"{mesh_code!r}"
                    )
                raw_employees = (row.get(EMPLOYEES_FIELD) or "").strip()
                if not raw_employees.isdigit():
                    raise ValueError(
                        f"{archive.name}:{row_no}: {EMPLOYEES_FIELD} が"
                        f"非負整数ではありません: {raw_employees!r}"
                    )
                yield RawEconomicMesh(
                    mesh_code=mesh_code,
                    employees=int(raw_employees),
                    source_archive=archive.name,
                )


def iter_economic_rows(raw_root: Path) -> Iterator[RawEconomicMesh]:
    for archive in economic_archives(raw_root):
        yield from iter_economic_archive_rows(archive)
