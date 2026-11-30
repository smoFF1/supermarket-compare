"""Local disk product image cache + polite manual Rami Levy CDN fetcher (M2.1).

Rules (SPEC / M2.1):
1. `IMAGE_FETCH_ENABLED` defaults to `False` everywhere (code, `.env.example`, `docker-compose.yml`).
2. When `IMAGE_FETCH_ENABLED` is `False`, NO code path makes any outbound HTTP request and
   `products.image_checked_at` / `products.image_url` are NEVER written.
3. Only the Rami Levy CDN (`img.rami-levy.co.il`) is used when explicitly enabled for a manual CLI run,
   identifying honestly as `supermarket-compare/<version> (+https://github.com/smoFF1/supermarket-compare)`,
   checking `robots.txt` once per run per host, enforcing `<= 1` request/sec/host, and stopping the run
   immediately on HTTP `403` or `429`.
"""
from __future__ import annotations

import datetime as dt
import logging
import os
import threading
import time
import urllib.parse
import urllib.robotparser
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path

import httpx
import psycopg

from app.config import APP_VERSION, get_settings

logger = logging.getLogger(__name__)

PACKSHOT_USER_AGENT = (
    f"supermarket-compare/{APP_VERSION} (+https://github.com/smoFF1/supermarket-compare)"
)

PACKSHOT_URL_TEMPLATES: tuple[str, ...] = (
    "https://img.rami-levy.co.il/product/{barcode}/medium.jpg",
    "https://img.rami-levy.co.il/product/{barcode}/large.jpg",
)

JPEG_MAGIC = b"\xff\xd8"
PNG_MAGIC = b"\x89PNG"
WEBP_MAGIC = b"RIFF"

MIN_IMAGE_BYTES = 400
MAX_IMAGE_BYTES = 2 * 1024 * 1024  # 2 MB upper bound per packshot
MIN_HOST_INTERVAL_SEC = 1.01  # Strictly <= 1 request/second per host

_BARCODE_LOCKS_GUARD = threading.Lock()
_BARCODE_LOCKS: dict[str, threading.Lock] = {}


def is_valid_barcode_key(barcode: str) -> bool:
    """Only canonical 8-digit (EAN-8) or 13-digit (EAN-13) numeric barcodes are valid."""
    bc = barcode.strip()
    return bc.isdigit() and len(bc) in (8, 13)


def get_barcode_fetch_lock(barcode: str) -> threading.Lock:
    bc = barcode.strip()
    with _BARCODE_LOCKS_GUARD:
        lock = _BARCODE_LOCKS.get(bc)
        if lock is None:
            if len(_BARCODE_LOCKS) > 2048:
                _BARCODE_LOCKS.clear()
            lock = threading.Lock()
            _BARCODE_LOCKS[bc] = lock
        return lock


def local_image_rel_url(barcode: str) -> str:
    return f"/api/v1/products/{barcode.strip()}/image"


def local_image_disk_path(raw_dir: Path, barcode: str) -> Path:
    bc = barcode.strip()
    prefix = bc[:3] if len(bc) >= 3 else "misc"
    return raw_dir / "_images" / prefix / f"{bc}.jpg"


def has_local_image_file(raw_dir: Path, barcode: str) -> bool:
    """Return True strictly when a valid cached image file already exists on local disk."""
    bc = barcode.strip()
    if not is_valid_barcode_key(bc):
        return False
    p = local_image_disk_path(raw_dir, bc)
    if not p.is_file():
        return False
    size = p.stat().st_size
    return MIN_IMAGE_BYTES <= size <= MAX_IMAGE_BYTES


def detect_image_media_type(head_bytes: bytes) -> str:
    if head_bytes.startswith(PNG_MAGIC):
        return "image/png"
    if head_bytes.startswith(WEBP_MAGIC):
        return "image/webp"
    return "image/jpeg"


def _is_valid_image_payload(content: bytes, content_type: str) -> bool:
    if not (MIN_IMAGE_BYTES <= len(content) <= MAX_IMAGE_BYTES):
        return False
    ct = (content_type or "").split(";", 1)[0].strip().lower()
    if not ct.startswith("image/"):
        return False
    if content.startswith((JPEG_MAGIC, PNG_MAGIC)):
        return True
    if content.startswith(WEBP_MAGIC) and content[8:12] == b"WEBP":
        return True
    return False


