"""各分析手法共用之資料載入、指標規格定義與統計轉換層。"""

from .dataset import (
    CORE_PILLAR_METRICS,
    DEFAULT_REGIONS,
    METRIC_ORDER,
    METRIC_SPECS,
    PILLAR_LABELS,
    PILLAR_ORDER,
    REGION_LABELS,
    MetricSpec,
    RegionDataset,
    load_region_dataset,
)
from .transforms import (
    TransformSpec,
    build_feature_matrix,
    compute_percentile_ranks,
    compute_pillar_weights,
    transform_series,
)

__all__ = [
    "CORE_PILLAR_METRICS",
    "DEFAULT_REGIONS",
    "METRIC_ORDER",
    "METRIC_SPECS",
    "PILLAR_LABELS",
    "PILLAR_ORDER",
    "REGION_LABELS",
    "MetricSpec",
    "RegionDataset",
    "TransformSpec",
    "build_feature_matrix",
    "compute_percentile_ranks",
    "compute_pillar_weights",
    "load_region_dataset",
    "transform_series",
]
