"""Israeli supermarket studio packshot image resolver by barcode (with multi-CDN fallback)."""
from __future__ import annotations

import datetime as dt
import time
from contextlib import nullcontext

import httpx
import psycopg

PACKSHOT_USER_AGENT = "Mozilla/5.0 (compatible; supermarket-compare-il/0.2)"

PACKSHOT_URL_TEMPLATES: tuple[str, ...] = (
    "https://img.rami-levy.co.il/product/{barcode}/large.jpg",
    "https://m.pricez.co.il/ProductPictures/{barcode}.jpg",
)


def fetch_packshot_image_url(client: httpx.Client, barcode: str) -> tuple[str | None, bool]:
    """Check Israeli grocery packshot CDNs for a barcode.

    Returns (image_url_or_none, mark_as_checked).
    """
    bc = barcode.strip()
    if not bc or not bc.isdigit():
        return None, True

    saw_transient_error = False
    for tmpl in PACKSHOT_URL_TEMPLATES:
        url = tmpl.format(barcode=bc)
        try:
            resp = client.head(url)
            if resp.status_code == 405:
                resp = client.get(url)
        except httpx.HTTPError:
            saw_transient_error = True
            continue

        ctype = (resp.headers.get("content-type") or "").lower()
        if resp.status_code == 200 and ("image/" in ctype or not ctype):
            return url, True
        if resp.status_code >= 500 or resp.status_code == 429:
            saw_transient_error = True

    return None, (not saw_transient_error)


# Backwards-compatible alias used by API / tests
fetch_off_image_url = fetch_packshot_image_url


def resolve_product_images(
    conn: psycopg.Connection,
    barcodes: list[str],
    client: httpx.Client | None = None,
    delay_seconds: float = 0.05,
) -> dict[str, str | None]:
    """Return {barcode: image_url} for `barcodes`, querying packshot CDNs for unchecked rows."""
    clean_bcs = list(dict.fromkeys(b.strip() for b in barcodes if b and b.strip()))
    if not clean_bcs:
        return {}

    existing: dict[str, str | None] = {}
    unchecked: list[str] = []
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT barcode, image_url, image_checked_at
              FROM products
             WHERE barcode = ANY(%s);
            """,
            (clean_bcs,),
        )
        for bc, img_url, checked_at in cur.fetchall():
            existing[str(bc)] = img_url
            if checked_at is None:
                unchecked.append(str(bc))

    if not unchecked:
        return existing

    cm = (
        nullcontext(client)
        if client is not None
        else httpx.Client(
            headers={"User-Agent": PACKSHOT_USER_AGENT},
            timeout=8.0,
            follow_redirects=True,
        )
    )
    now_utc = dt.datetime.now(dt.timezone.utc)
    fetched_updates: list[tuple[str | None, dt.datetime, str]] = []

    with cm as http_client:
        for idx, bc in enumerate(unchecked):
            if idx > 0 and delay_seconds > 0:
                time.sleep(delay_seconds)
            img_url, mark_checked = fetch_packshot_image_url(http_client, bc)
            existing[bc] = img_url
            if mark_checked:
                fetched_updates.append((img_url, now_utc, bc))

    if fetched_updates:
        with conn.cursor() as cur:
            cur.executemany(
                """
                UPDATE products
                   SET image_url = %s,
                       image_checked_at = %s
                 WHERE barcode = %s;
                """,
                fetched_updates,
            )
        conn.commit()

    return existing
