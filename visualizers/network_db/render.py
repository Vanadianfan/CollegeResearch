"""組裝獨立可離線開啟之鐵路網路互動視覺化 HTML。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from visualizers.palettes import export_palette_12, export_station_type_palette
from visualizers.web_common import load_scale_bar_css, load_scale_bar_js

WEB_DIR = Path(__file__).resolve().parent / "web"
SCRIPT_FILES: tuple[str, ...] = (
    "state.js",
    "voronoi.js",
    "render.js",
    "routing.js",
    "interaction.js",
)


def render_html(data: dict[str, Any]) -> str:
    """將 web/ 下的 HTML、CSS 與模組化 JS 檔案連同路網 JSON 組裝為單一獨立 HTML。"""
    template = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    styles = "\n\n".join(
        (
            load_scale_bar_css(),
            (WEB_DIR / "styles.css").read_text(encoding="utf-8").strip(),
        )
    )
    palette_json = json.dumps(
        export_palette_12(), ensure_ascii=False, separators=(",", ":")
    )
    station_types_json = json.dumps(
        export_station_type_palette(), ensure_ascii=False, separators=(",", ":")
    )
    scripts_body = "\n\n".join(
        (
            load_scale_bar_js(),
            *(
                (WEB_DIR / name).read_text(encoding="utf-8").strip()
                for name in SCRIPT_FILES
            ),
        )
    )
    bundled_script = (
        f'(() => {{\n  "use strict";\n  const PALETTE_12 = {palette_json};\n'
        f"  const STATION_TYPES = {station_types_json};\n"
        f"{scripts_body}\n}})();"
    )
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("<", "\\u003c").replace("\u2028", "\\u2028")
    return (
        template.replace("/* __STYLES__ */", styles)
        .replace("__NETWORK_DATA__", payload)
        .replace("/* __SCRIPTS__ */", bundled_script)
    )
