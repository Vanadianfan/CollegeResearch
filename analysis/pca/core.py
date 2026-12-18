"""主成分分析計算核心（支援全 10 指標與四支柱等權重雙視角及跨都市圈一致性檢驗）。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd
from sklearn.decomposition import PCA

from analysis.common import (
    METRIC_ORDER,
    RegionDataset,
    TransformSpec,
    build_feature_matrix,
)


@dataclass(frozen=True)
class PCAResult:
    """單一都市圈與單一權重模式之主成分分析結果。"""

    region: str
    mode: str  # "all10" | "pillar_balanced"
    n_complete: int
    metrics: tuple[str, ...]
    transform_specs: tuple[TransformSpec, ...]
    kmo_overall: float
    eigenvalues: np.ndarray
    explained_variance_ratio: np.ndarray
    cumulative_variance_ratio: np.ndarray
    loadings: pd.DataFrame  # 指標 × 主成分相關負荷量（定義域 [-1, +1]）
    scores: pd.DataFrame  # 各車站組於各主成分上之得分
    extreme_stations: dict[str, tuple[pd.DataFrame, pd.DataFrame]]


def compute_kmo(z_matrix: np.ndarray) -> float:
    """計算 Kaiser-Meyer-Olkin (KMO) 取樣適切度（定義域 [0, 1]）。"""
    corr = np.corrcoef(z_matrix, rowvar=False)
    corr = np.nan_to_num(corr, nan=0.0)
    inv_corr = np.linalg.pinv(corr)
    diag = np.diag(inv_corr)
    denom = np.sqrt(np.outer(np.maximum(diag, 1e-15), np.maximum(diag, 1e-15)))
    partial_corr = -inv_corr / denom
    np.fill_diagonal(corr, 0.0)
    np.fill_diagonal(partial_corr, 0.0)
    sum_r2 = float(np.sum(corr**2))
    sum_p2 = float(np.sum(partial_corr**2))
    total = sum_r2 + sum_p2
    return (sum_r2 / total) if total > 0.0 else 0.0


def compute_tucker_congruence(vec_a: np.ndarray, vec_b: np.ndarray) -> float:
    """計算兩個主成分負荷量向量之間的 Tucker 一致性係數 φ（定義域 [-1, 1]）。"""
    a = np.asarray(vec_a, dtype=float)
    b = np.asarray(vec_b, dtype=float)
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    if denom <= 1e-15:
        return 0.0
    return float(np.dot(a, b) / denom)


def _orient_component_signs(
    loadings_arr: np.ndarray,
    scores_arr: np.ndarray,
    metrics: Sequence[str],
) -> tuple[np.ndarray, np.ndarray]:
    """固定主成分正負號以確保跨都市圈可讀性與一致性。

    - PC1：以 ``passengers`` 負荷量為正（高分＝高利用／高規模）
    - PC2：以 ``efficiency_loss`` 負荷量為正（高分＝高脆弱度／瓶頸）
    - 其餘 PC：以絕對值最大之負荷量為正
    """
    metric_idx = {m: i for i, m in enumerate(metrics)}
    n_comp = loadings_arr.shape[1]
    for k in range(n_comp):
        col = loadings_arr[:, k]
        flip = False
        if k == 0 and "passengers" in metric_idx:
            flip = col[metric_idx["passengers"]] < 0.0
        elif k == 1 and "efficiency_loss" in metric_idx:
            flip = col[metric_idx["efficiency_loss"]] < 0.0
        else:
            max_i = int(np.argmax(np.abs(col)))
            flip = col[max_i] < 0.0
        if flip:
            loadings_arr[:, k] *= -1.0
            scores_arr[:, k] *= -1.0
    return loadings_arr, scores_arr


def run_pca_analysis(
    dataset: RegionDataset,
    *,
    metrics: Sequence[str] = METRIC_ORDER,
    pillar_balanced: bool = False,
    top_k: int = 5,
) -> PCAResult:
    """執行標準化 PCA（全 10 指標或四支柱等權），回傳負荷量、解釋變異與極端站。"""
    df = dataset.complete_groups
    metric_tuple = tuple(metrics)
    z_unweighted, _, _ = build_feature_matrix(
        df, metrics=metric_tuple, pillar_balanced=False
    )
    x_weighted, transform_specs, _ = build_feature_matrix(
        df, metrics=metric_tuple, pillar_balanced=pillar_balanced
    )
    kmo = compute_kmo(z_unweighted)

    pca = PCA(n_components=len(metric_tuple))
    scores_arr = pca.fit_transform(x_weighted)
    eigenvalues = np.asarray(pca.explained_variance_, dtype=float)
    evr = np.asarray(pca.explained_variance_ratio_, dtype=float)
    cum_evr = np.cumsum(evr)

    # 計算「各原始標準化指標 vs. 各主成分得分」之相關負荷量，定義域固定為 [-1, +1]
    n_metrics = len(metric_tuple)
    loadings_arr = np.zeros((n_metrics, n_metrics), dtype=float)
    for j in range(n_metrics):
        zj = z_unweighted[:, j]
        for k in range(n_metrics):
            sk = scores_arr[:, k]
            std_k = float(np.std(sk, ddof=0))
            if std_k <= 1e-15:
                loadings_arr[j, k] = 0.0
            else:
                loadings_arr[j, k] = float(np.corrcoef(zj, sk)[0, 1])

    loadings_arr, scores_arr = _orient_component_signs(
        loadings_arr, scores_arr, metric_tuple
    )

    pc_names = [f"PC{k + 1}" for k in range(n_metrics)]
    loadings_df = pd.DataFrame(loadings_arr, index=list(metric_tuple), columns=pc_names)

    scores_df = pd.DataFrame(
        {
            "group_id": df["group_id"],
            "group_code": df["group_code"],
            "display_name": df["display_name"],
            "lines": df["lines"],
        }
    )
    for k, name in enumerate(pc_names):
        scores_df[name] = scores_arr[:, k]

    extreme_stations: dict[str, tuple[pd.DataFrame, pd.DataFrame]] = {}
    for name in pc_names[:4]:
        cols = ["group_id", "group_code", "display_name", "lines", name]
        top_pos = (
            scores_df[cols]
            .sort_values(by=name, ascending=False)
            .head(top_k)
            .reset_index(drop=True)
        )
        top_neg = (
            scores_df[cols]
            .sort_values(by=name, ascending=True)
            .head(top_k)
            .reset_index(drop=True)
        )
        extreme_stations[name] = (top_pos, top_neg)

    return PCAResult(
        region=dataset.region,
        mode="pillar_balanced" if pillar_balanced else "all10",
        n_complete=dataset.n_complete,
        metrics=metric_tuple,
        transform_specs=tuple(transform_specs),
        kmo_overall=kmo,
        eigenvalues=eigenvalues,
        explained_variance_ratio=evr,
        cumulative_variance_ratio=cum_evr,
        loadings=loadings_df,
        scores=scores_df,
        extreme_stations=extreme_stations,
    )
