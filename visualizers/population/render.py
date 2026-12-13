"""組裝獨立可離線開啟之雙模式人口網格視覺化 HTML。"""

from __future__ import annotations

import json
from pathlib import Path

from visualizers.palettes import export_palette_12
from visualizers.web_common import load_scale_bar_css, load_scale_bar_js

WEB_DIR = Path(__file__).resolve().parent / "web"
SCRIPT_FILES: tuple[str, ...] = ("layers.js", "app.js")


def html_document(payload: dict[str, object]) -> str:
    """將 web/ 下的 HTML、CSS 與 JS 資源與資料組裝為單一獨立 HTML 字串。"""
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
        f'(() => {{\n"use strict";\nconst PALETTE_12 = {palette_json};\n'
        f"{scripts_body}\n}})();"
    )
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace(
        "<", "\\u003c"
    ).replace("\u2028", "\\u2028")
    return (
        template.replace("/* __STYLES__ */", styles)
        .replace("__POPULATION_DATA__", data)
        .replace("/* __SCRIPTS__ */", bundled_script)
    )
