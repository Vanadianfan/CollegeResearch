"""雙模式人口網格視覺化子套件（250 公尺居住人口／500 公尺從業人數）。"""

from .cli import main, parse_args
from .data import (
    DEFAULT_BUFFER_M,
    DEFAULT_OUTPUT_HTML,
    compute_tokyo_buffered_bounds,
    create_visualizer,
    load_rail_overlay,
)
from .render import html_document
from .validation import (
    CheckResult,
    print_results,
    validate_economic_database,
    validate_residents_database,
)

__all__ = [
    "DEFAULT_BUFFER_M",
    "DEFAULT_OUTPUT_HTML",
    "CheckResult",
    "compute_tokyo_buffered_bounds",
    "create_visualizer",
    "html_document",
    "load_rail_overlay",
    "main",
    "parse_args",
    "print_results",
    "validate_economic_database",
    "validate_residents_database",
]
