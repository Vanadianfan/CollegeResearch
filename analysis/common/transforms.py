"""各分析手法共用之指標轉換、標準化、百分位秩與支柱權重計算。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .dataset import METRIC_ORDER, METRIC_SPECS


@dataclass(frozen=True)
class TransformSpec:
    """單一指標在資料集上實際套用之轉換參數（方便重現與論文記錄）。"""

    metric: str
    method: str
    scale_c: float | None
    mean: float
    std: float
    raw_skew: float
    transformed_skew: float


def _sample_skewness(values: np.ndarray) -> float:
    arr = values[np.isfinite(values)]
    if arr.size < 3:
        return 0.0
    std = float(np.std(arr, ddof=0))
    if std <= 1e-15:
        return 0.0
    centered = (arr - float(np.mean(arr))) / std
    return float(np.mean(centered**3))


def transform_series(
    values: pd.Series | np.ndarray,
    method: str,
    *,
    positive_quantile: float = 0.05,
) -> tuple[np.ndarray, float | None]:
    """對單一指標依方法進行單調轉換，緩解右偏長尾並保留真實零值。

    - ``linear``：維持原值（適用於近似對稱之調和中心性 ``harmonic``）
    - ``log10``：以 10 為底對數（適用於嚴格正值之 ``passengers``）
    - ``log1p``：``ln(1 + max(x, 0))``（適用於人／秒等量級遠大於 1 之非負值）
    - ``scaled_log1p``：``ln(1 + max(x, 0) / c)``，其中 ``c`` 取正值之第 5 百分位數，
      使極小無因次比率（如 ``1e-5 ~ 1e-1``）能真正拉開對數尺度且零值仍對應 0。
    """
    arr = np.asarray(values, dtype=float)
    if method == "linear":
        return arr.copy(), None
    if method == "log10":
        if np.any(arr <= 0):
            raise ValueError("log10 轉換要求所有數值嚴格大於 0")
        return np.log10(arr), None
    if method == "log1p":
        return np.log1p(np.maximum(arr, 0.0)), 1.0
    if method == "scaled_log1p":
        pos = arr[arr > 0.0]
        if pos.size == 0:
            return np.zeros_like(arr, dtype=float), 1.0
        scale_c = float(np.quantile(pos, positive_quantile))
        if scale_c <= 0.0:
            scale_c = float(np.min(pos))
        return np.log1p(np.maximum(arr, 0.0) / scale_c), scale_c
    raise ValueError(f"不支援的轉換方法：{method!r}")


def compute_pillar_weights(metrics: Sequence[str]) -> np.ndarray:
    """計算四支柱等權重向量：各指標權重為 ``1 / sqrt(該支柱指標數)``。

    當每個指標先標準化為變異數 1 時，乘上此權重可使四大支柱各自貢獻完全相等之
    總變異數（每支柱變異數和皆為 1.0）。
    """
    pillar_counts = Counter(METRIC_SPECS[m].pillar for m in metrics)
    return np.array(
        [1.0 / np.sqrt(pillar_counts[METRIC_SPECS[m].pillar]) for m in metrics],
        dtype=float,
    )


def build_feature_matrix(
    df: pd.DataFrame,
    metrics: Sequence[str] = METRIC_ORDER,
    *,
    pillar_balanced: bool = False,
) -> tuple[np.ndarray, list[TransformSpec], np.ndarray]:
    """將原始指標表轉換並 Z-score 標準化為分析特徵矩陣。

    :returns: ``(X, transform_specs, weights)``，其中 ``X`` 形狀為 ``(n_samples, n_metrics)``。
    """
    metric_list = list(metrics)
    cols: list[np.ndarray] = []
    specs: list[TransformSpec] = []
    for key in metric_list:
        mspec = METRIC_SPECS[key]
        raw = df[key].to_numpy(dtype=float)
        transformed, scale_c = transform_series(raw, mspec.transform)
        mean = float(np.mean(transformed))
        std = float(np.std(transformed, ddof=0))
        z = (transformed - mean) / std if std > 1e-15 else np.zeros_like(transformed)
        cols.append(z)
        specs.append(
            TransformSpec(
                metric=key,
                method=mspec.transform,
                scale_c=scale_c,
                mean=mean,
                std=std,
                raw_skew=_sample_skewness(raw),
                transformed_skew=_sample_skewness(transformed),
            )
        )

    matrix = np.column_stack(cols)
    weights = (
        compute_pillar_weights(metric_list)
        if pillar_balanced
        else np.ones(len(metric_list), dtype=float)
    )
    weighted_matrix = matrix * weights[np.newaxis, :]
    return weighted_matrix, specs, weights


def compute_percentile_ranks(
    df: pd.DataFrame,
    metrics: Sequence[str] = METRIC_ORDER,
) -> pd.DataFrame:
    """將指定指標轉為都市圈內百分位排名（定義域 ``[0, 100]``，越高代表數值越大）。

    採用平均秩（average tie handling），使大量零值站取得一致且不偏倚的百分位位置。
    """
    n = len(df)
    out = pd.DataFrame(index=df.index)
    if n == 0:
        for key in metrics:
            out[key] = pd.Series(dtype=float)
        return out
    if n == 1:
        for key in metrics:
            out[key] = 50.0
        return out
    for key in metrics:
        ranks = df[key].rank(method="average", ascending=True)
        out[key] = ((ranks - 1.0) / (n - 1.0)) * 100.0
    return out
