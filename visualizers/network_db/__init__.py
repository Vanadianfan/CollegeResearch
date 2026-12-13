"""鐵路網路資料庫驗證與互動視覺化子套件。"""

from .cli import default_output_path, main, parse_args
from .data import VORONOI_RADIUS_M, load_visual_data
from .render import render_html
from .validation import (
    CheckResult,
    count_chain_errors,
    count_connection_path_errors,
    table_names,
    validate_database,
)

__all__ = [
    "VORONOI_RADIUS_M",
    "CheckResult",
    "count_chain_errors",
    "count_connection_path_errors",
    "default_output_path",
    "load_visual_data",
    "main",
    "parse_args",
    "render_html",
    "table_names",
    "validate_database",
]
