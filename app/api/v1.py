from __future__ import annotations

import csv
import datetime as dt
import logging
import threading
from decimal import Decimal
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query
from fastapi.responses import FileResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db, get_psycopg_conn
from app.etl.images import (
    cache_product_images_to_disk,
    detect_image_media_type,
    ensure_local_image_file,
    get_barcode_fetch_lock,
    has_local_image_file,
    is_valid_barcode_key,
    local_image_disk_path,
    local_image_rel_url,
)
from app.etl.normalize import ISRAEL_TZ, is_suspect_price_mismatch, normalize_search_text
from app.schemas import (
    CategoryOut,
    ChainFreshnessOut,
    CityCentroidOut,
    NearbyStoreOut,
    ProductPricesResponse,
    ProductSearchItemOut,
    ProductSearchResponse,
    ResolveImagesRequest,
    ResolveImagesResponse,
    StoreFreshnessOut,
    StorePriceOfferOut,
    StorePromoItemOut,
    SystemFreshnessResponse,
)

router = APIRouter(prefix="/api/v1", tags=["v1"])
logger = logging.getLogger(__name__)

_INFLIGHT_RESOLVE_LOCK = threading.Lock()
_INFLIGHT_RESOLVE_BARCODES: set[str] = set()


def _escape_sql_like(value: str) -> str:
    r"""Escape `\`, `%`, and `_` so literal percentages like `חלב 3%` never act as SQL wildcards."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _warm_unchecked_images_bg(raw_dir: Path, barcodes: list[str]) -> None:
    try:
        with get_psycopg_conn() as conn:
            cache_product_images_to_disk(conn, raw_dir, barcodes)
    except Exception:  # noqa: BLE001
        logger.warning("Background image warm-up failed for %d barcodes", len(barcodes), exc_info=True)
    finally:
        with _INFLIGHT_RESOLVE_LOCK:
            _INFLIGHT_RESOLVE_BARCODES.difference_update(barcodes)


def _find_mismatch_suspect_barcodes(db: Session, suspect_barcodes: list[str]) -> set[str]:
    """Among barcodes already flagged `price_ratio_suspect=True` (ratio > 2.5), return the subset
    that also look like a barcode/pack mismatch (`^729000000\\d{4}$`, `^977`, or token Jaccard < 0.35)."""
    if not suspect_barcodes:
        return set()
    obs_rows = db.execute(
        text(
            """
            SELECT barcode, raw_name
              FROM product_name_observations
             WHERE barcode = ANY(:bcs)
             ORDER BY barcode ASC, chain_id ASC;
            """
        ),
        {"bcs": suspect_barcodes},
    ).mappings()
    names_by_bc: dict[str, list[str]] = {}
    for r in obs_rows:
        names_by_bc.setdefault(str(r["barcode"]), []).append(str(r["raw_name"]))
    return {
        bc
        for bc in suspect_barcodes
        if is_suspect_price_mismatch(bc, names_by_bc.get(bc, []))
    }


def _freshness_threshold_hours(now_utc: dt.datetime) -> float:
    """SPEC Section 10: >72h across Shabbat/Sunday recovery & Israeli holidays, >48h on weekdays."""
    now_il = now_utc.astimezone(ISRAEL_TZ)
    if now_il.weekday() in (5, 6):
        return 72.0
    try:
        import holidays

        il_holidays = holidays.country_holidays("IL", years={now_il.year, now_il.year - 1})
        if now_il.date() in il_holidays or (now_il.date() - dt.timedelta(days=1)) in il_holidays:
            return 72.0
    except Exception:  # noqa: BLE001
        pass
    return 48.0


def _is_chain_stale(last_ok: dt.datetime | None, now_utc: dt.datetime) -> bool:
    if last_ok is None:
        return True
    threshold_hours = _freshness_threshold_hours(now_utc)
    return (now_utc - last_ok).total_seconds() > threshold_hours * 3600.0


def _resolve_geo_params(
    lat: float | None,
    lng: float | None,
    x_user_lat: float | None,
    x_user_lng: float | None,
    require_coords: bool = False,
) -> tuple[float | None, float | None]:
    """Resolve user coordinates from privacy-preserving headers (`X-User-Lat`/`X-User-Lng`) or query params."""
    eff_lat = lat if lat is not None else x_user_lat
    eff_lng = lng if lng is not None else x_user_lng

    if (eff_lat is None) != (eff_lng is None):
        raise HTTPException(status_code=422, detail="יש לספק גם lat וגם lng יחד")
    if require_coords and (eff_lat is None or eff_lng is None):
        raise HTTPException(status_code=422, detail="חסרות קואורדינטות לחיפוש סניפים קרובים")
    if eff_lat is not None and not (-90.0 <= eff_lat <= 90.0):
        raise HTTPException(status_code=422, detail="ערך lat מחוץ לטווח החוקי")
    if eff_lng is not None and not (-180.0 <= eff_lng <= 180.0):
        raise HTTPException(status_code=422, detail="ערך lng מחוץ לטווח החוקי")
    return eff_lat, eff_lng


@router.get("/cities", response_model=list[CityCentroidOut])
def list_cities() -> list[CityCentroidOut]:
    csv_path = get_settings().data_dir / "city_centroids.csv"
    if not csv_path.exists():
        return []
    out: list[CityCentroidOut] = []
    with csv_path.open("r", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            out.append(
                CityCentroidOut(
                    city_he=row["city_he"].strip(),
                    lat=float(row["lat"]),
                    lng=float(row["lng"]),
                )
            )
    return out


@router.get("/stores/nearby", response_model=list[NearbyStoreOut])
def get_nearby_stores(
    lat: float | None = Query(None, ge=-90.0, le=90.0),
    lng: float | None = Query(None, ge=-180.0, le=180.0),
    radius_km: float = Query(5.0, ge=0.5, le=50.0),
    x_user_lat: float | None = Header(None, alias="X-User-Lat"),
    x_user_lng: float | None = Header(None, alias="X-User-Lng"),
    db: Session = Depends(get_db),
) -> list[NearbyStoreOut]:
    eff_lat, eff_lng = _resolve_geo_params(lat, lng, x_user_lat, x_user_lng, require_coords=True)
    assert eff_lat is not None and eff_lng is not None

    now_utc = dt.datetime.now(dt.timezone.utc)
    rows = db.execute(
        text(
            """
            SELECT s.id AS store_id,
                   s.chain_id,
                   c.name_he AS chain_name_he,
                   s.sub_chain_id,
                   s.sub_chain_name,
                   s.store_code,
                   s.name,
                   s.address_raw,
                   s.city,
                   s.match_quality,
                    ROUND((ST_Distance(
                      s.location,
                      ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography
                    ) / 1000.0)::numeric, 2) AS distance_km,
                    s.last_synced_at,
                    s.last_file_published_at
               FROM stores s
               JOIN chains c ON c.chain_id = s.chain_id
              WHERE s.is_tracked = TRUE
                AND c.is_active = TRUE
                AND s.location IS NOT NULL
                AND s.last_file_published_at IS NOT NULL
                AND ST_DWithin(
                      s.location,
                      ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography,
                      :radius_m
                    )
              ORDER BY distance_km ASC, s.id ASC
              LIMIT 60;
             """
         ),
         {"lat": eff_lat, "lng": eff_lng, "radius_m": radius_km * 1000.0},
     ).mappings()

    result: list[NearbyStoreOut] = []
    for r in rows:
        synced = r["last_synced_at"]
        pub_at = r["last_file_published_at"]
        result.append(
            NearbyStoreOut(
                store_id=r["store_id"],
                chain_id=r["chain_id"],
                chain_name_he=r["chain_name_he"],
                sub_chain_id=r["sub_chain_id"],
                sub_chain_name=r["sub_chain_name"],
                store_code=r["store_code"],
                name=r["name"],
                address_raw=r["address_raw"],
                city=r["city"],
                match_quality=r["match_quality"],
                distance_km=float(r["distance_km"]) if r["distance_km"] is not None else None,
                last_synced_at=synced,
                last_file_published_at=pub_at,
                stale=_is_chain_stale(pub_at, now_utc),
            )
        )
    return result


@router.get("/categories", response_model=list[CategoryOut])
def list_categories(db: Session = Depends(get_db)) -> list[CategoryOut]:
    rows = db.execute(
        text("SELECT slug, parent_slug, name_he, default_unit FROM categories ORDER BY name_he ASC;")
    ).mappings()
    return [CategoryOut(**dict(r)) for r in rows]


def _fetch_prices_for_barcodes(
    db: Session,
    barcodes: list[str],
    lat: float | None,
    lng: float | None,
    radius_km: float | None,
) -> dict[str, list[StorePriceOfferOut]]:
    if not barcodes:
        return {}
    now_utc = dt.datetime.now(dt.timezone.utc)
    has_geo = lat is not None and lng is not None
    radius_m = (radius_km or 5.0) * 1000.0

    sql = """
        SELECT v.barcode,
               v.size_conflict,
               v.price_ratio_suspect,
               s.id AS store_id,
               s.chain_id,
               c.name_he AS chain_name_he,
               s.sub_chain_id,
               s.sub_chain_name,
               s.store_code,
               s.name AS store_name,
               s.address_raw,
               s.city,
               s.match_quality,
               s.last_file_published_at,
               CASE WHEN :has_geo AND s.location IS NOT NULL THEN
                 ROUND((ST_Distance(
                   s.location,
                   ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography
                 ) / 1000.0)::numeric, 2)
               ELSE NULL END AS distance_km,
               v.price,
               ROUND(v.price_per_100::numeric, 2) AS price_per_100,
               ROUND(v.price_per_unit::numeric, 2) AS price_per_unit,
               v.last_seen_at
          FROM v_current_prices v
          JOIN stores s ON s.id = v.store_id
          JOIN chains c ON c.chain_id = s.chain_id
         WHERE v.barcode = ANY(:barcodes)
           AND s.is_tracked = TRUE
           AND c.is_active = TRUE
           AND (
             NOT :has_geo
             OR (
               s.location IS NOT NULL
               AND ST_DWithin(
                     s.location,
                     ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography,
                     :radius_m
                   )
             )
           )
         ORDER BY v.price ASC, distance_km ASC NULLS LAST, s.id ASC;
    """
    rows = db.execute(
        text(sql),
        {
            "barcodes": barcodes,
            "has_geo": has_geo,
            "lat": lat if has_geo else 0.0,
            "lng": lng if has_geo else 0.0,
            "radius_m": radius_m,
        },
    ).mappings().all()

    store_ids = sorted({int(r["store_id"]) for r in rows})
    promos_by_pair: dict[tuple[int, str], list[StorePromoItemOut]] = {}
    if store_ids:
        promo_rows = db.execute(
            text(
                """
                SELECT pf.store_id,
                       pf.barcode,
                       pf.promo_id,
                       pf.club_id,
                       pf.description,
                       pf.ends_at
                  FROM store_promo_flags pf
                 WHERE pf.store_id = ANY(:store_ids)
                   AND pf.barcode = ANY(:barcodes)
                   AND (pf.ends_at IS NULL OR pf.ends_at > NOW())
                 ORDER BY CASE WHEN pf.club_id = '0' THEN 0 ELSE 1 END,
                          pf.last_seen_at DESC,
                          pf.promo_id ASC;
                """
            ),
            {"store_ids": store_ids, "barcodes": barcodes},
        ).mappings()
        seen_desc: set[tuple[int, str, bool, str]] = set()
        for pr in promo_rows:
            sid = int(pr["store_id"])
            bc = str(pr["barcode"])
            is_club = str(pr["club_id"]) != "0"
            desc = (pr["description"] or ("מבצע מועדון" if is_club else "מבצע בסניף")).strip()
            dedup_key = (sid, bc, is_club, desc)
            if dedup_key in seen_desc:
                continue
            seen_desc.add(dedup_key)
            promos_by_pair.setdefault((sid, bc), []).append(
                StorePromoItemOut(
                    promo_id=str(pr["promo_id"]),
                    description=desc,
                    is_club_only=is_club,
                    ends_at=pr["ends_at"],
                )
            )

    suspect_bcs = sorted({str(r["barcode"]) for r in rows if r["price_ratio_suspect"]})
    mismatch_bcs = _find_mismatch_suspect_barcodes(db, suspect_bcs)

    by_bc: dict[str, list[StorePriceOfferOut]] = {}
    for r in rows:
        seen = r["last_seen_at"]
        pub_at = r["last_file_published_at"]
        bc_str = str(r["barcode"])
        hide_unit_price = bool(r["size_conflict"]) or (bc_str in mismatch_bcs)
        promos = promos_by_pair.get((int(r["store_id"]), bc_str), [])
        general_promos = [p for p in promos if not p.is_club_only]
        club_promos = [p for p in promos if p.is_club_only]
        offer = StorePriceOfferOut(
            store_id=r["store_id"],
            chain_id=r["chain_id"],
            chain_name_he=r["chain_name_he"],
            sub_chain_id=r["sub_chain_id"],
            sub_chain_name=r["sub_chain_name"],
            store_code=r["store_code"],
            store_name=r["store_name"],
            address_raw=r["address_raw"],
            city=r["city"],
            match_quality=r["match_quality"],
            distance_km=float(r["distance_km"]) if r["distance_km"] is not None else None,
            price=Decimal(str(r["price"])),
            # Suppress misleading unit price on size_conflict or suspect barcode/name mismatch
            price_per_100=(
                Decimal(str(r["price_per_100"]))
                if (r["price_per_100"] is not None and not hide_unit_price)
                else None
            ),
            price_per_unit=(
                Decimal(str(r["price_per_unit"]))
                if (r["price_per_unit"] is not None and not hide_unit_price)
                else None
            ),
            last_seen_at=seen,
            has_promo=bool(general_promos),
            has_club_promo=bool(club_promos),
            promo_description=general_promos[0].description if general_promos else (club_promos[0].description if club_promos else None),
            promotions=promos,
            stale=_is_chain_stale(pub_at or seen, now_utc),
        )
        by_bc.setdefault(r["barcode"], []).append(offer)
    return by_bc


def select_category_candidates(
    db: Session,
    category_slug: str,
    target_unit: str,
    store_ids: list[int] | None = None,
) -> list[dict[str, object]]:
    """Select eligible CATEGORY ranking candidates per SPEC Section 7 & M2.2.

    Excludes `classification_status = 'NEEDS_REVIEW'`, `size_conflict = TRUE`,
    and `price_ratio_suspect = TRUE` items that also fail the barcode/Jaccard mismatch check
    (matching-name high-ratio items such as Listerine remain eligible).
    """
    if target_unit not in ("g", "ml", "unit"):
        raise ValueError(f"Unsupported target_unit: {target_unit}")

    unit_filter = (
        "v.normalized_unit = :target_unit AND v.normalized_amount IS NOT NULL AND v.normalized_amount > 0"
        if target_unit in ("g", "ml")
        else "v.pack_count >= 1"
    )
    sort_col = "v.price_per_100" if target_unit in ("g", "ml") else "v.price_per_unit"
    store_filter = "AND v.store_id = ANY(:store_ids)" if store_ids is not None else ""
    params: dict[str, object] = {"category_slug": category_slug, "target_unit": target_unit}
    if store_ids is not None:
        params["store_ids"] = store_ids

    rows = db.execute(
        text(
            f"""
            SELECT v.store_id,
                   v.barcode,
                   v.price,
                   v.normalized_amount,
                   v.normalized_unit,
                   v.pack_count,
                   v.price_ratio_suspect,
                   ROUND(v.price_per_100::numeric, 4) AS price_per_100,
                   ROUND(v.price_per_unit::numeric, 4) AS price_per_unit
              FROM v_current_prices v
              JOIN stores s ON s.id = v.store_id
              JOIN chains c ON c.chain_id = s.chain_id
             WHERE v.category_slug = :category_slug
               AND v.classification_status <> 'NEEDS_REVIEW'
               AND v.size_conflict = FALSE
               AND s.is_tracked = TRUE
               AND c.is_active = TRUE
               AND ({unit_filter})
               {store_filter}
             ORDER BY {sort_col} ASC, v.price ASC, v.barcode ASC;
            """
        ),
        params,
    ).mappings().all()

    suspect_bcs = sorted({str(r["barcode"]) for r in rows if r["price_ratio_suspect"]})
    mismatch_bcs = _find_mismatch_suspect_barcodes(db, suspect_bcs)

    out: list[dict[str, object]] = []
    for r in rows:
        if str(r["barcode"]) in mismatch_bcs:
            continue
        d = dict(r)
        d.pop("price_ratio_suspect", None)
        out.append(d)
    return out


@router.get("/products/search", response_model=ProductSearchResponse)
def search_products(
    q: str = Query(..., min_length=1, max_length=120),
    limit: int = Query(30, ge=1, le=100),
    lat: float | None = Query(None, ge=-90.0, le=90.0),
    lng: float | None = Query(None, ge=-180.0, le=180.0),
    radius_km: float = Query(5.0, ge=0.5, le=50.0),
    x_user_lat: float | None = Header(None, alias="X-User-Lat"),
    x_user_lng: float | None = Header(None, alias="X-User-Lng"),
    db: Session = Depends(get_db),
) -> ProductSearchResponse:
    eff_lat, eff_lng = _resolve_geo_params(lat, lng, x_user_lat, x_user_lng, require_coords=False)
    has_geo = eff_lat is not None and eff_lng is not None
    radius_m = radius_km * 1000.0

    norm_q = normalize_search_text(q)
    if not norm_q:
        return ProductSearchResponse(query=q, normalized_query="", matching_categories=[], products=[])

    escaped_q = _escape_sql_like(norm_q)

    cat_rows = db.execute(
        text(
            r"""
            WITH norm_cats AS (
              SELECT slug,
                     parent_slug,
                     name_he,
                     default_unit,
                     TRIM(REGEXP_REPLACE(
                       REGEXP_REPLACE(LOWER(name_he), '["''׳״`’“”]', '', 'g'),
                       '[\-–—_,./\\()*+\[\]{}:;!?]+',
                       ' ',
                       'g'
                     )) AS norm_name
                FROM categories
               WHERE slug <> 'other'
            )
            SELECT slug, parent_slug, name_he, default_unit
              FROM norm_cats
             WHERE norm_name ILIKE :like_q ESCAPE '\'
                OR similarity(norm_name, :norm_q) >= 0.3
             ORDER BY CASE
                        WHEN norm_name = :norm_q THEN 0
                        WHEN norm_name LIKE :prefix_q ESCAPE '\' THEN 1
                        WHEN norm_name LIKE :word_q ESCAPE '\' THEN 2
                        ELSE 3
                      END ASC,
                      similarity(norm_name, :norm_q) DESC,
                      slug ASC
             LIMIT 5;
            """
        ),
        {
            "norm_q": norm_q,
            "like_q": f"%{escaped_q}%",
            "prefix_q": f"{escaped_q}%",
            "word_q": f"% {escaped_q}%",
        },
    ).mappings()
    matching_cats = [CategoryOut(**dict(r)) for r in cat_rows]

    prod_rows = db.execute(
        text(
            r"""
            SELECT p.barcode,
                   p.display_name,
                   p.manufacturer,
                   p.brand,
                   p.image_url,
                   (p.image_checked_at IS NOT NULL) AS image_checked,
                   p.category_slug,
                   p.normalized_amount,
                   p.normalized_unit,
                   p.pack_count,
                   p.size_conflict,
                   p.price_ratio_suspect,
                   similarity(p.search_text, :norm_q) AS sim_score,
                   (
                     CASE
                       WHEN p.barcode = :raw_q THEN 3.0
                       WHEN p.search_text = :norm_q THEN 2.0
                       WHEN p.search_text LIKE :prefix_q ESCAPE '\' THEN 0.75
                       WHEN p.search_text LIKE :word_q ESCAPE '\' THEN 0.55
                       WHEN p.search_text LIKE :like_q ESCAPE '\' THEN 0.35
                       ELSE 0.0
                     END
                     + similarity(p.search_text, :norm_q)
                   ) AS rank_score
              FROM products p
             WHERE (
               p.search_text LIKE :like_q ESCAPE '\'
               OR p.search_text % :norm_q
               OR p.barcode = :raw_q
             )
               AND EXISTS (
                 SELECT 1 FROM v_current_prices v
                 JOIN stores s ON s.id = v.store_id
                 JOIN chains c ON c.chain_id = s.chain_id
                 WHERE v.barcode = p.barcode
                   AND s.is_tracked = TRUE
                   AND c.is_active = TRUE
                   AND (
                     NOT :has_geo
                     OR (
                       s.location IS NOT NULL
                       AND ST_DWithin(
                             s.location,
                             ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography,
                             :radius_m
                           )
                     )
                   )
               )
             ORDER BY rank_score DESC, p.barcode ASC
             LIMIT :limit;
            """
        ),
        {
            "norm_q": norm_q,
            "raw_q": q.strip(),
            "like_q": f"%{escaped_q}%",
            "prefix_q": f"{escaped_q}%",
            "word_q": f"% {escaped_q}%",
            "has_geo": has_geo,
            "lat": eff_lat if has_geo else 0.0,
            "lng": eff_lng if has_geo else 0.0,
            "radius_m": radius_m,
            "limit": limit,
        },
    ).mappings().all()

    barcodes = [r["barcode"] for r in prod_rows]
    prices_map = _fetch_prices_for_barcodes(db, barcodes, lat=eff_lat, lng=eff_lng, radius_km=radius_km)
    raw_dir = get_settings().raw_dir

    items_out: list[ProductSearchItemOut] = []
    for r in prod_rows:
        bc = str(r["barcode"])
        has_local = has_local_image_file(raw_dir, bc)
        offers = prices_map.get(bc, [])
        prices_vals = [o.price for o in offers]
        items_out.append(
            ProductSearchItemOut(
                barcode=bc,
                display_name=r["display_name"],
                manufacturer=r["manufacturer"],
                brand=r["brand"],
                image_url=local_image_rel_url(bc) if has_local else None,
                has_local_image=has_local,
                image_checked=bool(r["image_checked"]),
                category_slug=r["category_slug"],
                normalized_amount=r["normalized_amount"],
                normalized_unit=r["normalized_unit"],
                pack_count=r["pack_count"],
                size_conflict=bool(r["size_conflict"]),
                price_ratio_suspect=bool(r["price_ratio_suspect"]),
                similarity_score=round(float(r["sim_score"] or 0.0), 4),
                min_price=min(prices_vals) if prices_vals else None,
                max_price=max(prices_vals) if prices_vals else None,
                store_prices=offers,
            )
        )

    return ProductSearchResponse(
        query=q,
        normalized_query=norm_q,
        matching_categories=matching_cats,
        products=items_out,
    )


@router.post("/products/images/resolve", response_model=ResolveImagesResponse)
def resolve_product_images_endpoint(
    body: ResolveImagesRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
) -> ResolveImagesResponse:
    settings = get_settings()
    fetch_enabled = settings.image_fetch_enabled
    clean_bcs = [
        b
        for b in dict.fromkeys(b.strip() for b in body.barcodes if b and b.strip())
        if is_valid_barcode_key(b)
    ][:40]
    if not clean_bcs:
        return ResolveImagesResponse(fetch_enabled=fetch_enabled, images={})

    rows = db.execute(
        text(
            """
            SELECT barcode, image_checked_at
              FROM products
             WHERE barcode = ANY(:bcs);
            """
        ),
        {"bcs": clean_bcs},
    ).mappings().all()

    raw_dir = settings.raw_dir
    images_out: dict[str, str | None] = {}
    unchecked: list[str] = []
    for r in rows:
        bc = str(r["barcode"])
        if has_local_image_file(raw_dir, bc):
            images_out[bc] = local_image_rel_url(bc)
        else:
            images_out[bc] = None
            if fetch_enabled and r["image_checked_at"] is None:
                unchecked.append(bc)

    if fetch_enabled and unchecked:
        with _INFLIGHT_RESOLVE_LOCK:
            to_schedule = [bc for bc in unchecked if bc not in _INFLIGHT_RESOLVE_BARCODES]
            _INFLIGHT_RESOLVE_BARCODES.update(to_schedule)
        if to_schedule:
            background_tasks.add_task(_warm_unchecked_images_bg, raw_dir, to_schedule)

    return ResolveImagesResponse(fetch_enabled=fetch_enabled, images=images_out)


@router.get("/products/{barcode}/image")
def get_product_image(barcode: str, db: Session = Depends(get_db)) -> FileResponse:
    """Serve cached product packshot from local disk; never makes outbound requests when IMAGE_FETCH_ENABLED is false."""
    bc = barcode.strip()
    if not is_valid_barcode_key(bc):
        raise HTTPException(status_code=404, detail="תמונה לא נמצאה")

    row = db.execute(
        text("SELECT image_url, image_checked_at FROM products WHERE barcode = :bc;"),
        {"bc": bc},
    ).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail="המוצר לא נמצא")

    settings = get_settings()
    raw_dir = settings.raw_dir
    disk_path = local_image_disk_path(raw_dir, bc)

    if has_local_image_file(raw_dir, bc):
        with disk_path.open("rb") as fh:
            head = fh.read(12)
        return FileResponse(
            disk_path,
            media_type=detect_image_media_type(head),
            headers={"Cache-Control": "public, max-age=604800, immutable"},
        )

    # When IMAGE_FETCH_ENABLED is false, never make outbound requests and never write image_checked_at / image_url
    if not settings.image_fetch_enabled:
        raise HTTPException(status_code=404, detail="אין תמונה שמורה למוצר")

    if row["image_checked_at"] is not None and not row["image_url"]:
        raise HTTPException(status_code=404, detail="אין תמונה למוצר")

    with get_barcode_fetch_lock(bc):
        if has_local_image_file(raw_dir, bc):
            with disk_path.open("rb") as fh:
                head = fh.read(12)
            return FileResponse(
                disk_path,
                media_type=detect_image_media_type(head),
                headers={"Cache-Control": "public, max-age=604800, immutable"},
            )
        saved_path, mark_checked = ensure_local_image_file(raw_dir, bc)

    now_utc = dt.datetime.now(dt.timezone.utc)
    if saved_path is not None:
        db.execute(
            text("UPDATE products SET image_url = :u, image_checked_at = :ts WHERE barcode = :bc;"),
            {"u": local_image_rel_url(bc), "ts": now_utc, "bc": bc},
        )
        db.commit()
        with saved_path.open("rb") as fh:
            head = fh.read(12)
        return FileResponse(
            saved_path,
            media_type=detect_image_media_type(head),
            headers={"Cache-Control": "public, max-age=604800, immutable"},
        )

    if mark_checked:
        db.execute(
            text("UPDATE products SET image_url = NULL, image_checked_at = :ts WHERE barcode = :bc;"),
            {"ts": now_utc, "bc": bc},
        )
        db.commit()

    raise HTTPException(status_code=404, detail="אין תמונה למוצר")


@router.get("/products/{barcode}/prices", response_model=ProductPricesResponse)
def get_product_prices(
    barcode: str,
    lat: float | None = Query(None, ge=-90.0, le=90.0),
    lng: float | None = Query(None, ge=-180.0, le=180.0),
    radius_km: float = Query(5.0, ge=0.5, le=50.0),
    x_user_lat: float | None = Header(None, alias="X-User-Lat"),
    x_user_lng: float | None = Header(None, alias="X-User-Lng"),
    db: Session = Depends(get_db),
) -> ProductPricesResponse:
    eff_lat, eff_lng = _resolve_geo_params(lat, lng, x_user_lat, x_user_lng, require_coords=False)
    prod = db.execute(
        text(
            """
            SELECT barcode, display_name, manufacturer, category_slug,
                   normalized_amount, normalized_unit, pack_count,
                   size_conflict, price_ratio_suspect
              FROM products
             WHERE barcode = :bc;
            """
        ),
        {"bc": barcode.strip()},
    ).mappings().first()
    if prod is None:
        raise HTTPException(status_code=404, detail="המוצר לא נמצא")

    bc = str(prod["barcode"])
    raw_dir = get_settings().raw_dir
    has_local = has_local_image_file(raw_dir, bc)
    offers = _fetch_prices_for_barcodes(
        db, [bc], lat=eff_lat, lng=eff_lng, radius_km=radius_km
    ).get(bc, [])
    return ProductPricesResponse(
        barcode=bc,
        display_name=prod["display_name"],
        manufacturer=prod["manufacturer"],
        image_url=local_image_rel_url(bc) if has_local else None,
        has_local_image=has_local,
        category_slug=prod["category_slug"],
        normalized_amount=prod["normalized_amount"],
        normalized_unit=prod["normalized_unit"],
        pack_count=prod["pack_count"],
        size_conflict=bool(prod["size_conflict"]),
        price_ratio_suspect=bool(prod["price_ratio_suspect"]),
        prices=offers,
    )


def compute_system_freshness(
    db: Session,
    now_utc: dt.datetime | None = None,
) -> SystemFreshnessResponse:
    check_ts = now_utc or dt.datetime.now(dt.timezone.utc)
    threshold_h = _freshness_threshold_hours(check_ts)
    fresh_cutoff = check_ts - dt.timedelta(hours=threshold_h)

    rows = db.execute(
        text(
            """
            SELECT c.chain_id,
                   c.name_he,
                   c.scraper_key,
                   c.publish_cadence_hours,
                   (
                     SELECT MAX(f.processed_at)
                       FROM ingestion_files f
                      WHERE f.chain_id = c.chain_id
                        AND f.file_type = 'PriceFull'
                        AND f.status = 'SUCCESS'
                   ) AS last_price_run,
                   MAX(s.last_file_published_at) FILTER (WHERE s.is_tracked = TRUE) AS latest_store_file_at,
                   (
                     SELECT MAX(f.processed_at)
                       FROM ingestion_files f
                      WHERE f.chain_id = c.chain_id
                        AND f.file_type = 'PromoFull'
                        AND f.status = 'SUCCESS'
                   ) AS last_promo_run,
                   (
                     SELECT MAX(f.processed_at)
                       FROM ingestion_files f
                      WHERE f.chain_id = c.chain_id
                        AND f.file_type = 'Stores'
                        AND f.status = 'SUCCESS'
                   ) AS last_stores_run,
                   COUNT(s.id) FILTER (WHERE s.is_tracked = TRUE) AS tracked_stores_count,
                   COUNT(s.id) FILTER (
                     WHERE s.is_tracked = TRUE
                       AND s.last_file_published_at IS NULL
                   ) AS stores_without_data,
                   COUNT(s.id) FILTER (
                     WHERE s.is_tracked = TRUE
                       AND s.last_file_published_at > :fresh_cutoff
                   ) AS fresh_stores_count
              FROM chains c
              LEFT JOIN stores s ON s.chain_id = c.chain_id
             WHERE c.is_active = TRUE
             GROUP BY c.chain_id, c.name_he, c.scraper_key, c.publish_cadence_hours
             ORDER BY c.chain_id ASC;
            """
        ),
        {"fresh_cutoff": fresh_cutoff},
    ).mappings()

    chains_out: list[ChainFreshnessOut] = []
    total_tracked = 0
    total_without_data = 0
    for r in rows:
        tracked = int(r["tracked_stores_count"] or 0)
        without_data = int(r["stores_without_data"] or 0)
        fresh = int(r["fresh_stores_count"] or 0)
        stores_with_data = max(0, tracked - without_data)
        total_tracked += tracked
        total_without_data += without_data
        pct = round(100.0 * fresh / stores_with_data, 1) if stores_with_data > 0 else 0.0
        latest_file_at = r["latest_store_file_at"] or r["last_price_run"]
        last_promo = r["last_promo_run"]
        last_stores = r["last_stores_run"]

        price_stale = _is_chain_stale(latest_file_at, check_ts) or (stores_with_data > 0 and fresh == 0)
        promo_stale = _is_chain_stale(last_promo, check_ts)

        chains_out.append(
            ChainFreshnessOut(
                chain_id=r["chain_id"],
                name_he=r["name_he"],
                scraper_key=r["scraper_key"],
                publish_cadence_hours=r["publish_cadence_hours"],
                threshold_hours=int(threshold_h),
                last_successful_run=latest_file_at,
                last_promo_run=last_promo,
                last_stores_run=last_stores,
                tracked_stores_count=tracked,
                stores_without_data=without_data,
                fresh_stores_count=fresh,
                fresh_stores_pct=pct,
                is_stale=price_stale,
                is_promo_stale=promo_stale,
            )
        )

    store_rows = db.execute(
        text(
            """
            SELECT s.id AS store_id,
                   s.chain_id,
                   c.name_he AS chain_name_he,
                   s.sub_chain_id,
                   s.sub_chain_name,
                   s.store_code,
                   s.name,
                   s.city,
                   s.last_file_published_at
              FROM stores s
              JOIN chains c ON c.chain_id = s.chain_id
             WHERE c.is_active = TRUE
               AND s.is_tracked = TRUE
             ORDER BY s.chain_id ASC,
                      CASE WHEN s.sub_chain_id ~ '^\\d+$' THEN s.sub_chain_id::int ELSE 0 END ASC,
                      CASE WHEN s.store_code ~ '^\\d+$' THEN s.store_code::int ELSE 0 END ASC,
                      s.id ASC;
            """
        )
    ).mappings()

    stores_out = [
        StoreFreshnessOut(
            store_id=sr["store_id"],
            chain_id=sr["chain_id"],
            chain_name_he=sr["chain_name_he"],
            sub_chain_id=sr["sub_chain_id"],
            sub_chain_name=sr["sub_chain_name"],
            store_code=sr["store_code"],
            name=sr["name"],
            city=sr["city"],
            last_file_published_at=sr["last_file_published_at"],
            stale=(
                _is_chain_stale(sr["last_file_published_at"], check_ts)
                if sr["last_file_published_at"] is not None
                else False
            ),
        )
        for sr in store_rows
    ]

    return SystemFreshnessResponse(
        checked_at=check_ts,
        total_tracked_stores=total_tracked,
        stores_without_data=total_without_data,
        chains=chains_out,
        stores=stores_out,
    )


@router.get("/system/freshness", response_model=SystemFreshnessResponse)
def get_system_freshness(db: Session = Depends(get_db)) -> SystemFreshnessResponse:
    return compute_system_freshness(db)
