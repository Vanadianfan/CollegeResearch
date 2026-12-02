"""shared/console.py - 統一されたカラー付き CLI 出力ヘルパー"""

from __future__ import annotations

import os
import sys


def _use_color() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    return True


def _ansi(code: str, text: str) -> str:
    if not _use_color():
        return text
    return f"\033[{code}m{text}\033[0m"


def print_task_header(title: str, subtitle: str | None = None) -> None:
    """独立コマンドの先頭に表示する視認性の高いセクションヘッダ（太字シアン）。"""
    bar = f"━━━ {title} ━━━"
    print(_ansi("1;36", bar), flush=True)
    if subtitle:
        print(_ansi("2", f"  {subtitle}"), flush=True)


def print_section(title: str) -> None:
    """コマンド内部の大区分（地域・シナリオ・検証段階など）用ヘッダ（太字イエロー）。"""
    print(_ansi("1;33", f"▶ {title}"), flush=True)


def print_report_header(title: str) -> None:
    """評価サマリー・相関表などのレポート用ヘッダ（太字マゼンタ）。"""
    print(_ansi("1;35", f"◆ {title}"), flush=True)


def print_ok(message: str) -> None:
    print(f"{_ansi('1;32', '[OK]')} {message}", flush=True)


def print_warn(message: str) -> None:
    print(f"{_ansi('1;33', '[WARN]')} {message}", flush=True)


def print_error(message: str, *, file=None) -> None:
    target = sys.stderr if file is None else file
    print(f"{_ansi('1;31', '[ERROR]')} {message}", file=target, flush=True)


def print_dim(message: str) -> None:
    print(_ansi("2", message), flush=True)


def print_done(message: str) -> None:
    print(_ansi("1;32", f"✓ {message}"), flush=True)


def render_progress(done: int, total: int, elapsed: float) -> None:
    """TTYでは同一行を上書き更新し、ログの冗長な進捗スパムを防止する。"""
    if total <= 0:
        return
    pct = (done / total) * 100.0
    eta = (elapsed / done) * (total - done) if done > 0 else 0.0
    line = f"  進捗: {pct:5.1f}% ({done:,}/{total:,}) | 経過 {elapsed:.1f}s / 残り約 {eta:.1f}s"
    if sys.stdout.isatty():
        print(f"\r{_ansi('2', line)}\033[K", end="", flush=True)
    else:
        print(_ansi("2", line), flush=True)


def clear_progress() -> None:
    """TTY上の上書き進捗行を消去する。"""
    if sys.stdout.isatty():
        print("\r\033[K", end="", flush=True)
