"""手法三：無監督車站類型化分群（K-means / Ward 階層分群、群數評選與跨都市圈對照）。"""

from .core import (
    ClusterEvaluationRow,
    ClusteringResult,
    ClusterProfile,
    CrossRegionMatch,
    ensure_station_type_column,
    evaluate_k_range,
    match_clusters_across_regions,
    run_clustering_analysis,
    write_station_types,
)

__all__ = [
    "ClusterEvaluationRow",
    "ClusterProfile",
    "ClusteringResult",
    "CrossRegionMatch",
    "ensure_station_type_column",
    "evaluate_k_range",
    "match_clusters_across_regions",
    "run_clustering_analysis",
    "write_station_types",
]