class PolitePackshotFetcher:
    """Run-scoped polite fetcher enforcing robots.txt, <=1 req/s/host, and stop-on-403/429."""

    def __init__(
        self,
        client: httpx.Client,
        min_interval_sec: float = MIN_HOST_INTERVAL_SEC,
        monotonic_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.client = client
        self.min_interval_sec = min_interval_sec
        self._monotonic = monotonic_fn
        self._sleep = sleep_fn
        self._last_req_ts: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._robots_transient_hosts: set[str] = set()
        self.stopped_status: int | None = None
        self.skipped_robots: int = 0

    def _throttle_host(self, host: str) -> None:
        now = self._monotonic()
        prev = self._last_req_ts.get(host)
        if prev is not None:
            elapsed = now - prev
            if elapsed < self.min_interval_sec:
                self._sleep(self.min_interval_sec - elapsed)
        self._last_req_ts[host] = self._monotonic()

    def _ensure_robots(self, scheme: str, host: str) -> urllib.robotparser.RobotFileParser | None:
        if host in self._robots:
            return self._robots[host]
        if host in self._robots_transient_hosts:
            return None

        robots_url = f"{scheme}://{host}/robots.txt"
        self._throttle_host(host)
        try:
            resp = self.client.get(robots_url)
        except httpx.HTTPError:
            self._robots_transient_hosts.add(host)
            return None

        if resp.status_code in (403, 429):
            self.stopped_status = resp.status_code
            logger.warning("Stopping image fetch run: HTTP %d while fetching %s", resp.status_code, robots_url)
            self._robots[host] = None
            return None

        if resp.status_code == 200:
            rp = urllib.robotparser.RobotFileParser()
            rp.parse(resp.text.splitlines())
            self._robots[host] = rp
            return rp

        if resp.status_code in (404, 410):
            # Standard RFC 9309: missing robots.txt allows crawling
            rp_allow = urllib.robotparser.RobotFileParser()
            rp_allow.parse([])
            self._robots[host] = rp_allow
            return rp_allow

        self._robots_transient_hosts.add(host)
        return None

    def is_url_allowed(self, url: str) -> bool:
        parts = urllib.parse.urlsplit(url)
        scheme = parts.scheme or "https"
        host = parts.netloc
        rp = self._ensure_robots(scheme, host)
        if self.stopped_status is not None or rp is None:
            return False
        if not rp.can_fetch(PACKSHOT_USER_AGENT, url):
            self.skipped_robots += 1
            return False
        return True

    def fetch_barcode_bytes(self, barcode: str) -> tuple[bytes | None, bool]:
        """Fetch packshot bytes for `barcode`.

        Returns `(image_bytes_or_none, mark_as_checked)`.
        Never makes outbound requests if `IMAGE_FETCH_ENABLED` is False or after `403`/`429`.
        """
        if not get_settings().image_fetch_enabled or self.stopped_status is not None:
            return None, False

        bc = barcode.strip()
        if not is_valid_barcode_key(bc):
            return None, False

        saw_non_definitive = False
        for tmpl in PACKSHOT_URL_TEMPLATES:
            if self.stopped_status is not None:
                return None, False

            url = tmpl.format(barcode=bc)
            host = urllib.parse.urlsplit(url).netloc
            if not self.is_url_allowed(url):
                saw_non_definitive = True
                if self.stopped_status is not None:
                    return None, False
                continue

            self._throttle_host(host)
            try:
                with self.client.stream("GET", url) as resp:
                    if resp.status_code in (403, 429):
                        self.stopped_status = resp.status_code
                        logger.warning(
                            "Stopping image fetch run immediately on HTTP %d for %s",
                            resp.status_code,
                            url,
                        )
                        return None, False

                    if resp.status_code == 200:
                        ctype = resp.headers.get("content-type") or ""
                        media_type = ctype.split(";", 1)[0].strip().lower()
                        if not media_type.startswith("image/"):
                            continue

                        cl_header = resp.headers.get("content-length")
                        if cl_header and cl_header.isdigit():
                            cl_val = int(cl_header)
                            if cl_val < MIN_IMAGE_BYTES or cl_val > MAX_IMAGE_BYTES:
                                continue

                        buf = bytearray()
                        too_large = False
                        for chunk in resp.iter_bytes(chunk_size=32768):
                            buf.extend(chunk)
                            if len(buf) > MAX_IMAGE_BYTES:
                                too_large = True
                                break

                        if not too_large:
                            data = bytes(buf)
                            if _is_valid_image_payload(data, ctype):
                                return data, True
                    elif resp.status_code >= 500:
                        saw_non_definitive = True
            except httpx.HTTPError:
                saw_non_definitive = True
                continue

        return None, (not saw_non_definitive)


def download_packshot_bytes(
    client: httpx.Client,
    barcode: str,
    fetcher: PolitePackshotFetcher | None = None,
) -> tuple[bytes | None, bool]:
    """Download studio packshot image bytes for `barcode` when `IMAGE_FETCH_ENABLED` is True."""
    if not get_settings().image_fetch_enabled:
        return None, False
    active_fetcher = fetcher or PolitePackshotFetcher(client)
    return active_fetcher.fetch_barcode_bytes(barcode)


def save_image_bytes_atomic(dest_path: Path, data: bytes) -> None:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(f".tmp.{os.getpid()}.{threading.get_ident()}")
    tmp_path.write_bytes(data)
    tmp_path.replace(dest_path)


def ensure_local_image_file(
    raw_dir: Path,
    barcode: str,
    client: httpx.Client | None = None,
    fetcher: PolitePackshotFetcher | None = None,
) -> tuple[Path | None, bool]:
    """Ensure `<raw_dir>/_images/<prefix>/<barcode>.jpg` exists on disk.

    When `IMAGE_FETCH_ENABLED` is False, serves ONLY already-cached disk files and never makes
    outbound requests or marks products as checked.
    """
    bc = barcode.strip()
    if not is_valid_barcode_key(bc):
        return None, False

    dest = local_image_disk_path(raw_dir, bc)
    if has_local_image_file(raw_dir, bc):
        return dest, True

    if not get_settings().image_fetch_enabled:
        return None, False

    cm = (
        nullcontext(client)
        if client is not None
        else httpx.Client(
            headers={"User-Agent": PACKSHOT_USER_AGENT},
            timeout=5.0,
            follow_redirects=False,
        )
    )
    with cm as http_client:
        img_bytes, mark_checked = download_packshot_bytes(http_client, bc, fetcher=fetcher)

    if img_bytes is not None:
        save_image_bytes_atomic(dest, img_bytes)
        return dest, True
    return None, mark_checked


def cache_product_images_to_disk(
    conn: psycopg.Connection,
    raw_dir: Path,
    barcodes: list[str],
    min_interval_sec: float = MIN_HOST_INTERVAL_SEC,
    client: httpx.Client | None = None,
) -> dict[str, int | bool | None]:
    """Sequential polite downloader for manual CLI runs (`IMAGE_FETCH_ENABLED=true` required)."""
    if not get_settings().image_fetch_enabled:
        return {
            "fetch_enabled": False,
            "total": 0,
            "already_on_disk": 0,
            "downloaded": 0,
            "missing": 0,
            "skipped_robots": 0,
            "transient_errors": 0,
            "stopped_status": None,
        }

    clean_bcs = [
        b
        for b in dict.fromkeys(b.strip() for b in barcodes if b and b.strip())
        if is_valid_barcode_key(b)
    ]
    if not clean_bcs:
        return {
            "fetch_enabled": True,
            "total": 0,
            "already_on_disk": 0,
            "downloaded": 0,
            "missing": 0,
            "skipped_robots": 0,
            "transient_errors": 0,
            "stopped_status": None,
        }

    # Filter strictly to barcodes that actually exist in `products`
    with conn.cursor() as cur:
        cur.execute("SELECT barcode FROM products WHERE barcode = ANY(%s);", (clean_bcs,))
        existing_set = {str(r[0]) for r in cur.fetchall()}
    clean_bcs = [b for b in clean_bcs if b in existing_set]

    already_disk = 0
    to_fetch: list[str] = []
    disk_backfill_updates: list[tuple[str, dt.datetime, str]] = []
    now_utc = dt.datetime.now(dt.timezone.utc)

    for bc in clean_bcs:
        if has_local_image_file(raw_dir, bc):
            already_disk += 1
            disk_backfill_updates.append((local_image_rel_url(bc), now_utc, bc))
        else:
            to_fetch.append(bc)

    if disk_backfill_updates:
        with conn.cursor() as cur:
            cur.executemany(
                "UPDATE products SET image_url = %s, image_checked_at = %s WHERE barcode = %s;",
                disk_backfill_updates,
            )
        conn.commit()

    downloaded = 0
    missing = 0
    transient = 0

    if not to_fetch:
        return {
            "fetch_enabled": True,
            "total": len(clean_bcs),
            "already_on_disk": already_disk,
            "downloaded": 0,
            "missing": 0,
            "skipped_robots": 0,
            "transient_errors": 0,
            "stopped_status": None,
        }

    cm = (
        nullcontext(client)
        if client is not None
        else httpx.Client(
            headers={"User-Agent": PACKSHOT_USER_AGENT},
            timeout=8.0,
            follow_redirects=False,
        )
    )
    with cm as http_client:
        fetcher = PolitePackshotFetcher(http_client, min_interval_sec=min_interval_sec)
        for idx, bc in enumerate(to_fetch, start=1):
            if fetcher.stopped_status is not None:
                break

            path, mark_checked = ensure_local_image_file(
                raw_dir, bc, client=http_client, fetcher=fetcher
            )
            if fetcher.stopped_status is not None:
                break

            ts = dt.datetime.now(dt.timezone.utc)
            if path is not None:
                downloaded += 1
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE products SET image_url = %s, image_checked_at = %s WHERE barcode = %s;",
                        (local_image_rel_url(bc), ts, bc),
                    )
                conn.commit()
            elif mark_checked:
                missing += 1
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE products SET image_url = NULL, image_checked_at = %s WHERE barcode = %s;",
                        (ts, bc),
                    )
                conn.commit()
            else:
                transient += 1

            if idx % 50 == 0 or idx == len(to_fetch):
                logger.info(
                    "Image cache progress: %d/%d processed (saved=%d, missing=%d, skipped_robots=%d)",
                    idx,
                    len(to_fetch),
                    downloaded,
                    missing,
                    fetcher.skipped_robots,
                )

    return {
        "fetch_enabled": True,
        "total": len(clean_bcs),
        "already_on_disk": already_disk,
        "downloaded": downloaded,
        "missing": missing,
        "skipped_robots": fetcher.skipped_robots,
        "transient_errors": transient,
        "stopped_status": fetcher.stopped_status,
    }
