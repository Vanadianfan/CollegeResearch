#!/usr/bin/env python3
"""One-command project initialization entry point."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
SCRIPTS_DIR = PROJECT_ROOT / "shared" / "scripts"
VENV_SETUP = SCRIPTS_DIR / "setup_venv.py"
DATA_SETUP = SCRIPTS_DIR / "download_raw_data.py"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="初始化研究專案的 Python 虛擬環境與原始資料。"
    )
    parser.add_argument(
        "--recreate-venv",
        action="store_true",
        help="刪除既有 .venv 並重新建立。",
    )
    parser.add_argument(
        "--skip-dependencies",
        action="store_true",
        help="略過安裝 requirements.txt 套件。",
    )
    parser.add_argument(
        "--skip-data",
        action="store_true",
        help="略過下載原始資料。",
    )
    parser.add_argument(
        "--dataset",
        action="append",
        choices=("n02", "s12", "population", "economic", "ekidata"),
        help="指定下載資料集，可重複指定。預設下載 n02、s12、population、economic。",
    )
    parser.add_argument(
        "--force-download",
        action="store_true",
        help="重新下載並覆寫既有原始資料。",
    )
    parser.add_argument(
        "--ekidata-cookie",
        default=os.environ.get("EKIDATA_COOKIE"),
        metavar="COOKIE",
        help="駅データ.jp 登入 Cookie（亦可透過環境變數指定）。",
    )
    return parser.parse_args()


def run(command: list[str], *, env: dict[str, str] | None = None) -> None:
    print("\n[INIT] " + " ".join(command), flush=True)
    subprocess.run(command, cwd=PROJECT_ROOT, env=env, check=True)


def initialized_python() -> Path:
    if sys.platform == "win32":
        return PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"
    return PROJECT_ROOT / ".venv" / "bin" / "python"


def setup_venv(args: argparse.Namespace) -> None:
    command = [sys.executable, str(VENV_SETUP)]
    if args.recreate_venv:
        command.append("--recreate")
    if args.skip_dependencies:
        command.append("--skip-install")
    run(command)


def setup_data(args: argparse.Namespace) -> None:
    if args.skip_data:
        print("\n[SKIP] 已略過原始資料下載。")
        return

    command = [str(initialized_python()), str(DATA_SETUP)]
    for dataset in args.dataset or ():
        command.extend(("--dataset", dataset))
    if args.force_download:
        command.append("--force")

    environment = os.environ.copy()
    if args.ekidata_cookie:
        environment["EKIDATA_COOKIE"] = args.ekidata_cookie
    run(command, env=environment)


def main() -> int:
    args = parse_args()
    try:
        setup_venv(args)
        setup_data(args)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"\n[ERROR] 初始化失敗：{exc}", file=sys.stderr)
        return 1

    print("\n專案環境初始化完成。")
    if sys.platform == "win32":
        print(r"啟用虛擬環境：.venv\Scripts\activate")
    else:
        print("啟用虛擬環境：source .venv/bin/activate")
    print("建置鐵路網路資料庫：python -m rail_data.build.main")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
