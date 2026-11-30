"""Local disk product image cache + polite one-time packshot downloader (Approach 2).

Priority order for every barcode:
1. Local disk file under `<raw_dir>/_images/<prefix>/<barcode>.jpg` (served directly, 0 external requests).
2. If never checked before: one-time download from Israeli packshot CDNs (Rami Levy CDN -> Pricez CDN),
   saved atomically to local disk forever and recorded in `products.image_url` / `products.image_checked_at`.
3. If neither CDN has an image: mark `image_checked_at = NOW()` with `image_url = NULL` so we never
   re-query external servers, and the UI renders the Category SVG Icon fallback (Option C).
"""
from __future__ import annotations

import datetime as dt
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

import httpx
import psycopg

logger = logging.getLogger(__name__)

PACKSHOT_USER_AGENT = "Mozilla/5.0 (compatible; supermarket-compare-il/0.2)"

PACKSHOT_URL_TEMPLATES: tuple[str, ...] = (
    "https://img.rami-levy.co.il/product/{barcode}/medium.jpg",
    "https://img.rami-levy.co.il/product/{barcode}/large.jpg",
    "https://m.pricez.co.il/ProductPictures/{barcode}.jpg",
)

JPEG_MAGIC = b"\xff\xd8"
PNG_MAGIC = b"\x89PNG"
WEBP_MAGIC = b"RIFF"

MIN_IMAGE_BYTES = 400
MAX_IMAGE_BYTES = 2 * 1024 * 1024  # 2 MB upper bound per packshot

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


def download_packshot_bytes(client: httpx.Client, barcode: str) -> tuple[bytes | None, bool]:
    """Download studio packshot image bytes for `barcode` with strict type & size limits.

    Returns `(image_bytes_or_none, mark_as_checked)`.
    - `mark_as_checked = True` when an image was downloaded OR all sources definitively returned 4xx/invalid.
    - `mark_as_checked = False` if a transient network/rate-limit error prevented checking.
    """
    bc = barcode.strip()
    if not is_valid_barcode_key(bc):
        return None, True

    saw_transient_error = False
    for tmpl in PACKSHOT_URL_TEMPLATES:
        url = tmpl.format(barcode=bc)
        try:
            with client.stream("GET", url) as resp:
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
                elif resp.status_code == 429 or resp.status_code >= 500:
                    saw_transient_error = True
        except httpx.HTTPError:
            saw_transient_error = True
            continue

    return None, (not saw_transient_error)


def save_image_bytes_atomic(dest_path: Path, data: bytes) -> None:
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(f".tmp.{os.getpid()}.{threading.get_ident()}")
    tmp_path.write_bytes(data)
    tmp_path.replace(dest_path)


def ensure_local_image_file(
    raw_dir: Path,
    barcode: str,
    client: httpx.Client | None = None,
) -> tuple[Path | None, bool]:
    """Ensure `<raw_dir>/_images/<prefix>/<barcode>.jpg` exists on disk.

    Returns `(path_if_available, mark_as_checked)`.
    """
    bc = barcode.strip()
    if not is_valid_barcode_key(bc):
        return None, True

    dest = local_image_disk_path(raw_dir, bc)
    if dest.is_file() and MIN_IMAGE_BYTES <= dest.stat().st_size <= MAX_IMAGE_BYTES:
        return dest, True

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
        img_bytes, mark_checked = download_packshot_bytes(http_client, bc)

    if img_bytes is not None:
        save_image_bytes_atomic(dest, img_bytes)
        return dest, True
    return None, mark_checked


# Backwards-compatible helper signature for unit/API mocking
def fetch_off_image_url(client: httpx.Client, barcode: str, raw_dir: Path | None = None) -> tuple[str | None, bool]:
    bc = barcode.strip()
    if raw_dir is not None:
        p, mark = ensure_local_image_file(raw_dir, bc, client=client)
        return (local_image_rel_url(bc) if p is not None else None), mark

    img_bytes, mark = download_packshot_bytes(client, bc)
    return (local_image_rel_url(bc) if img_bytes is not None else None), mark


