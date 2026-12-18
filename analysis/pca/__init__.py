"""手法二：主成分分析（標準化全 10 指標 PCA、四支柱等權 PCA、KMO 與跨圈一致性 Tucker's φ）。"""

from .core import (
    PCAResult,
    compute_kmo,
    compute_tucker_congruence,
    run_pca_analysis,
)

__all__ = [
    "PCAResult",
    "compute_kmo",
    "compute_tucker_congruence",
    "run_pca_analysis",
]
