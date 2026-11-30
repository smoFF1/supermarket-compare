"""Open Food Facts (CC-BY-SA) product image resolver by barcode."""
from __future__ import annotations

import datetime as dt
import time
from contextlib import nullcontext

import httpx
import psycopg

OFF_USER_AGENT = (
    "supermarket-compare-il/0.2 "
    "(https://github.com/smoFF1; CC-BY-SA product thumbnail lookup)"
)
OFF_PRODUCT_URL = "https://world.openfoodfacts.org/api/v2/product/{barcode}"


def fetch_off_image_url(client: httpx.Client, barcode: str) -> tuple[str | None, bool]:
    """Query Open Food Facts for a single barcode.

    Returns (image_url_or_none, mark_as_checked).
    - mark_as_checked is True on 200 or 404 (definitive answer), False on transient errors.
    """
    bc = barcode.strip()
    if not bc or not bc.isdigit():
        return None, True
    try:
        resp = client.get(
            OFF_PRODUCT_URL.format(barcode=bc),
            params={"fields": "code,image_front_small_url,image_front_url"},
        )
    except httpx.HTTPError:
        return None, False

    if resp.status_code == 404:
        return None, True
    if resp.status_code != 200:
        return None, False

    try:
        payload = resp.json()
    except ValueError:
        return None, False

    prod = payload.get("product")
    if not isinstance(prod, dict):
        return None, True

    url = (prod.get("image_front_small_url") or prod.get("image_front_url") or "").strip()
    if url.startswith("http://") or url.startswith("https://"):
        return url[:500], True
    return None, True


def resolve_product_images(
    conn: psycopg.Connection,
    barcodes: list[str],
    client: httpx.Client | None = None,
    delay_seconds: float = 0.15,
) -> dict[str, str | None]:
    """Return {barcode: image_url} for `barcodes`, querying Open Food Facts politely for unchecked rows."""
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
            headers={"User-Agent": OFF_USER_AGENT},
            timeout=10.0,
            follow_redirects=True,
        )
    )
    now_utc = dt.datetime.now(dt.timezone.utc)
    fetched_updates: list[tuple[str | None, dt.datetime, str]] = []

    with cm as http_client:
        for idx, bc in enumerate(unchecked):
            if idx > 0 and delay_seconds > 0:
                time.sleep(delay_seconds)
            img_url, mark_checked = fetch_off_image_url(http_client, bc)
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
