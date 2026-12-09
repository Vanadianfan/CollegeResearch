#!/usr/bin/env python3
"""Download the MLIT N02-24 railway GML dataset."""

from __future__ import annotations

import argparse
import sys
import urllib.error

from download_zip_data import RAW_DATA_DIR, ZipDataset, download_zip_dataset

N02_DATASET = ZipDataset(
    name="國土數值資訊 N02-24 鐵路資料",
    url="https://nlftp.mlit.go.jp/ksj/gml/data/N02/N02-24/N02-24_GML.zip",
    destination=RAW_DATA_DIR / "N02-24_GML",
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="下載國土數值資訊 N02-24 鐵路 GML 原始資料。"
    )
    parser.add_argument("--force", action="store_true", help="覆寫既有原始資料")
    parser.add_argument(
        "--list", action="store_true", help="僅列出儲存路徑與網址後結束"
    )
    return parser.parse_args()


def download_n02_data(*, force: bool, list_only: bool = False) -> int:
    if list_only:
        print(f"  {N02_DATASET.destination.relative_to(RAW_DATA_DIR.parent)}")
        print(f"    {N02_DATASET.url}")
        return 0
    download_zip_dataset(N02_DATASET, force=force)
    return 0


def main() -> int:
    args = parse_args()
    try:
        result = download_n02_data(force=args.force, list_only=args.list)
    except (OSError, RuntimeError, urllib.error.URLError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    if not args.list:
        print("下載完成。")
    return result


if __name__ == "__main__":
    raise SystemExit(main())