def resolve_product_images(
    conn: psycopg.Connection,
    barcodes: list[str],
    raw_dir: Path,
) -> dict[str, str | None]:
    cache_product_images_to_disk(conn, raw_dir, barcodes)
    out: dict[str, str | None] = {}
    with conn.cursor() as cur:
        cur.execute("SELECT barcode, image_url FROM products WHERE barcode = ANY(%s);", (barcodes,))
        for bc, u in cur.fetchall():
            out[str(bc)] = u
    return out


def cache_product_images_to_disk(
    conn: psycopg.Connection,
    raw_dir: Path,
    barcodes: list[str],
    max_workers: int = 6,
    per_request_delay: float = 0.06,
) -> dict[str, int]:
    """Download and cache studio packshots onto local disk for `barcodes`, updating `products`."""
    clean_bcs = list(dict.fromkeys(b.strip() for b in barcodes if b and b.strip()))
    if not clean_bcs:
        return {"total": 0, "already_on_disk": 0, "downloaded": 0, "missing": 0, "transient_errors": 0}

    already_disk = 0
    to_fetch: list[str] = []
    disk_backfill_updates: list[tuple[str, dt.datetime, str]] = []
    now_utc = dt.datetime.now(dt.timezone.utc)

    for bc in clean_bcs:
        p = local_image_disk_path(raw_dir, bc)
        if p.is_file() and p.stat().st_size >= 400:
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
            "total": len(clean_bcs),
            "already_on_disk": already_disk,
            "downloaded": 0,
            "missing": 0,
            "transient_errors": 0,
        }

    # Process in chunks of 200 so DB commits incrementally and progress is logged cleanly
    chunk_size = 200
    with httpx.Client(
        headers={"User-Agent": PACKSHOT_USER_AGENT},
        timeout=8.0,
        follow_redirects=False,
        limits=httpx.Limits(max_connections=max_workers + 2, max_keepalive_connections=max_workers),
    ) as client:

        def _worker(bc: str) -> tuple[str, str | None, bool]:
            if per_request_delay > 0:
                time.sleep(per_request_delay)
            path, mark_checked = ensure_local_image_file(raw_dir, bc, client=client)
            if path is not None:
                return bc, local_image_rel_url(bc), True
            return bc, None, mark_checked

        for offset in range(0, len(to_fetch), chunk_size):
            batch = to_fetch[offset : offset + chunk_size]
            if max_workers <= 1:
                batch_res = [_worker(b) for b in batch]
            else:
                with ThreadPoolExecutor(max_workers=min(max_workers, len(batch))) as pool:
                    batch_res = list(pool.map(_worker, batch))

            ts = dt.datetime.now(dt.timezone.utc)
            db_updates: list[tuple[str | None, dt.datetime, str]] = []
            for bc, rel_url, mark_checked in batch_res:
                if rel_url is not None:
                    downloaded += 1
                    db_updates.append((rel_url, ts, bc))
                elif mark_checked:
                    missing += 1
                    db_updates.append((None, ts, bc))
                else:
                    transient += 1

            if db_updates:
                with conn.cursor() as cur:
                    cur.executemany(
                        "UPDATE products SET image_url = %s, image_checked_at = %s WHERE barcode = %s;",
                        db_updates,
                    )
                conn.commit()

            logger.info(
                "Image cache progress: %d/%d processed (downloaded=%d, no_image=%d, transient=%d)",
                min(offset + chunk_size, len(to_fetch)),
                len(to_fetch),
                downloaded,
                missing,
                transient,
            )

    return {
        "total": len(clean_bcs),
        "already_on_disk": already_disk,
        "downloaded": downloaded,
        "missing": missing,
        "transient_errors": transient,
    }
