#!/usr/bin/env python3
"""Create the project virtual environment and install its dependencies."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import venv
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
VENV_DIR = PROJECT_ROOT / ".venv"
REQUIREMENTS_FILE = PROJECT_ROOT / "requirements.txt"
MINIMUM_PYTHON = (3, 11)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="建立 .venv 虛擬環境並安裝 requirements.txt 依賴套件。"
    )
    parser.add_argument(
        "--recreate",
        action="store_true",
        help="刪除既有 .venv 並重新建立。",
    )
    parser.add_argument(
        "--skip-install",
        action="store_true",
        help="僅建立虛擬環境，略過安裝依賴套件。",
    )
    return parser.parse_args()


def venv_python() -> Path:
    if sys.platform == "win32":
        return VENV_DIR / "Scripts" / "python.exe"
    return VENV_DIR / "bin" / "python"


def ensure_supported_python() -> None:
    if sys.version_info < MINIMUM_PYTHON:
        required = ".".join(map(str, MINIMUM_PYTHON))
        current = ".".join(map(str, sys.version_info[:3]))
        raise RuntimeError(
            f"需要 Python {required} 以上版本（目前為 Python {current}）。"
        )


def recreate_venv() -> None:
    if not VENV_DIR.exists():
        return
    if Path(sys.prefix).resolve() == VENV_DIR.resolve():
        raise RuntimeError(
            "無法重建正在執行中的 .venv，請先執行 deactivate 後，再以系統 python3 執行 setup.py。"
        )
    print(f"[REMOVE] {VENV_DIR.relative_to(PROJECT_ROOT)}")
    shutil.rmtree(VENV_DIR)


def create_venv() -> None:
    python = venv_python()
    if python.is_file():
        print(f"[SKIP] .venv 已存在：{python}", flush=True)
        return
    if VENV_DIR.exists():
        raise RuntimeError(
            ".venv 目錄已存在但缺少 Python 執行檔，請加上 --recreate 重新建立。"
        )
    print(f"[CREATE] {VENV_DIR.relative_to(PROJECT_ROOT)}", flush=True)
    venv.EnvBuilder(with_pip=True).create(VENV_DIR)


def run(command: list[str]) -> None:
    print("[RUN] " + " ".join(command), flush=True)
    subprocess.run(command, cwd=PROJECT_ROOT, check=True)


def install_dependencies() -> None:
    if not REQUIREMENTS_FILE.is_file():
        raise RuntimeError(f"找不到依賴套件清單檔案：{REQUIREMENTS_FILE}")
    python = str(venv_python())
    run([python, "-m", "pip", "install", "--requirement", str(REQUIREMENTS_FILE)])
    run([python, "-m", "pip", "check"])


def main() -> int:
    args = parse_args()
    try:
        ensure_supported_python()
        if args.recreate:
            recreate_venv()
        create_venv()
        if not args.skip_install:
            install_dependencies()
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    print(f"[OK] Python：{venv_python()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
