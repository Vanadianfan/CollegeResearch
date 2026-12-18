"""手法一：指標間相關結構與乖離分析（Spearman 相關、兩兩排名差、四支柱乖離度）。"""

from .core import (
    DEFAULT_DIVERGENCE_PAIRS,
    DivergencePairSpec,
    DivergenceResult,
    PairDivergenceSummary,
    run_divergence_analysis,
)

__all__ = [
    "DEFAULT_DIVERGENCE_PAIRS",
    "DivergencePairSpec",
    "DivergenceResult",
    "PairDivergenceSummary",
    "run_divergence_analysis",
]
