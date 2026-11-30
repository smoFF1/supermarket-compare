from __future__ import annotations

import abc
import collections
import datetime as dt
import json
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from app.etl.normalize import CHAINS_REGISTRY, normalize_store_code, parse_filename_published_at

PRICE_FULL_NAME_RE = re.compile(
    r"^PriceFull(?P<chain>\d{13})-(?P<sub>\d+)-(?P<store>\d+)-(?P<date>\d{8})-?(?P<time>\d{4,6})(?:\.\w+)?$",
    re.I,
)
PROMO_FULL_NAME_RE = re.compile(
    r"^PromoFull(?P<chain>\d{13})-(?P<sub>\d+)-(?P<store>\d+)-(?P<date>\d{8})-?(?P<time>\d{4,6})(?:\.\w+)?$",
    re.I,
)

TrackedStoreSet = set[str] | set[tuple[str, str]]


@dataclass(frozen=True)
class DownloadedFile:
    chain_scraper_key: str
    file_type: str  # Stores / PriceFull / PromoFull
    path: Path


def _classify_file_type(file_name: str, default_type: str = "PriceFull") -> str:
    low = file_name.lower()
    if low.startswith("stores"):
        return "Stores"
    if low.startswith("promofull"):
        return "PromoFull"
    if low.startswith("pricefull"):
        return "PriceFull"
    return default_type


def _normalize_tracked_targets(targets: TrackedStoreSet) -> tuple[set[tuple[str, str]], set[str]]:
    """Return `(exact_sub_store_pairs, plain_store_codes)`."""
    pairs: set[tuple[str, str]] = set()
    codes: set[str] = set()
    for item in targets:
        if isinstance(item, tuple):
            sub_id, sc = item
            pairs.add((normalize_store_code(sub_id), normalize_store_code(sc)))
        else:
            codes.add(normalize_store_code(item))
    return pairs, codes


class Downloader(abc.ABC):
    """Swappable Downloader interface (SPEC v2.3 Section 3 & 5.1)."""

    @abc.abstractmethod
    def download_stores(self, scraper_key: str) -> list[DownloadedFile]:
        raise NotImplementedError

    @abc.abstractmethod
    def download_latest_price_full_for_stores(
        self, scraper_key: str, tracked_store_codes: TrackedStoreSet
    ) -> list[DownloadedFile]:
        raise NotImplementedError

    @abc.abstractmethod
    def download_latest_promo_full_for_stores(
        self, scraper_key: str, tracked_store_codes: TrackedStoreSet
    ) -> list[DownloadedFile]:
        raise NotImplementedError


