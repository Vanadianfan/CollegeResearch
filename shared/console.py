"""shared/console.py - 統一的彩色終端機輸出輔助工具"""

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
    """獨立指令開頭的高辨識度標題列（粗體青色）。"""
    bar = f"━━━ {title} ━━━"
    print(_ansi("1;36", bar), flush=True)
    if subtitle:
        print(_ansi("2", f"  {subtitle}"), flush=True)


def print_section(title: str) -> None:
    """指令內部主要區段（區域、情境、驗證階段等）標題（粗體黃色）。"""
    print(_ansi("1;33", f"▶ {title}"), flush=True)


def print_report_header(title: str) -> None:
    """摘要報告與統計表格用標題（粗體洋紅）。"""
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
    """在 TTY 上以同一行覆寫更新進度，避免終端機輸出洗版。"""
    if total <= 0:
        return
    pct = (done / total) * 100.0
    eta = (elapsed / done) * (total - done) if done > 0 else 0.0
    line = f"  進度：{pct:5.1f}% ({done:,}/{total:,}) | 已耗時 {elapsed:.1f} 秒 / 預估剩餘 {eta:.1f} 秒"
    if sys.stdout.isatty():
        print(f"\r{_ansi('2', line)}\033[K", end="", flush=True)
    else:
        print(_ansi("2", line), flush=True)


def clear_progress() -> None:
    """清除 TTY 上目前覆寫的進度列。"""
    if sys.stdout.isatty():
        print("\r\033[K", end="", flush=True)
