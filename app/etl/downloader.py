from __future__ import annotations

import abc
import datetime as dt
import json
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from app.etl.normalize import normalize_store_code, parse_filename_published_at

PRICE_FULL_NAME_RE = re.compile(
    r"^PriceFull(?P<chain>\d{13})-(?P<sub>\d+)-(?P<store>\d+)-(?P<date>\d{8})-(?P<time>\d{4,6})(?:\.\w+)?$",
    re.I,
)
PROMO_FULL_NAME_RE = re.compile(
    r"^PromoFull(?P<chain>\d{13})-(?P<sub>\d+)-(?P<store>\d+)-(?P<date>\d{8})-(?P<time>\d{4,6})(?:\.\w+)?$",
    re.I,
)


@dataclass(frozen=True)
class DownloadedFile:
    chain_scraper_key: str
    file_type: str  # Stores / PriceFull / PromoFull
    path: Path


class Downloader(abc.ABC):
    """Swappable Downloader interface (SPEC v2.3 Section 3 & 5.1)."""

    @abc.abstractmethod
    def download_stores(self, scraper_key: str) -> list[DownloadedFile]:
        raise NotImplementedError

    @abc.abstractmethod
    def download_latest_price_full_for_stores(
        self, scraper_key: str, tracked_store_codes: set[str]
    ) -> list[DownloadedFile]:
        raise NotImplementedError


class IlSupermarketDownloader(Downloader):
    """Wraps pinned il-supermarket-scraper==1.1.2, fetching only tracked-store latest files."""

    def __init__(self, raw_dir: Path, timeout_seconds: int = 900) -> None:
        self.raw_dir = raw_dir
        self.timeout_seconds = timeout_seconds

    def _list_remote_files(self, scraper_key: str, file_types: list[str]) -> list[str]:
        from il_supermarket_scarper import ScarpingTask
        from il_supermarket_scarper.utils.scraping.folders_name import DumpFolderNames

        with tempfile.TemporaryDirectory(prefix="agy_list_") as tmp:
            tmp_path = Path(tmp)
            status_dir = tmp_path / "status"
            task = ScarpingTask(
                enabled_scrapers=[scraper_key],
                files_types=file_types,
                file_name_regex=r"(?!)",
                multiprocessing=1,
                output_configuration={"output_mode": "disk", "base_storage_path": str(tmp_path / "out")},
                status_configuration={"database_type": "json", "base_path": str(status_dir)},
                timeout_in_seconds=self.timeout_seconds,
            )
            task.start()
            task.join()

            folder_val = DumpFolderNames[scraper_key].value.lower()
            status_file = status_dir / f"{folder_val}.json"
            if not status_file.exists():
                return []
            data = json.loads(status_file.read_text(encoding="utf-8"))
            return [
                e["file_name"]
                for e in data.get("events", [])
                if e.get("status") == "saw" and e.get("file_name")
            ]

    def _download_exact_names(
        self, scraper_key: str, file_types: list[str], exact_names: list[str], logical_type: str
    ) -> list[DownloadedFile]:
        if not exact_names:
            return []
        from il_supermarket_scarper import ScarpingTask

        dest_dir = self.raw_dir / scraper_key
        dest_dir.mkdir(parents=True, exist_ok=True)
        regex = "^(?:" + "|".join(re.escape(n) for n in exact_names) + ")$"

        downloaded: list[DownloadedFile] = []
        with tempfile.TemporaryDirectory(prefix="agy_dl_") as tmp:
            tmp_path = Path(tmp)
            out_dir = tmp_path / "out"
            status_dir = tmp_path / "status"
            task = ScarpingTask(
                enabled_scrapers=[scraper_key],
                files_types=file_types,
                file_name_regex=regex,
                multiprocessing=1,
                output_configuration={"output_mode": "disk", "base_storage_path": str(out_dir)},
                status_configuration={"database_type": "json", "base_path": str(status_dir)},
                timeout_in_seconds=self.timeout_seconds,
            )
            task.start()
            task.join()

            for p in sorted(f for f in out_dir.rglob("*") if f.is_file()):
                target = dest_dir / p.name
                shutil.move(str(p), str(target))
                downloaded.append(DownloadedFile(scraper_key, logical_type, target))
        return downloaded

    def download_stores(self, scraper_key: str) -> list[DownloadedFile]:
        names = self._list_remote_files(scraper_key, ["STORE_FILE"])
        if not names:
            return []
        min_dt = dt.datetime.min.replace(tzinfo=dt.timezone.utc)
        latest = max(names, key=lambda n: (parse_filename_published_at(n) or min_dt, n))
        return self._download_exact_names(scraper_key, ["STORE_FILE"], [latest], "Stores")

    def download_latest_price_full_for_stores(
        self, scraper_key: str, tracked_store_codes: set[str]
    ) -> list[DownloadedFile]:
        if not tracked_store_codes:
            return []
        norm_targets = {normalize_store_code(s) for s in tracked_store_codes}
        names = self._list_remote_files(scraper_key, ["PRICE_FULL_FILE"])
        best_by_store: dict[str, str] = {}
        for n in names:
            m = PRICE_FULL_NAME_RE.match(n)
            if not m:
                continue
            sc = normalize_store_code(m["store"])
            if sc not in norm_targets:
                continue
            prev = best_by_store.get(sc)
            if prev is None or (m["date"], m["time"]) > (
                PRICE_FULL_NAME_RE.match(prev)["date"],  # type: ignore[index]
                PRICE_FULL_NAME_RE.match(prev)["time"],  # type: ignore[index]
            ):
                best_by_store[sc] = n

        return self._download_exact_names(
            scraper_key, ["PRICE_FULL_FILE"], sorted(best_by_store.values()), "PriceFull"
        )