class IlSupermarketDownloader(Downloader):
    """Wraps pinned il-supermarket-scraper==1.1.2, fetching only tracked-store latest files."""

    def __init__(self, raw_dir: Path, timeout_seconds: int = 1200) -> None:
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
        self, scraper_key: str, file_types: list[str], exact_names: list[str], default_logical_type: str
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
                downloaded.append(
                    DownloadedFile(scraper_key, _classify_file_type(p.name, default_logical_type), target)
                )
        return downloaded

    @staticmethod
    def _pick_latest_per_store(
        names: list[str],
        pattern: re.Pattern[str],
        targets: TrackedStoreSet,
        expected_chain_id: str | None = None,
    ) -> list[str]:
        """Select latest file per tracked `(sub_chain_id, store_code)`.

        Matches exact `(sub_chain_id, store_code)` first; falls back to `(any_sub, store_code)`
        only when that `store_code` has a single unambiguous sub-chain on the remote portal
        (needed for Yohananof `000` vs `001` and Shufersal Universe `002` vs `8`).
        """
        target_pairs, plain_codes = _normalize_tracked_targets(targets)

        best_by_pair: dict[tuple[str, str], tuple[tuple[str, str], str]] = {}
        by_store_code: dict[str, list[tuple[str, tuple[str, str], str]]] = collections.defaultdict(list)

        for n in names:
            m = pattern.match(n)
            if not m:
                continue
            if expected_chain_id and m["chain"] != expected_chain_id:
                continue
            sub_id = normalize_store_code(m["sub"])
            sc = normalize_store_code(m["store"])
            ts_key = (m["date"], m["time"].ljust(6, "0"))
            prev = best_by_pair.get((sub_id, sc))
            if prev is None or ts_key >= prev[0]:
                best_by_pair[(sub_id, sc)] = (ts_key, n)

        for (sub_id, sc), (ts_key, fname) in best_by_pair.items():
            by_store_code[sc].append((sub_id, ts_key, fname))

        chosen: set[str] = set()

        # Count how many tracked pairs share the same store_code to block ambiguous fallback
        tracked_code_counts = collections.Counter(sc for _, sc in target_pairs)

        for sub_id, sc in target_pairs:
            exact = best_by_pair.get((sub_id, sc))
            if exact is not None:
                chosen.add(exact[1])
                continue
            # Fallback only when store_code is unambiguous both in tracked_pairs and on portal
            candidates = by_store_code.get(sc, [])
            if tracked_code_counts[sc] == 1 and len(candidates) == 1:
                chosen.add(candidates[0][2])

        for sc in plain_codes:
            candidates = by_store_code.get(sc, [])
            if len(candidates) == 1:
                chosen.add(candidates[0][2])
            elif len(candidates) > 1:
                # Pick newest if caller only passed plain store_code
                chosen.add(max(candidates, key=lambda x: x[1])[2])

        return sorted(chosen)

    def download_stores(self, scraper_key: str) -> list[DownloadedFile]:
        names = self._list_remote_files(scraper_key, ["STORE_FILE"])
        if not names:
            return []
        min_dt = dt.datetime.min.replace(tzinfo=dt.timezone.utc)
        latest = max(names, key=lambda n: (parse_filename_published_at(n) or min_dt, n))
        return self._download_exact_names(scraper_key, ["STORE_FILE"], [latest], "Stores")

    def download_latest_price_full_for_stores(
        self, scraper_key: str, tracked_store_codes: TrackedStoreSet
    ) -> list[DownloadedFile]:
        if not tracked_store_codes:
            return []
        expected_cid = str(CHAINS_REGISTRY.get(scraper_key, {}).get("chain_id") or "") or None
        names = self._list_remote_files(scraper_key, ["PRICE_FULL_FILE"])
        chosen = self._pick_latest_per_store(names, PRICE_FULL_NAME_RE, tracked_store_codes, expected_cid)
        return self._download_exact_names(scraper_key, ["PRICE_FULL_FILE"], chosen, "PriceFull")

    def download_latest_promo_full_for_stores(
        self, scraper_key: str, tracked_store_codes: TrackedStoreSet
    ) -> list[DownloadedFile]:
        if not tracked_store_codes:
            return []
        expected_cid = str(CHAINS_REGISTRY.get(scraper_key, {}).get("chain_id") or "") or None
        names = self._list_remote_files(scraper_key, ["PROMO_FULL_FILE"])
        chosen = self._pick_latest_per_store(names, PROMO_FULL_NAME_RE, tracked_store_codes, expected_cid)
        return self._download_exact_names(scraper_key, ["PROMO_FULL_FILE"], chosen, "PromoFull")

    def download_daily_for_stores(
        self, scraper_key: str, tracked_store_codes: TrackedStoreSet
    ) -> list[DownloadedFile]:
        """Single-pass listing + single-pass download for both PriceFull and PromoFull of tracked stores."""
        if not tracked_store_codes:
            return []
        expected_cid = str(CHAINS_REGISTRY.get(scraper_key, {}).get("chain_id") or "") or None
        file_types = ["PRICE_FULL_FILE", "PROMO_FULL_FILE"]
        names = self._list_remote_files(scraper_key, file_types)
        chosen_pf = self._pick_latest_per_store(names, PRICE_FULL_NAME_RE, tracked_store_codes, expected_cid)
        chosen_pr = self._pick_latest_per_store(names, PROMO_FULL_NAME_RE, tracked_store_codes, expected_cid)
        return self._download_exact_names(scraper_key, file_types, chosen_pf + chosen_pr, "PriceFull")
