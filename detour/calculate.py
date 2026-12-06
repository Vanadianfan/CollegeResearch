"""detour/calculate.py - 全駅間最短時間経路計算・保存モジュール（迂回コスト前処理）"""

from __future__ import annotations

import argparse
import heapq
import time
from collections.abc import Iterable
from pathlib import Path

from sqlalchemy import Connection, Index
from sqlalchemy.dialects.sqlite import INTEGER, REAL
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from shared.console import (
    clear_progress,
    print_dim,
    print_done,
    print_task_header,
    render_progress,
)
from shared.db import create_sqlite_engine
from shared.pathfinding import RailwayGraph

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = PROJECT_ROOT / "rail_network.sqlite"


class DetourBase(DeclarativeBase):
    """Declarative base for detour preprocessing tables."""


class StationShortestPath(DetourBase):
    __tablename__ = "station_shortest_path"

    from_station_id: Mapped[int] = mapped_column(INTEGER, primary_key=True)
    to_station_id: Mapped[int] = mapped_column(INTEGER, primary_key=True)
    cost_s: Mapped[float] = mapped_column(REAL, nullable=False)

    __table_args__ = (
        Index("idx_station_shortest_path_from", from_station_id),
        Index("idx_station_shortest_path_to", to_station_id),
    )


def ensure_shortest_path_table(connection: Connection) -> None:
    """全駅間の最短経路コストを保持する station_shortest_path テーブルを生成する。"""
    DetourBase.metadata.create_all(connection)
    connection.commit()


def calculate_all_shortest_paths(
    db_path: Path | str = DEFAULT_DB,
    source_station_ids: Iterable[int] | None = None,
    limit: int | None = None,
    batch_size: int = 50000,
    region: str | None = None,
) -> int:
    """
    全駅間の最短時間経路コストを算出し、station_shortest_path テーブルへ一括保存する。
    """
    db_file = Path(db_path).resolve()
    print_task_header(
        "最短時間経路コスト算出 (detour.calculate)",
        f"{db_file.name} / region={region or 'all'}",
    )

    upsert_stmt = sqlite_insert(StationShortestPath)
    upsert_stmt = upsert_stmt.on_conflict_do_update(
        index_elements=[
            StationShortestPath.from_station_id,
            StationShortestPath.to_station_id,
        ],
        set_={"cost_s": upsert_stmt.excluded.cost_s},
    )

    engine = create_sqlite_engine(db_file)
    try:
        with engine.connect() as con:
            ensure_shortest_path_table(con)
            graph = RailwayGraph(con, region=region)

            all_nodes = list(graph.adj.keys())
            if source_station_ids is not None:
                sources = [s for s in source_station_ids if s in graph.adj]
            else:
                sources = all_nodes

            if limit is not None:
                sources = sources[:limit]

            total_sources = len(sources)
            print_dim(f"  対象出発ノード: {total_sources:,} 件")

            inserted_count = 0
            batch: list[dict[str, object]] = []
            start_time = time.time()
            report_interval = max(1, total_sources // 20)

            for idx, s in enumerate(sources):
                if idx > 0 and idx % report_interval == 0:
                    elapsed = time.time() - start_time
                    if elapsed >= 2.0:
                        render_progress(idx, total_sources, elapsed)

                # Single-source Dijkstra
                dist: dict[int, float] = {s: 0.0}
                heap: list[tuple[float, int]] = [(0.0, s)]
                while heap:
                    d, u = heapq.heappop(heap)
                    if d > dist.get(u, float("inf")):
                        continue
                    for v, cost, _, _ in graph.adj.get(u, ()):
                        alt = d + cost
                        if alt < dist.get(v, float("inf")):
                            dist[v] = alt
                            heapq.heappush(heap, (alt, v))

                for target, cost in dist.items():
                    batch.append(
                        {
                            "from_station_id": s,
                            "to_station_id": target,
                            "cost_s": round(cost, 2),
                        }
                    )

                if len(batch) >= batch_size:
                    con.execute(upsert_stmt, batch)
                    con.commit()
                    inserted_count += len(batch)
                    batch.clear()

            if batch:
                con.execute(upsert_stmt, batch)
                con.commit()
                inserted_count += len(batch)
                batch.clear()

            clear_progress()
            total_time = time.time() - start_time
            print_done(f"最短経路コスト保存完了: {inserted_count:,} 件 ({total_time:.2f}s)")
            return inserted_count
    finally:
        engine.dispose()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="全駅間の最短時間経路コストを計算し、SQLiteに保存します。")
    parser.add_argument("--database", type=Path, default=DEFAULT_DB, help="SQLite データベースパス")
    parser.add_argument("--limit", type=int, default=None, help="計算対象とする出発駅数の上限（テスト用）")
    parser.add_argument("--region", choices=["all", "tokyo", "kinki"], default="all", help="計算対象地域（all / tokyo / kinki）")
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    calculate_all_shortest_paths(
        db_path=args.database,
        limit=args.limit,
        region=None if args.region == "all" else args.region,
    )
