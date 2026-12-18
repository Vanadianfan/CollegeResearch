"""無監督車站類型化分群核心（於 PCA 主軸空間上執行 K-means 與 Ward 穩健性對照）。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.optimize import linear_sum_assignment
from sklearn.cluster import AgglomerativeClustering, KMeans
from sklearn.metrics import (
    adjusted_rand_score,
    calinski_harabasz_score,
    davies_bouldin_score,
    silhouette_score,
)
from sqlalchemy import Connection, bindparam, inspect, update

from analysis.common import (
    METRIC_ORDER,
    RegionDataset,
    build_feature_matrix,
    compute_percentile_ranks,
)
from analysis.pca import PCAResult, run_pca_analysis
from rail_data.schema import StationGroup
from shared.db import AddColumn

DEFAULT_K_RANGE: tuple[int, ...] = (3, 4, 5, 6, 7, 8)
PROFILE_RANK_METRICS: tuple[str, ...] = (
    "passengers",
    "residents",
    "employees",
    "betweenness",
    "harmonic",
    "efficiency_loss",
    "detour_ratio",
    "disconnect_ratio",
)


@dataclass(frozen=True)
class ClusterEvaluationRow:
    """單一群數 K 下之統計品質指標與跨演算法／跨特徵空間穩健性。"""

    k: int
    inertia: float
    silhouette_kmeans: float
    silhouette_ward: float
    calinski_harabasz: float
    davies_bouldin: float
    ari_kmeans_vs_ward: float
    ari_pca_vs_full: float
    min_cluster_size: int
    max_cluster_size: int


@dataclass(frozen=True)
class ClusterProfile:
    """單一車站類型群之統計畫像、代表車站與核心指標中位數。"""

    cluster_id: int
    size: int
    share_pct: float
    mean_pcs: dict[str, float]
    mean_ranks: dict[str, float]
    median_raw: dict[str, float]
    centroid_stations: tuple[str, ...]
    top_passenger_stations: tuple[str, ...]


@dataclass(frozen=True)
class ClusteringResult:
    """單一都市圈之完整分群評估與最終分群結果。"""

    region: str
    method: str  # "kmeans" | "ward"
    n_components: int
    pillar_balanced: bool
    chosen_k: int
    n_complete: int
    pca_result: PCAResult
    evaluations: tuple[ClusterEvaluationRow, ...]
    profiles: tuple[ClusterProfile, ...]
    assignments: pd.DataFrame


@dataclass(frozen=True)
class CrossRegionMatch:
    """東京圈與近畿圈車站類型之最優配對與剖面相似度。"""

    tokyo_cluster: int
    kinki_cluster: int
    cosine_similarity: float
    tokyo_share_pct: float
    kinki_share_pct: float


def _fit_kmeans(x: np.ndarray, k: int, random_state: int = 42) -> tuple[np.ndarray, float]:
    model = KMeans(n_clusters=k, n_init=30, random_state=random_state)
    labels = model.fit_predict(x)
    return labels, float(model.inertia_)


def _fit_ward(x: np.ndarray, k: int) -> np.ndarray:
    model = AgglomerativeClustering(n_clusters=k, linkage="ward")
    return model.fit_predict(x)


def evaluate_k_range(
    x_pca: np.ndarray,
    x_full: np.ndarray,
    *,
    k_range: Sequence[int] = DEFAULT_K_RANGE,
    random_state: int = 42,
) -> tuple[ClusterEvaluationRow, ...]:
    """掃描多個群數 K，評估分離度、緊湊度與跨演算法／跨空間一致性（ARI）。"""
    rows: list[ClusterEvaluationRow] = []
    n_samples = x_pca.shape[0]
    for k in k_range:
        if k < 2 or k >= n_samples:
            continue
        km_labels, inertia = _fit_kmeans(x_pca, k, random_state=random_state)
        ward_labels = _fit_ward(x_pca, k)
        full_km_labels, _ = _fit_kmeans(x_full, k, random_state=random_state)

        counts = np.bincount(km_labels, minlength=k)
        rows.append(
            ClusterEvaluationRow(
                k=k,
                inertia=inertia,
                silhouette_kmeans=float(silhouette_score(x_pca, km_labels)),
                silhouette_ward=float(silhouette_score(x_pca, ward_labels)),
                calinski_harabasz=float(calinski_harabasz_score(x_pca, km_labels)),
                davies_bouldin=float(davies_bouldin_score(x_pca, km_labels)),
                ari_kmeans_vs_ward=float(adjusted_rand_score(km_labels, ward_labels)),
                ari_pca_vs_full=float(adjusted_rand_score(km_labels, full_km_labels)),
                min_cluster_size=int(np.min(counts)),
                max_cluster_size=int(np.max(counts)),
            )
        )
    return tuple(rows)


def _order_clusters_by_pc1(labels: np.ndarray, pc_scores: np.ndarray) -> np.ndarray:
    """依各群平均 PC1（由高到低）重新編號為 1..K，讓群號具備一致語意順序。"""
    unique = np.unique(labels)
    order = sorted(
        unique,
        key=lambda cid: (
            -float(np.mean(pc_scores[labels == cid, 0])),
            -float(np.mean(pc_scores[labels == cid, 1])) if pc_scores.shape[1] > 1 else 0.0,
        ),
    )
    remap = {old: new_id for new_id, old in enumerate(order, start=1)}
    return np.array([remap[int(c)] for c in labels], dtype=int)


def run_clustering_analysis(
    dataset: RegionDataset,
    *,
    n_components: int = 3,
    pillar_balanced: bool = True,
    k: int = 6,
    method: str = "kmeans",
    k_range: Sequence[int] = DEFAULT_K_RANGE,
    random_state: int = 42,
    metrics: Sequence[str] = METRIC_ORDER,
) -> ClusteringResult:
    """於 PCA 主軸空間上執行車站分群並產出完整類型畫像與代表站。"""
    if method not in {"kmeans", "ward"}:
        raise ValueError(f"不支援的分群演算法：{method!r}")

    df = dataset.complete_groups
    metric_tuple = tuple(metrics)
    pca_res = run_pca_analysis(
        dataset,
        metrics=metric_tuple,
        pillar_balanced=pillar_balanced,
    )
    pc_cols = [f"PC{i + 1}" for i in range(n_components)]
    x_pca = pca_res.scores[pc_cols].to_numpy(dtype=float)
    x_full, _, _ = build_feature_matrix(
        df,
        metrics=metric_tuple,
        pillar_balanced=pillar_balanced,
    )

    eval_rows = evaluate_k_range(
        x_pca,
        x_full,
        k_range=k_range,
        random_state=random_state,
    )

    if method == "kmeans":
        raw_labels, _ = _fit_kmeans(x_pca, k, random_state=random_state)
    else:
        raw_labels = _fit_ward(x_pca, k)
    ordered_labels = _order_clusters_by_pc1(raw_labels, x_pca)

    ranks = compute_percentile_ranks(df, metric_tuple)
    assignments = pd.DataFrame(
        {
            "group_id": df["group_id"],
            "group_code": df["group_code"],
            "display_name": df["display_name"],
            "lines": df["lines"],
            "cluster_id": ordered_labels,
        }
    )
    for col in pc_cols:
        assignments[col] = pca_res.scores[col].to_numpy(dtype=float)
    for m in PROFILE_RANK_METRICS:
        assignments[m] = df[m].to_numpy(dtype=float)
        assignments[f"rank_{m}"] = ranks[m].to_numpy(dtype=float)

    profiles: list[ClusterProfile] = []
    n_total = len(df)
    for cid in range(1, k + 1):
        mask = ordered_labels == cid
        sub_df = assignments.loc[mask]
        sub_x = x_pca[mask]
        centroid = np.mean(sub_x, axis=0)
        dists = np.linalg.norm(sub_x - centroid[np.newaxis, :], axis=1)
        nearest_idx = np.argsort(dists)[:6]
        centroid_names = tuple(
            str(sub_df.iloc[i]["display_name"]) for i in nearest_idx
        )
        top_pax_names = tuple(
            str(name)
            for name in sub_df.sort_values("passengers", ascending=False)[
                "display_name"
            ].head(5)
        )
        mean_pcs = {
            col: float(np.mean(sub_df[col].to_numpy(dtype=float)))
            for col in pc_cols
        }
        mean_ranks = {
            m: float(np.mean(sub_df[f"rank_{m}"].to_numpy(dtype=float)))
            for m in PROFILE_RANK_METRICS
        }
        median_raw = {
            m: float(np.median(sub_df[m].to_numpy(dtype=float)))
            for m in PROFILE_RANK_METRICS
        }
        profiles.append(
            ClusterProfile(
                cluster_id=cid,
                size=int(np.sum(mask)),
                share_pct=(float(np.sum(mask)) / n_total) * 100.0,
                mean_pcs=mean_pcs,
                mean_ranks=mean_ranks,
                median_raw=median_raw,
                centroid_stations=centroid_names,
                top_passenger_stations=top_pax_names,
            )
        )

    return ClusteringResult(
        region=dataset.region,
        method=method,
        n_components=n_components,
        pillar_balanced=pillar_balanced,
        chosen_k=k,
        n_complete=n_total,
        pca_result=pca_res,
        evaluations=eval_rows,
        profiles=tuple(profiles),
        assignments=assignments,
    )


def match_clusters_across_regions(
    tokyo_res: ClusteringResult,
    kinki_res: ClusteringResult,
) -> tuple[CrossRegionMatch, ...]:
    """以各類型之 8 指標百分位畫像餘弦相似度進行最佳一對一跨都市圈對應。"""
    t_profs = tokyo_res.profiles
    k_profs = kinki_res.profiles
    n_t, n_k = len(t_profs), len(k_profs)
    sim = np.zeros((n_t, n_k), dtype=float)
    for i, tp in enumerate(t_profs):
        va = np.array([tp.mean_ranks[m] for m in PROFILE_RANK_METRICS], dtype=float)
        na = float(np.linalg.norm(va))
        for j, kp in enumerate(k_profs):
            vb = np.array([kp.mean_ranks[m] for m in PROFILE_RANK_METRICS], dtype=float)
            nb = float(np.linalg.norm(vb))
            sim[i, j] = float(np.dot(va, vb) / (na * nb)) if (na > 0 and nb > 0) else 0.0

    row_ind, col_ind = linear_sum_assignment(-sim)
    matches = [
        CrossRegionMatch(
            tokyo_cluster=t_profs[i].cluster_id,
            kinki_cluster=k_profs[j].cluster_id,
            cosine_similarity=float(sim[i, j]),
            tokyo_share_pct=t_profs[i].share_pct,
            kinki_share_pct=k_profs[j].share_pct,
        )
        for i, j in zip(row_ind, col_ind, strict=True)
    ]
    return tuple(sorted(matches, key=lambda m: m.tokyo_cluster))


def align_clustering_to_reference(
    reference: ClusteringResult,
    target: ClusteringResult,
) -> ClusteringResult:
    """依跨都市圈一對一最佳對應，將 ``target`` 的類型編號重排為與 ``reference`` 一致。"""
    matches = match_clusters_across_regions(reference, target)
    id_map = {m.kinki_cluster: m.tokyo_cluster for m in matches}
    new_assignments = target.assignments.copy()
    new_assignments["cluster_id"] = new_assignments["cluster_id"].map(id_map).astype(int)
    new_profiles = tuple(
        sorted(
            (
                ClusterProfile(
                    cluster_id=id_map[p.cluster_id],
                    size=p.size,
                    share_pct=p.share_pct,
                    mean_pcs=p.mean_pcs,
                    mean_ranks=p.mean_ranks,
                    median_raw=p.median_raw,
                    centroid_stations=p.centroid_stations,
                    top_passenger_stations=p.top_passenger_stations,
                )
                for p in target.profiles
            ),
            key=lambda p: p.cluster_id,
        )
    )
    return ClusteringResult(
        region=target.region,
        method=target.method,
        n_components=target.n_components,
        pillar_balanced=target.pillar_balanced,
        chosen_k=target.chosen_k,
        n_complete=target.n_complete,
        pca_result=target.pca_result,
        evaluations=target.evaluations,
        profiles=new_profiles,
        assignments=new_assignments,
    )


def ensure_station_type_column(connection: Connection) -> None:
    """確認 station_group 具備 station_type 欄位，若舊庫缺少則自動補齊。"""
    inspector = inspect(connection)
    existing = {col["name"] for col in inspector.get_columns("station_group")}
    if "station_type" not in existing:
        connection.execute(AddColumn(StationGroup.__table__.c["station_type"]))
        connection.commit()


def write_station_types(
    connection: Connection,
    results: Sequence[ClusteringResult],
    *,
    reset_all: bool = True,
) -> int:
    """將車站類型編號（1..K）批次寫入 ``station_group.station_type``。"""
    ensure_station_type_column(connection)
    if reset_all:
        connection.execute(update(StationGroup).values(station_type=None))

    rows: list[dict[str, int]] = []
    for res in results:
        for gid, cid in zip(
            res.assignments["group_id"],
            res.assignments["cluster_id"],
            strict=True,
        ):
            rows.append({"b_id": int(gid), "station_type": int(cid)})

    if rows:
        stmt = (
            update(StationGroup)
            .where(StationGroup.id == bindparam("b_id"))
            .values(station_type=bindparam("station_type"))
        )
        connection.execute(stmt, rows)
    connection.commit()
    return len(rows)
