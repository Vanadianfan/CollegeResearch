#!/usr/bin/env python3
"""Orchestrate the project's independent raw-data downloaders."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from download_economic_data import download_economic_data
from download_n02_data import download_n02_data
from download_population_data import download_population_data
from download_s12_data import download_s12_data

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shared.console import (
    print_done,
    print_error,
    print_ok,
    print_task_header,
    print_warn,
)

# ---------------------------------------------------------------------------
# Ekidata.jp parameters remain here because it is the only optional source
# requiring a login cookie.  Public datasets have independent downloaders.
# ---------------------------------------------------------------------------

EKIDATA_JOIN_URL = "https://ekidata.jp/dl/f.php?t=6&d=20260618"
EKIDATA_LINE_URL = "https://ekidata.jp/dl/f.php?t=3&d=20260618"
EKIDATA_STATION_URL = "https://ekidata.jp/dl/f.php?t=5&d=20260713"

PROJECT_ROOT = Path(__file__).resolve().parents[2]
RAW_DATA_DIR = PROJECT_ROOT / "raw_data"
USER_AGENT = "railway-research-raw-data-downloader/1.0"
CHUNK_SIZE = 1024 * 1024


@dataclass(frozen=True, slots=True)
class Download:
    name: str
    url: str
    destination: Path
    sha256: str | None = None
    requires_login: bool = False


EKIDATA_DOWNLOADS: tuple[Download, ...] = (
    Download(
        name="駅データ.jp 接続駅",
        url=EKIDATA_JOIN_URL,
        destination=RAW_DATA_DIR / "駅データ.jp" / "join20260618.csv",
        requires_login=True,
    ),
    Download(
        name="駅データ.jp 路線",
        url=EKIDATA_LINE_URL,
        destination=RAW_DATA_DIR / "駅データ.jp" / "line20260618free.csv",
        requires_login=True,
    ),
    Download(
        name="駅データ.jp 駅",
        url=EKIDATA_STATION_URL,
        destination=RAW_DATA_DIR / "駅データ.jp" / "station20260713free.csv",
        requires_login=True,
    ),
)

DATASET_NAMES = ("n02", "s12", "population", "economic", "ekidata")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="研究用の外部生データを raw_data/ にダウンロードします。"
    )
    parser.add_argument(
        "--dataset",
        action="append",
        choices=DATASET_NAMES,
        dest="datasets",
        help=(
            "取得対象。複数回指定可。省略時は公開データの n02、s12、population、economic。"
            "population は2020年250m人口の全国ZIP、"
            "economic は2021年経済センサス500mメッシュの全国ZIP、"
            "ekidata はログイン Cookie が必要です。"
        ),
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "既存の対象ファイル／ディレクトリを新しいダウンロードで"
            "置換します。"
        ),
    )
    parser.add_argument(
        "--ekidata-cookie",
        default=os.environ.get("EKIDATA_COOKIE"),
        metavar="COOKIE",
        help=(
            "駅データ.jp のログイン Cookie（例: PHPSESSID=...）。"
            "環境変数 EKIDATA_COOKIE でも指定できます。"
        ),
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="僅顯示已設定的儲存路徑與下載網址後結束。",
    )
    parser.add_argument(
        "--ensure",
        action="store_true",
        help="檢查所有原始資料是否齊全；既有且完整者直接略過，缺少者自動下載補齊。",
    )
    return parser.parse_args()


def format_bytes(byte_count: int) -> str:
    value = float(byte_count)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024.0 or unit == "GiB":
            return f"{value:.1f} {unit}"
        value /= 1024.0
    raise AssertionError("unreachable")


def print_downloads() -> None:
    print("[n02]")
    download_n02_data(force=False, list_only=True)
    print("[s12]")
    download_s12_data(force=False, list_only=True)
    print("[population]")
    print("  raw_data/e-stat_population_2020_250m/")
    print("    e-Stat T001142（執行時自動取得一次網格清單）")
    print("[economic]")
    print("  raw_data/e-stat_economic_2021_500m/")
    print("    e-Stat T001162（執行時自動取得一次網格清單）")
    print("[ekidata]")
    for item in EKIDATA_DOWNLOADS:
        print(f"  {item.destination.relative_to(PROJECT_ROOT)}")
        print(f"    {item.url}")


def request_headers(item: Download, ekidata_cookie: str | None) -> dict[str, str]:
    headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if item.requires_login:
        if not ekidata_cookie:
            raise RuntimeError(
                "駅データ.jp 需要會員登入。請先於瀏覽器登入後，指定 "
                "--ekidata-cookie 'PHPSESSID=...' 或設定環境變數 EKIDATA_COOKIE。"
            )
        headers["Cookie"] = ekidata_cookie
        headers["Referer"] = "https://ekidata.jp/dl/?p=1"
    return headers


def download_to_temp(item: Download, ekidata_cookie: str | None) -> Path:
    RAW_DATA_DIR.mkdir(parents=True, exist_ok=True)
    file_handle, temp_name = tempfile.mkstemp(
        prefix=".download-", suffix=item.destination.suffix, dir=RAW_DATA_DIR
    )
    temp_path = Path(temp_name)
    digest = hashlib.sha256()
    request = urllib.request.Request(
        item.url, headers=request_headers(item, ekidata_cookie)
    )

    try:
        with (
            os.fdopen(file_handle, "wb") as output,
            urllib.request.urlopen(request, timeout=60) as response,
        ):
            content_type = response.headers.get_content_type()
            if item.requires_login and content_type in {
                "text/html",
                "application/xhtml+xml",
            }:
                raise RuntimeError(
                    "駅データ.jp 回傳了登入頁面，請確認 Cookie 是否仍有效。"
                )

            downloaded = 0
            while chunk := response.read(CHUNK_SIZE):
                output.write(chunk)
                digest.update(chunk)
                downloaded += len(chunk)
                print(
                    f"\r  已接收：{format_bytes(downloaded)}",
                    end="",
                    flush=True,
                )
        print()
        if downloaded == 0:
            raise RuntimeError("下載回傳了空檔案。")
        if item.sha256 and digest.hexdigest().lower() != item.sha256.lower():
            raise RuntimeError(
                "SHA-256 雜湊值不符："
                f"expected={item.sha256}, actual={digest.hexdigest()}"
            )
        return temp_path
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise


def install_file(temp_path: Path, destination: Path, force: bool) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists() and not force:
        raise FileExistsError(destination)
    temp_path.replace(destination)


def fetch(item: Download, force: bool, ekidata_cookie: str | None) -> None:
    relative = item.destination.relative_to(PROJECT_ROOT)
    if item.destination.exists() and not force:
        print(f"[SKIP] {item.name}：{relative} 已存在。")
        return

    print(f"[GET]  {item.name}")
    print(f"       {item.url}")
    temp_path = download_to_temp(item, ekidata_cookie)
    try:
        install_file(temp_path, item.destination, force)
        print(f"[OK]   {relative}")
    finally:
        temp_path.unlink(missing_ok=True)


def _check_estat_dir(raw_dir: Path, prefix: str) -> tuple[bool, int]:
    """檢查 e-Stat 網格 ZIP 資料夾與 manifest.json 是否齊全。"""
    if not raw_dir.is_dir():
        return False, 0
    manifest_path = raw_dir / "manifest.json"
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            codes = manifest.get("primary_mesh_codes") or []
            if codes:
                for code in codes:
                    zp = raw_dir / f"{prefix}{code}.zip"
                    if not zp.is_file() or not zipfile.is_zipfile(zp):
                        return False, len(list(raw_dir.glob(f"{prefix}*.zip")))
                return True, len(codes)
        except (OSError, ValueError):
            return False, 0
    zips = sorted(raw_dir.glob(f"{prefix}*.zip"))
    if zips and all(zipfile.is_zipfile(p) for p in zips):
        return True, len(zips)
    return False, len(zips)


def ensure_raw_datasets(
    *,
    force: bool = False,
    ekidata_cookie: str | None = None,
) -> int:
    """驗證全部原始資料是否存在；缺少公開資料集時自動下載補齊。"""
    print_task_header("原始資料完整性檢查與補齊下載 (download_raw_data)")
    missing_manual: list[str] = []

    try:
        # 1. N02-24
        n02_utf8 = RAW_DATA_DIR / "N02-24_GML" / "UTF-8"
        n02_ok = (
            not force
            and (n02_utf8 / "N02-24.xml").is_file()
            and (n02_utf8 / "N02-24_RailroadSection.geojson").is_file()
            and (n02_utf8 / "N02-24_Station.geojson").is_file()
        )
        if n02_ok:
            print_ok("N02-24 鐵路資料已齊全（raw_data/N02-24_GML/）")
        else:
            download_n02_data(force=True)

        # 2. S12-25
        s12_xml = RAW_DATA_DIR / "S12-25_GML" / "UTF-8" / "S12-25.xml"
        if not force and s12_xml.is_file():
            print_ok("S12-25 進出站人次資料已齊全（raw_data/S12-25_GML/）")
        else:
            download_s12_data(force=True)

        # 3. 2020 年 250 公尺居住人口網格 (T001142)
        pop_dir = RAW_DATA_DIR / "e-stat_population_2020_250m"
        pop_ok, pop_cnt = _check_estat_dir(pop_dir, "tblT001142Q")
        if not force and pop_ok:
            print_ok(
                f"2020 年 250 公尺居住人口網格已齊全（{pop_cnt:,} 個 ZIP，raw_data/e-stat_population_2020_250m/）"
            )
        else:
            download_population_data(
                mesh_codes=None,
                output=pop_dir,
                force=force,
                workers=4,
            )

        # 4. 2021 年 500 公尺經濟普查網格 (T001162)
        econ_dir = RAW_DATA_DIR / "e-stat_economic_2021_500m"
        econ_ok, econ_cnt = _check_estat_dir(econ_dir, "tblT001162H")
        if not force and econ_ok:
            print_ok(
                f"2021 年 500 公尺經濟普查網格已齊全（{econ_cnt:,} 個 ZIP，raw_data/e-stat_economic_2021_500m/）"
            )
        else:
            download_economic_data(
                mesh_codes=None,
                output=econ_dir,
                force=force,
                workers=4,
            )

        # 5. 駅データ.jp（會員登入資料）
        eki_dir = RAW_DATA_DIR / "駅データ.jp"
        eki_patterns = ("line*free.csv", "station*free.csv", "join*.csv")
        eki_ok = (
            not force
            and eki_dir.is_dir()
            and all(list(eki_dir.glob(p)) for p in eki_patterns)
        )
        if eki_ok:
            print_ok("駅データ.jp 運行系統資料已齊全（raw_data/駅データ.jp/）")
        elif ekidata_cookie:
            for item in EKIDATA_DOWNLOADS:
                fetch(item, force, ekidata_cookie)
        else:
            missing_manual.append(
                "raw_data/駅データ.jp/ 缺少 line*free.csv、station*free.csv 或 join*.csv（需會員登入或設定 EKIDATA_COOKIE）"
            )
    except (OSError, RuntimeError, urllib.error.URLError) as exc:
        print_error(f"原始資料下載失敗：{exc}")
        return 1

    if missing_manual:
        for msg in missing_manual:
            print_warn(msg)
        return 1

    print_done("全部原始資料檢查與準備完成。")
    return 0


def main() -> int:
    args = parse_args()
    if args.list:
        print_downloads()
        return 0
    if args.ensure:
        return ensure_raw_datasets(
            force=args.force,
            ekidata_cookie=args.ekidata_cookie,
        )

    datasets = args.datasets or ["n02", "s12", "population", "economic"]
    try:
        for dataset in datasets:
            if dataset == "n02":
                download_n02_data(force=args.force)
            elif dataset == "s12":
                download_s12_data(force=args.force)
            elif dataset == "population":
                download_population_data(
                    mesh_codes=None,
                    output=RAW_DATA_DIR / "e-stat_population_2020_250m",
                    force=args.force,
                    workers=4,
                )
            elif dataset == "economic":
                download_economic_data(
                    mesh_codes=None,
                    output=RAW_DATA_DIR / "e-stat_economic_2021_500m",
                    force=args.force,
                    workers=4,
                )
            else:
                for item in EKIDATA_DOWNLOADS:
                    fetch(item, args.force, args.ekidata_cookie)
    except (OSError, RuntimeError, urllib.error.URLError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if "ekidata" not in datasets:
        print(
            "[INFO] 駅データ.jp 需要會員登入，因此不包含於預設自動下載範圍。"
        )
        print("       必要な場合は https://ekidata.jp/dl/ から取得してください。")
        print(
            "       station*free.csv / line*free.csv / join*.csv を "
            "raw_data/駅データ.jp/ に配置します。"
        )
    print("完了しました。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
