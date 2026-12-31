from __future__ import annotations

import datetime as dt
import json
from collections.abc import Iterable, Mapping, Sequence, Set as AbstractSet
from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal

import numpy as np
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.common import find_mismatch_suspect_barcodes, is_chain_stale
from app.etl.normalize import is_suspect_price_mismatch, normalize_search_text
from app.optimizer.engine import SingleStorePlan, TwoStorePlan, optimize_matrix
from app.optimizer.schemas import (
    AlternativeOptionOut,
    BasketMissingItemOut,
    BasketOptimizeRequest,
    BasketOptimizeResponse,
    BasketRequestItem,
    CategoryFiltersIn,
    CategoryItemIn,
    ExactBarcodeItemIn,
    ShoppingListLineOut,
    SingleStoreOptionOut,
    SplitStoreLegOut,
    TwoStoreSplitOptionOut,
)

BLOCKED_SUBSTITUTION_CATEGORIES: frozenset[str] = frozenset(
    {
        "baby_formula_food",
        "baby_diapers_wipes",
        "personal_care_hygiene",
        "cleaning_household",
        "paper_disposables",
        "sauces_condiments",
        "beverages_alcohol",
        "other",
    }
)

SUBSTITUTION_SIZE_MIN_FACTOR = Decimal("0.75")
SUBSTITUTION_SIZE_MAX_FACTOR = Decimal("1.25")
PRESERVED_TRUE_DIETARY_FLAGS: tuple[str, ...] = ("gluten_free", "lactose_free", "sugar_free")

CANDIDATE_STORES_SQL = """
SELECT s.id AS store_id,
       s.chain_id,
       c.name_he AS chain_name_he,
       s.sub_chain_id,
       s.sub_chain_name,
       s.store_code,
       s.name AS store_name,
       s.address_raw,
       s.city,
       ROUND((ST_Distance(
         s.location,
         ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography
       ) / 1000.0)::numeric, 2) AS distance_km,
       s.last_file_published_at
  FROM stores s
  JOIN chains c ON c.chain_id = s.chain_id
 WHERE s.is_tracked = TRUE
   AND c.is_active = TRUE
   AND s.location IS NOT NULL
   AND s.last_file_published_at IS NOT NULL
   AND NOT (s.chain_id = ANY(CAST(:excluded_chain_ids AS text[])))
   AND ST_DWithin(
         s.location,
         ST_SetSRID(ST_MakePoint(:lng, :lat), 4326)::geography,
         :radius_m
       )
 ORDER BY distance_km ASC, s.id ASC
 LIMIT 60;
"""

# Query A: Active exact-barcode prices via store_prices PK (exact v_current_prices 7-day window, zero products join)
EXACT_PRICES_SQL = """
SELECT sp.store_id,
       sp.barcode,
       sp.price
  FROM store_prices sp
 WHERE sp.store_id = ANY(CAST(:store_ids AS integer[]))
   AND sp.barcode = ANY(CAST(:exact_barcodes AS text[]))
   AND sp.last_seen_at > NOW() - INTERVAL '7 days';
"""

# Lightweight products-only precheck on idx_products_category:
# 1) Finds price_ratio_suspect=True barcodes in active categories so mismatch_barcodes is resolved BEFORE ROW_NUMBER()
# 2) Loads products for any category using normalized Hebrew text filters (brands, flavor, diet_type)
PRODUCTS_PRECHECK_SQL = """
SELECT p.barcode,
       p.display_name,
       p.brand,
       p.category_slug,
       p.normalized_amount,
       p.normalized_unit,
       p.pack_count,
       p.size_conflict,
       p.classification_status,
       p.price_ratio_suspect,
       p.attributes
  FROM products p
 WHERE p.category_slug = ANY(CAST(:active_categories AS text[]))
   AND p.classification_status <> 'NEEDS_REVIEW'
   AND p.size_conflict = FALSE
   AND (
     p.price_ratio_suspect = TRUE
     OR p.category_slug = ANY(CAST(:text_filter_categories AS text[]))
   );
"""

# Query B: Single-join (store_prices + products) per-(spec, store) top-1 candidate selection
# with exact v_current_prices unit metrics, suspect-mismatch exclusion, narrow scalar window sort,
# and post-rn=1 product hydration.
CANDIDATE_RANKING_SQL = """
WITH specs AS MATERIALIZED (
  SELECT x.spec_idx,
         x.is_substitute,
         x.category_slug,
         x.unit_mode,
         CAST(x.target_amount AS numeric) AS target_amount,
         CAST(x.min_size AS numeric) AS min_size,
         CAST(x.max_size AS numeric) AS max_size,
         x.exclude_barcode,
         CAST(x.req_fat_percent AS numeric) AS req_fat_percent,
         x.req_gluten_free,
         x.req_lactose_free,
         x.req_sugar_free,
         x.req_organic,
         x.req_whole_grain,
         x.use_whitelist,
         CASE
           WHEN x.whitelist_json IS NOT NULL
           THEN ARRAY(SELECT el FROM jsonb_array_elements_text(x.whitelist_json) AS el)
           ELSE NULL
         END AS whitelist_barcodes,
         x.restrict_stores,
         CASE
           WHEN x.restrict_stores AND x.store_ids_json IS NOT NULL
           THEN ARRAY(SELECT (el)::integer FROM jsonb_array_elements_text(x.store_ids_json) AS el)
           ELSE NULL
         END AS target_store_ids
    FROM jsonb_to_recordset(CAST(:specs_json AS jsonb)) AS x(
      spec_idx integer,
      is_substitute boolean,
      category_slug text,
      unit_mode text,
      target_amount text,
      min_size text,
      max_size text,
      exclude_barcode text,
      req_fat_percent text,
      req_gluten_free boolean,
      req_lactose_free boolean,
      req_sugar_free boolean,
      req_organic boolean,
      req_whole_grain boolean,
      use_whitelist boolean,
      whitelist_json jsonb,
      restrict_stores boolean,
      store_ids_json jsonb
    )
),
eligible_products AS MATERIALIZED (
  SELECT s.spec_idx,
         s.is_substitute,
         (s.unit_mode IN ('g', 'ml')) AS is_weight_vol,
         s.restrict_stores,
         s.target_store_ids,
         p.barcode,
         p.normalized_amount,
         p.pack_count,
         CASE
           WHEN s.is_substitute THEN 1::integer
           WHEN s.unit_mode IN ('g', 'ml') THEN CEIL(s.target_amount / NULLIF(p.normalized_amount, 0))::integer
           ELSE CEIL(s.target_amount / NULLIF(p.pack_count, 0)::numeric)::integer
         END AS eff_packs
    FROM specs s
    JOIN products p
      ON p.category_slug = s.category_slug
   WHERE p.classification_status <> 'NEEDS_REVIEW'
     AND p.size_conflict = FALSE
     AND NOT (p.barcode = ANY(CAST(:mismatch_barcodes AS text[])))
     AND (s.exclude_barcode IS NULL OR p.barcode <> s.exclude_barcode)
     AND (NOT s.use_whitelist OR p.barcode = ANY(s.whitelist_barcodes))
     AND (
       CASE
         WHEN s.unit_mode IN ('g', 'ml')
           THEN p.normalized_unit = s.unit_mode
                AND p.normalized_amount IS NOT NULL
                AND p.normalized_amount > 0
         ELSE p.pack_count IS NOT NULL
              AND p.pack_count >= 1
              AND (NOT s.is_substitute OR p.normalized_unit = 'unit')
       END
     )
     AND (
       s.min_size IS NULL
       OR (CASE WHEN s.unit_mode IN ('g', 'ml') THEN p.normalized_amount ELSE p.pack_count::numeric END) >= s.min_size
     )
     AND (
       s.max_size IS NULL
       OR (CASE WHEN s.unit_mode IN ('g', 'ml') THEN p.normalized_amount ELSE p.pack_count::numeric END) <= s.max_size
     )
     AND (
       s.req_fat_percent IS NULL
       OR (
         jsonb_typeof(p.attributes -> 'fat_percent') = 'number'
         AND (p.attributes ->> 'fat_percent')::numeric = s.req_fat_percent
       )
     )
     AND (
       s.req_gluten_free IS NULL
       OR (
         jsonb_typeof(p.attributes -> 'gluten_free') = 'boolean'
         AND (p.attributes ->> 'gluten_free')::boolean = s.req_gluten_free
       )
     )
     AND (
       s.req_lactose_free IS NULL
       OR (
         jsonb_typeof(p.attributes -> 'lactose_free') = 'boolean'
         AND (p.attributes ->> 'lactose_free')::boolean = s.req_lactose_free
       )
     )
     AND (
       s.req_sugar_free IS NULL
       OR (
         jsonb_typeof(p.attributes -> 'sugar_free') = 'boolean'
         AND (p.attributes ->> 'sugar_free')::boolean = s.req_sugar_free
       )
     )
     AND (
       s.req_organic IS NULL
       OR (
         jsonb_typeof(p.attributes -> 'organic') = 'boolean'
         AND (p.attributes ->> 'organic')::boolean = s.req_organic
       )
     )
     AND (
       s.req_whole_grain IS NULL
       OR (
         jsonb_typeof(p.attributes -> 'whole_grain') = 'boolean'
         AND (p.attributes ->> 'whole_grain')::boolean = s.req_whole_grain
       )
     )
),
active_prices AS MATERIALIZED (
  SELECT sp.store_id,
         sp.barcode,
         sp.price
    FROM store_prices sp
   WHERE sp.store_id = ANY(CAST(:store_ids AS integer[]))
     AND sp.last_seen_at > NOW() - INTERVAL '7 days'
),
ranked AS (
  SELECT c.spec_idx,
         c.store_id,
         c.barcode,
         c.price,
         c.packs_to_buy,
         ROW_NUMBER() OVER (
           PARTITION BY c.spec_idx, c.store_id
           ORDER BY c.selection_key ASC,
                    c.tie_cost ASC,
                    c.barcode ASC
         ) AS rn
    FROM (
      SELECT ep.spec_idx,
             ap.store_id,
             ep.barcode,
             ap.price,
             ep.eff_packs AS packs_to_buy,
             CASE
               WHEN ep.is_weight_vol
                 THEN (ap.price / NULLIF(ep.normalized_amount, 0)) * 100
               ELSE ap.price / NULLIF(ep.pack_count, 0)
             END AS selection_key,
             CASE
               WHEN ep.is_substitute THEN ap.price
               ELSE ep.eff_packs * ap.price
             END AS tie_cost
        FROM eligible_products ep
        JOIN active_prices ap
          ON ap.barcode = ep.barcode
       WHERE NOT ep.restrict_stores
          OR ap.store_id = ANY(ep.target_store_ids)
    ) c
)
SELECT r.spec_idx,
       r.store_id,
       r.barcode,
       r.price,
       r.packs_to_buy,
       p.display_name,
       p.brand,
       p.category_slug,
       p.normalized_amount,
       p.normalized_unit,
       p.pack_count,
       p.size_conflict,
       p.classification_status,
       p.price_ratio_suspect,
       p.attributes
  FROM ranked r
  JOIN products p
    ON p.barcode = r.barcode
 WHERE r.rn = 1;
"""

# Backwards-compatible alias
PRICE_LOOKUP_SQL = CANDIDATE_RANKING_SQL

PROMO_FLAGS_SQL = """
SELECT pf.store_id,
       pf.barcode,
       BOOL_OR(pf.club_id = '0') AS has_promo,
       BOOL_OR(pf.club_id <> '0') AS has_club_promo
  FROM store_promo_flags pf
 WHERE pf.store_id = ANY(CAST(:store_ids AS integer[]))
   AND pf.barcode = ANY(CAST(:barcodes AS text[]))
   AND (pf.ends_at IS NULL OR pf.ends_at > NOW())
 GROUP BY pf.store_id, pf.barcode;
"""


@dataclass(frozen=True, slots=True)
class CandidateStoreRow:
    store_id: int
    chain_id: str
    chain_name_he: str
    sub_chain_id: str
    sub_chain_name: str | None
    store_code: str
    store_name: str
    address_raw: str | None
    city: str | None
    distance_km: float
    stale: bool


@dataclass(frozen=True, slots=True)
class ProductMeta:
    barcode: str
    display_name: str
    brand: str | None = None
    category_slug: str | None = None
    normalized_amount: Decimal | None = None
    normalized_unit: str | None = None
    pack_count: int = 1
    size_conflict: bool = False
    classification_status: str = "DONE"
    price_ratio_suspect: bool = False
    attributes: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class StoreOffer:
    store_id: int
    barcode: str
    price_agorot: int
    product: ProductMeta
    price_per_100: Decimal | None = None
    price_per_unit: Decimal | None = None


@dataclass(frozen=True, slots=True)
class ResolvedStoreItem:
    cost_agorot: int
    unit_price_agorot: int
    chosen_product: ProductMeta
    quantity: int | None = None
    packs_to_buy: int | None = None
    substituted: bool = False
    original_product: ProductMeta | None = None
    price_warning: bool = False


# ---------------------------------------------------------------------------
# Pure deterministic helpers (unit-testable with zero DB access)
# ---------------------------------------------------------------------------


def nis_to_agorot(value: Decimal | int | float | str) -> int:
    dec = value if isinstance(value, Decimal) else Decimal(str(value))
    return int((dec * Decimal(100)).to_integral_value(rounding=ROUND_HALF_UP))


def agorot_to_nis(agorot: int) -> float:
    return float(Decimal(int(agorot)) / Decimal(100))


def _decimal_or_none(value: Decimal | int | float | str | None) -> Decimal | None:
    if value is None:
        return None
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _float_or_none(value: Decimal | int | float | None) -> float | None:
    return float(value) if value is not None else None


def compute_unit_selection_metric(offer: StoreOffer, unit_mode: Literal["g", "ml", "unit"]) -> Decimal:
    """Return exact Decimal selection metric (`price_per_100` for g/ml, `price_per_unit` for unit)."""
    if unit_mode in ("g", "ml"):
        if offer.price_per_100 is not None:
            return offer.price_per_100
        assert offer.product.normalized_amount is not None and offer.product.normalized_amount > 0
        # (price_agorot / 100 NIS) * 100 / normalized_amount == price_agorot / normalized_amount
        return Decimal(offer.price_agorot) / Decimal(str(offer.product.normalized_amount))
    if offer.price_per_unit is not None:
        return offer.price_per_unit
    assert offer.product.pack_count >= 1
    return (Decimal(offer.price_agorot) / Decimal(100)) / Decimal(offer.product.pack_count)


def filter_suspect_mismatch_barcodes(
    products: Iterable[ProductMeta],
    observations_by_barcode: Mapping[str, list[str]],
) -> set[str]:
    """Pure parity helper: among `price_ratio_suspect=True` products, return only those that also
    fail `is_suspect_price_mismatch` (internal/ISSN barcode or cross-chain token Jaccard < 0.35)."""
    out: set[str] = set()
    for prod in products:
        if prod.price_ratio_suspect and is_suspect_price_mismatch(
            prod.barcode, list(observations_by_barcode.get(prod.barcode, []))
        ):
            out.add(prod.barcode)
    return out


def can_auto_substitute_original(original: ProductMeta | None) -> bool:
    """Check whether an unstocked EXACT_BARCODE product is safe to auto-substitute."""
    if original is None:
        return False
    if not original.category_slug or original.category_slug in BLOCKED_SUBSTITUTION_CATEGORIES:
        return False
    if original.size_conflict or original.classification_status == "NEEDS_REVIEW":
        return False
    if original.normalized_unit not in ("g", "ml", "unit"):
        return False
    if original.normalized_unit in ("g", "ml"):
        if original.normalized_amount is None or Decimal(str(original.normalized_amount)) <= 0:
            return False
    else:
        if original.pack_count is None or int(original.pack_count) < 1:
            return False
    return True


def preserves_dietary_and_key_attributes(
    original_attrs: Mapping[str, Any] | None,
    candidate_attrs: Mapping[str, Any] | None,
) -> bool:
    """Verify candidate preserves `gluten_free`/`lactose_free`/`sugar_free` (`true`), `fat_percent`, and `diet_type`."""
    orig = original_attrs or {}
    cand = candidate_attrs or {}

    for flag_key in PRESERVED_TRUE_DIETARY_FLAGS:
        if orig.get(flag_key) is True and cand.get(flag_key) is not True:
            return False

    orig_fat = orig.get("fat_percent")
    if orig_fat is not None and not isinstance(orig_fat, bool):
        cand_fat = cand.get("fat_percent")
        if cand_fat is None or isinstance(cand_fat, bool):
            return False
        try:
            if Decimal(str(cand_fat)) != Decimal(str(orig_fat)):
                return False
        except Exception:  # noqa: BLE001
            return False

    orig_diet = orig.get("diet_type")
    if isinstance(orig_diet, str):
        norm_orig_diet = normalize_search_text(orig_diet)
        if norm_orig_diet:
            cand_diet = cand.get("diet_type")
            if not isinstance(cand_diet, str) or normalize_search_text(cand_diet) != norm_orig_diet:
                return False

    return True


def select_substitute_for_exact_item(
    item: ExactBarcodeItemIn,
    original: ProductMeta | None,
    store_category_offers: Sequence[StoreOffer],
    mismatch_barcodes: AbstractSet[str] = frozenset(),
) -> ResolvedStoreItem | None:
    """Select deterministic substitute within inclusive 0.75x..1.25x size window and preserved dietary attributes."""
    if not item.allow_substitute or not can_auto_substitute_original(original):
        return None
    assert original is not None
    unit = original.normalized_unit
    assert unit in ("g", "ml", "unit")

    if unit in ("g", "ml"):
        assert original.normalized_amount is not None
        orig_size = Decimal(str(original.normalized_amount))
    else:
        orig_size = Decimal(int(original.pack_count))

    min_allowed = orig_size * SUBSTITUTION_SIZE_MIN_FACTOR
    max_allowed = orig_size * SUBSTITUTION_SIZE_MAX_FACTOR

    best_key: tuple[Decimal, int, str] | None = None
    best_offer: StoreOffer | None = None

    for offer in store_category_offers:
        cand = offer.product
        if cand.barcode == original.barcode:
            continue
        if cand.category_slug != original.category_slug:
            continue
        if cand.normalized_unit != unit:
            continue
        if cand.size_conflict or cand.classification_status == "NEEDS_REVIEW":
            continue
        if cand.barcode in mismatch_barcodes:
            continue
        if unit in ("g", "ml"):
            if cand.normalized_amount is None:
                continue
            cand_size = Decimal(str(cand.normalized_amount))
            if cand_size <= 0:
                continue
        else:
            if cand.pack_count is None or int(cand.pack_count) < 1:
                continue
            cand_size = Decimal(int(cand.pack_count))

        if not (min_allowed <= cand_size <= max_allowed):
            continue
        if not preserves_dietary_and_key_attributes(original.attributes, cand.attributes):
            continue

        metric = compute_unit_selection_metric(offer, unit)  # type: ignore[arg-type]
        cand_key = (metric, offer.price_agorot, cand.barcode)
        if best_key is None or cand_key < best_key:
            best_key = cand_key
            best_offer = offer

    if best_offer is None:
        return None

    return ResolvedStoreItem(
        cost_agorot=best_offer.price_agorot * item.quantity,
        unit_price_agorot=best_offer.price_agorot,
        chosen_product=best_offer.product,
        quantity=item.quantity,
        packs_to_buy=None,
        substituted=True,
        original_product=original,
        price_warning=False,
    )


def resolve_exact_barcode_item(
    *,
    item: ExactBarcodeItemIn,
    missing_policy: Literal["SUBSTITUTE", "STRICT"],
    direct_offer: StoreOffer | None,
    original_product: ProductMeta | None,
    store_category_offers: Sequence[StoreOffer],
    mismatch_barcodes: AbstractSet[str] = frozenset(),
) -> ResolvedStoreItem | None:
    """Resolve an EXACT_BARCODE item in a single store (direct price or safe substitute)."""
    if direct_offer is not None:
        return ResolvedStoreItem(
            cost_agorot=direct_offer.price_agorot * item.quantity,
            unit_price_agorot=direct_offer.price_agorot,
            chosen_product=direct_offer.product,
            quantity=item.quantity,
            packs_to_buy=None,
            substituted=False,
            original_product=None,
            price_warning=direct_offer.barcode in mismatch_barcodes,
        )

    if missing_policy != "SUBSTITUTE" or not item.allow_substitute:
        return None

    return select_substitute_for_exact_item(
        item=item,
        original=original_product,
        store_category_offers=store_category_offers,
        mismatch_barcodes=mismatch_barcodes,
    )


def matches_category_filters(
    product: ProductMeta,
    target_unit: Literal["g", "ml", "unit"],
    filters: CategoryFiltersIn,
) -> bool:
    """Evaluate unit compatibility, inclusive min/max size bounds, normalized brands OR-filter, and attributes AND-filter."""
    if target_unit in ("g", "ml"):
        if product.normalized_unit != target_unit or product.normalized_amount is None:
            return False
        size_val = Decimal(str(product.normalized_amount))
        if size_val <= 0:
            return False
    else:
        if product.pack_count is None or int(product.pack_count) < 1:
            return False
        size_val = Decimal(int(product.pack_count))

    if filters.min_size is not None and size_val < Decimal(str(filters.min_size)):
        return False
    if filters.max_size is not None and size_val > Decimal(str(filters.max_size)):
        return False

    if filters.brands:
        allowed_brands = {normalize_search_text(b) for b in filters.brands if normalize_search_text(b)}
        if allowed_brands:
            if not product.brand or normalize_search_text(product.brand) not in allowed_brands:
                return False

    if filters.attributes:
        prod_attrs = product.attributes or {}
        for key, expected in filters.attributes.items():
            if key not in prod_attrs or prod_attrs[key] is None:
                return False
            actual = prod_attrs[key]
            if key == "fat_percent":
                if isinstance(actual, bool):
                    return False
                try:
                    if Decimal(str(actual)) != Decimal(str(expected)):
                        return False
                except Exception:  # noqa: BLE001
                    return False
            elif isinstance(expected, bool):
                if not isinstance(actual, bool) or actual is not expected:
                    return False
            elif isinstance(expected, str):
                if not isinstance(actual, str) or normalize_search_text(actual) != normalize_search_text(expected):
                    return False

    return True


def compute_packs_to_buy(
    target_amount: float | Decimal,
    product: ProductMeta,
    target_unit: Literal["g", "ml", "unit"],
) -> int:
    target_dec = target_amount if isinstance(target_amount, Decimal) else Decimal(str(target_amount))
    if target_unit in ("g", "ml"):
        assert product.normalized_amount is not None
        pkg_size = Decimal(str(product.normalized_amount))
    else:
        pkg_size = Decimal(int(product.pack_count))
    packs = int((target_dec / pkg_size).to_integral_value(rounding=ROUND_CEILING))
    return max(1, packs)


def select_category_item_offer(
    item: CategoryItemIn,
    store_category_offers: Sequence[StoreOffer],
    mismatch_barcodes: AbstractSet[str] = frozenset(),
) -> ResolvedStoreItem | None:
    """Select optimal in-store CATEGORY product using unit-aware metric and whole-package ceil."""
    best_key: tuple[Decimal, int, str] | None = None
    best_resolved: ResolvedStoreItem | None = None

    for offer in store_category_offers:
        cand = offer.product
        if cand.category_slug != item.category_slug:
            continue
        if cand.classification_status == "NEEDS_REVIEW" or cand.size_conflict:
            continue
        if cand.barcode in mismatch_barcodes:
            continue
        if not matches_category_filters(cand, item.target_unit, item.filters):
            continue

        packs = compute_packs_to_buy(item.target_amount, cand, item.target_unit)
        total_cost_agorot = packs * offer.price_agorot
        metric = compute_unit_selection_metric(offer, item.target_unit)
        cand_key = (metric, total_cost_agorot, cand.barcode)

        if best_key is None or cand_key < best_key:
            best_key = cand_key
            best_resolved = ResolvedStoreItem(
                cost_agorot=total_cost_agorot,
                unit_price_agorot=offer.price_agorot,
                chosen_product=cand,
                quantity=None,
                packs_to_buy=packs,
                substituted=False,
                original_product=None,
                price_warning=False,
            )

    return best_resolved


def build_cost_matrix(
    *,
    stores: Sequence[CandidateStoreRow],
    items: Sequence[BasketRequestItem],
    missing_policy: Literal["SUBSTITUTE", "STRICT"],
    products_by_barcode: Mapping[str, ProductMeta],
    offers_by_store_barcode: Mapping[tuple[int, str], StoreOffer],
    offers_by_store_category: Mapping[tuple[int, str], Sequence[StoreOffer]],
    mismatch_barcodes: AbstractSet[str] = frozenset(),
) -> tuple[np.ndarray, np.ndarray, list[list[ResolvedStoreItem | None]]]:
    """Build (S, I) int64 agorot matrix, (S, I) boolean validity mask, and per-cell resolved details."""
    num_stores = len(stores)
    num_items = len(items)
    cost_agorot = np.zeros((num_stores, num_items), dtype=np.int64)
    valid_mask = np.zeros((num_stores, num_items), dtype=np.bool_)
    resolved_grid: list[list[ResolvedStoreItem | None]] = [
        [None] * num_items for _ in range(num_stores)
    ]

    for s_idx, store in enumerate(stores):
        sid = store.store_id
        for i_idx, req_item in enumerate(items):
            if isinstance(req_item, ExactBarcodeItemIn):
                direct_offer = offers_by_store_barcode.get((sid, req_item.barcode))
                orig_prod = (
                    direct_offer.product
                    if direct_offer is not None
                    else products_by_barcode.get(req_item.barcode)
                )
                cat_offers: Sequence[StoreOffer] = (
                    offers_by_store_category.get((sid, orig_prod.category_slug), ())
                    if (orig_prod is not None and orig_prod.category_slug)
                    else ()
                )
                resolved = resolve_exact_barcode_item(
                    item=req_item,
                    missing_policy=missing_policy,
                    direct_offer=direct_offer,
                    original_product=orig_prod,
                    store_category_offers=cat_offers,
                    mismatch_barcodes=mismatch_barcodes,
                )
            else:
                cat_offers = offers_by_store_category.get((sid, req_item.category_slug), ())
                resolved = select_category_item_offer(
                    item=req_item,
                    store_category_offers=cat_offers,
                    mismatch_barcodes=mismatch_barcodes,
                )

            if resolved is not None:
                cost_agorot[s_idx, i_idx] = np.int64(resolved.cost_agorot)
                valid_mask[s_idx, i_idx] = True
                resolved_grid[s_idx][i_idx] = resolved

    return cost_agorot, valid_mask, resolved_grid


# ---------------------------------------------------------------------------
# Focused SQL query preparation & response assembly
# ---------------------------------------------------------------------------


def _build_missing_item_out(
    item_index: int,
    req_item: BasketRequestItem,
    products_by_barcode: Mapping[str, ProductMeta],
    categories_he_by_slug: Mapping[str, str],
) -> BasketMissingItemOut:
    if isinstance(req_item, ExactBarcodeItemIn):
        prod = products_by_barcode.get(req_item.barcode)
        return BasketMissingItemOut(
            item_index=item_index,
            client_item_id=req_item.client_item_id,
            item_type="EXACT_BARCODE",
            barcode=req_item.barcode,
            name=prod.display_name if prod is not None else None,
            category_slug=prod.category_slug if prod is not None else None,
            quantity=req_item.quantity,
        )
    return BasketMissingItemOut(
        item_index=item_index,
        client_item_id=req_item.client_item_id,
        item_type="CATEGORY",
        name=categories_he_by_slug.get(req_item.category_slug),
        category_slug=req_item.category_slug,
        target_amount=req_item.target_amount,
        target_unit=req_item.target_unit,
    )


def _build_shopping_line_out(
    *,
    item_index: int,
    req_item: BasketRequestItem,
    resolved: ResolvedStoreItem,
    store_stale: bool,
    promo_flags: tuple[bool, bool],
) -> ShoppingListLineOut:
    chosen = resolved.chosen_product
    has_promo, has_club_promo = promo_flags

    orig_bc: str | None = None
    orig_name: str | None = None
    orig_amt: float | None = None
    orig_unit: str | None = None
    orig_pack: int | None = None
    sub_bc: str | None = None
    sub_name: str | None = None
    sub_amt: float | None = None
    sub_unit: str | None = None
    sub_pack: int | None = None

    if resolved.substituted and resolved.original_product is not None:
        orig = resolved.original_product
        orig_bc = orig.barcode
        orig_name = orig.display_name
        orig_amt = _float_or_none(orig.normalized_amount)
        orig_unit = orig.normalized_unit
        orig_pack = orig.pack_count

        sub_bc = chosen.barcode
        sub_name = chosen.display_name
        sub_amt = _float_or_none(chosen.normalized_amount)
        sub_unit = chosen.normalized_unit
        sub_pack = chosen.pack_count

    return ShoppingListLineOut(
        item_index=item_index,
        client_item_id=req_item.client_item_id,
        item_type=req_item.item_type,
        barcode=chosen.barcode,
        name=chosen.display_name,
        brand=chosen.brand,
        category_slug=chosen.category_slug,
        normalized_amount=_float_or_none(chosen.normalized_amount),
        normalized_unit=chosen.normalized_unit,
        pack_count=chosen.pack_count,
        unit_price=agorot_to_nis(resolved.unit_price_agorot),
        quantity=resolved.quantity,
        packs_to_buy=resolved.packs_to_buy,
        line_total=agorot_to_nis(resolved.cost_agorot),
        substituted=resolved.substituted,
        original_barcode=orig_bc,
        original_name=orig_name,
        original_normalized_amount=orig_amt,
        original_normalized_unit=orig_unit,
        original_pack_count=orig_pack,
        substitute_barcode=sub_bc,
        substitute_name=sub_name,
        substitute_normalized_amount=sub_amt,
        substitute_normalized_unit=sub_unit,
        substitute_pack_count=sub_pack,
        has_promo=has_promo,
        has_club_promo=has_club_promo,
        stale=store_stale,
        price_warning=resolved.price_warning,
    )


def _row_to_product_meta(row: Mapping[str, Any]) -> ProductMeta:
    raw_attrs = row.get("attributes")
    attrs_dict = dict(raw_attrs) if isinstance(raw_attrs, Mapping) else {}
    return ProductMeta(
        barcode=str(row["barcode"]),
        display_name=str(row["display_name"]),
        brand=str(row["brand"]) if row["brand"] is not None else None,
        category_slug=str(row["category_slug"]) if row["category_slug"] is not None else None,
        normalized_amount=_decimal_or_none(row["normalized_amount"]),
        normalized_unit=str(row["normalized_unit"]) if row["normalized_unit"] is not None else None,
        pack_count=int(row["pack_count"]) if row["pack_count"] is not None else 1,
        size_conflict=bool(row.get("size_conflict", False)),
        classification_status=str(row.get("classification_status", "DONE")),
        price_ratio_suspect=bool(row.get("price_ratio_suspect", False)),
        attributes=attrs_dict,
    )


@dataclass(slots=True)
class _PendingCandidateSpec:
    spec_idx: int
    is_substitute: bool
    category_slug: str
    unit_mode: Literal["g", "ml", "unit"]
    target_amount: Decimal
    min_size: Decimal | None
    max_size: Decimal | None
    exclude_barcode: str | None
    req_fat_percent: Decimal | None
    req_gluten_free: bool | None
    req_lactose_free: bool | None
    req_sugar_free: bool | None
    req_organic: bool | None
    req_whole_grain: bool | None
    needs_text_filter: bool
    target_store_ids: list[int]
    category_item: CategoryItemIn | None = None
    original_product: ProductMeta | None = None


def _build_pending_specs(
    *,
    payload: BasketOptimizeRequest,
    store_ids: list[int],
    products_by_barcode: Mapping[str, ProductMeta],
    direct_prices_by_store_bc: Mapping[tuple[int, str], int],
) -> list[_PendingCandidateSpec]:
    specs: list[_PendingCandidateSpec] = []

    for i_idx, req_item in enumerate(payload.items):
        if isinstance(req_item, CategoryItemIn):
            flt = req_item.filters
            attrs = flt.attributes or {}
            has_brands = bool(
                flt.brands and any(normalize_search_text(b) for b in flt.brands)
            )
            has_str_attr = ("flavor" in attrs) or ("diet_type" in attrs)
            req_fat = Decimal(str(attrs["fat_percent"])) if "fat_percent" in attrs else None

            specs.append(
                _PendingCandidateSpec(
                    spec_idx=i_idx,
                    is_substitute=False,
                    category_slug=req_item.category_slug,
                    unit_mode=req_item.target_unit,
                    target_amount=Decimal(str(req_item.target_amount)),
                    min_size=Decimal(str(flt.min_size)) if flt.min_size is not None else None,
                    max_size=Decimal(str(flt.max_size)) if flt.max_size is not None else None,
                    exclude_barcode=None,
                    req_fat_percent=req_fat,
                    req_gluten_free=attrs.get("gluten_free") if "gluten_free" in attrs else None,
                    req_lactose_free=attrs.get("lactose_free") if "lactose_free" in attrs else None,
                    req_sugar_free=attrs.get("sugar_free") if "sugar_free" in attrs else None,
                    req_organic=attrs.get("organic") if "organic" in attrs else None,
                    req_whole_grain=attrs.get("whole_grain") if "whole_grain" in attrs else None,
                    needs_text_filter=has_brands or has_str_attr,
                    target_store_ids=store_ids,
                    category_item=req_item,
                )
            )
        elif payload.constraints.missing_policy == "SUBSTITUTE" and req_item.allow_substitute:
            missing_sids = [
                sid for sid in store_ids if (sid, req_item.barcode) not in direct_prices_by_store_bc
            ]
            if not missing_sids:
                continue
            orig_meta = products_by_barcode.get(req_item.barcode)
            if not can_auto_substitute_original(orig_meta):
                continue
            assert orig_meta is not None and orig_meta.category_slug is not None
            unit = orig_meta.normalized_unit
            assert unit in ("g", "ml", "unit")

            orig_size = (
                Decimal(str(orig_meta.normalized_amount))
                if unit in ("g", "ml")
                else Decimal(int(orig_meta.pack_count))
            )
            orig_attrs = orig_meta.attributes or {}

            req_fat_sub: Decimal | None = None
            raw_orig_fat = orig_attrs.get("fat_percent")
            if raw_orig_fat is not None and not isinstance(raw_orig_fat, bool):
                try:
                    req_fat_sub = Decimal(str(raw_orig_fat))
                except InvalidOperation:
                    # Unparseable fat_percent on original fails preserves_dietary_and_key_attributes for all candidates
                    continue

            orig_diet = orig_attrs.get("diet_type")
            has_diet_text = bool(isinstance(orig_diet, str) and normalize_search_text(orig_diet))

            specs.append(
                _PendingCandidateSpec(
                    spec_idx=i_idx,
                    is_substitute=True,
                    category_slug=orig_meta.category_slug,
                    unit_mode=unit,  # type: ignore[arg-type]
                    target_amount=Decimal(1),
                    min_size=orig_size * SUBSTITUTION_SIZE_MIN_FACTOR,
                    max_size=orig_size * SUBSTITUTION_SIZE_MAX_FACTOR,
                    exclude_barcode=orig_meta.barcode,
                    req_fat_percent=req_fat_sub,
                    req_gluten_free=True if orig_attrs.get("gluten_free") is True else None,
                    req_lactose_free=True if orig_attrs.get("lactose_free") is True else None,
                    req_sugar_free=True if orig_attrs.get("sugar_free") is True else None,
                    req_organic=None,
                    req_whole_grain=None,
                    needs_text_filter=has_diet_text,
                    target_store_ids=missing_sids,
                    original_product=orig_meta,
                )
            )

    return specs


def prepare_queries_and_candidate_params(
    db: Session,
    payload: BasketOptimizeRequest,
    store_ids: list[int],
    products_by_barcode: dict[str, ProductMeta],
) -> tuple[dict[tuple[int, str], int], set[str], dict[str, Any] | None]:
    """Run Query A (exact barcode prices) + suspect/text precheck, returning:
    `(direct_prices_by_store_bc, mismatch_barcodes, candidate_ranking_sql_params_or_none)`."""
    requested_exact_barcodes = sorted(
        {it.barcode for it in payload.items if isinstance(it, ExactBarcodeItemIn)}
    )

    # Query A: Active exact-barcode prices via store_prices PK
    direct_prices_by_store_bc: dict[tuple[int, str], int] = {}
    if requested_exact_barcodes and store_ids:
        exact_rows = db.execute(
            text(EXACT_PRICES_SQL),
            {"store_ids": store_ids, "exact_barcodes": requested_exact_barcodes},
        ).mappings()
        for er in exact_rows:
            direct_prices_by_store_bc[(int(er["store_id"]), str(er["barcode"]))] = nis_to_agorot(
                er["price"]
            )

    pending_specs = _build_pending_specs(
        payload=payload,
        store_ids=store_ids,
        products_by_barcode=products_by_barcode,
        direct_prices_by_store_bc=direct_prices_by_store_bc,
    )

    active_categories = sorted({sp.category_slug for sp in pending_specs})
    text_filter_categories = sorted(
        {sp.category_slug for sp in pending_specs if sp.needs_text_filter}
    )

    suspect_bcs_set: set[str] = {
        bc for bc, meta in products_by_barcode.items() if meta.price_ratio_suspect
    }
    text_cat_products: dict[str, list[ProductMeta]] = {}

    if active_categories:
        pre_rows = db.execute(
            text(PRODUCTS_PRECHECK_SQL),
            {
                "active_categories": active_categories,
                "text_filter_categories": text_filter_categories,
            },
        ).mappings()
        text_cat_set = set(text_filter_categories)
        for pr in pre_rows:
            bc = str(pr["barcode"])
            if pr["price_ratio_suspect"]:
                suspect_bcs_set.add(bc)
            cslug = str(pr["category_slug"])
            if cslug in text_cat_set:
                meta = products_by_barcode.get(bc)
                if meta is None:
                    meta = _row_to_product_meta(pr)
                    products_by_barcode[bc] = meta
                text_cat_products.setdefault(cslug, []).append(meta)

    mismatch_barcodes = find_mismatch_suspect_barcodes(db, sorted(suspect_bcs_set))

    if not pending_specs or not store_ids:
        return direct_prices_by_store_bc, mismatch_barcodes, None

    total_store_count = len(store_ids)
    specs_payload: list[dict[str, Any]] = []
    for sp in pending_specs:
        whitelist_bcs: list[str] | None = None
        if sp.needs_text_filter:
            cat_prods = text_cat_products.get(sp.category_slug, ())
            if sp.is_substitute:
                assert sp.original_product is not None
                whitelist_bcs = [
                    p.barcode
                    for p in cat_prods
                    if p.barcode != sp.original_product.barcode
                    and p.barcode not in mismatch_barcodes
                    and preserves_dietary_and_key_attributes(sp.original_product.attributes, p.attributes)
                ]
            else:
                assert sp.category_item is not None
                whitelist_bcs = [
                    p.barcode
                    for p in cat_prods
                    if p.barcode not in mismatch_barcodes
                    and matches_category_filters(p, sp.category_item.target_unit, sp.category_item.filters)
                ]
            if not whitelist_bcs:
                # Zero catalog products pass normalized text filter => skip probing store_prices
                continue

        restrict_stores = sp.is_substitute and (len(sp.target_store_ids) < total_store_count)
        specs_payload.append(
            {
                "spec_idx": sp.spec_idx,
                "is_substitute": sp.is_substitute,
                "category_slug": sp.category_slug,
                "unit_mode": sp.unit_mode,
                "target_amount": str(sp.target_amount),
                "min_size": str(sp.min_size) if sp.min_size is not None else None,
                "max_size": str(sp.max_size) if sp.max_size is not None else None,
                "exclude_barcode": sp.exclude_barcode,
                "req_fat_percent": str(sp.req_fat_percent) if sp.req_fat_percent is not None else None,
                "req_gluten_free": sp.req_gluten_free,
                "req_lactose_free": sp.req_lactose_free,
                "req_sugar_free": sp.req_sugar_free,
                "req_organic": sp.req_organic,
                "req_whole_grain": sp.req_whole_grain,
                "use_whitelist": sp.needs_text_filter,
                "whitelist_json": whitelist_bcs,
                "restrict_stores": restrict_stores,
                "store_ids_json": sp.target_store_ids if restrict_stores else None,
            }
        )

    if not specs_payload:
        return direct_prices_by_store_bc, mismatch_barcodes, None

    cand_params = {
        "store_ids": store_ids,
        "specs_json": json.dumps(specs_payload, ensure_ascii=False),
        "mismatch_barcodes": sorted(mismatch_barcodes),
    }
    return direct_prices_by_store_bc, mismatch_barcodes, cand_params


def optimize_basket(
    db: Session,
    payload: BasketOptimizeRequest,
    now_utc: dt.datetime | None = None,
) -> BasketOptimizeResponse:
    """Execute focused bulk SQL queries + pure NumPy int64 basket optimization. Never logs user coordinates."""
    check_ts = now_utc or dt.datetime.now(dt.timezone.utc)
    penalty_agorot = nis_to_agorot(payload.constraints.travel_penalty_nis)
    penalty_nis_out = agorot_to_nis(penalty_agorot)
    num_items = len(payload.items)

    # Validate requested category_slugs against `categories` table upfront
    requested_cat_slugs = sorted(
        {it.category_slug for it in payload.items if isinstance(it, CategoryItemIn)}
    )
    categories_he_by_slug: dict[str, str] = {}
    if requested_cat_slugs:
        cat_rows = db.execute(
            text("SELECT slug, name_he FROM categories WHERE slug = ANY(CAST(:slugs AS text[]));"),
            {"slugs": requested_cat_slugs},
        ).mappings()
        for cr in cat_rows:
            categories_he_by_slug[str(cr["slug"])] = str(cr["name_he"])
        unknown_slugs = [s for s in requested_cat_slugs if s not in categories_he_by_slug]
        if unknown_slugs:
            raise HTTPException(
                status_code=422,
                detail=f"קטגוריה לא קיימת במערכת: {', '.join(unknown_slugs)}",
            )

    requested_exact_barcodes = sorted(
        {it.barcode for it in payload.items if isinstance(it, ExactBarcodeItemIn)}
    )
    products_by_barcode: dict[str, ProductMeta] = {}
    if requested_exact_barcodes:
        prod_rows = db.execute(
            text(
                """
                SELECT barcode,
                       display_name,
                       brand,
                       category_slug,
                       normalized_amount,
                       normalized_unit,
                       pack_count,
                       size_conflict,
                       classification_status,
                       price_ratio_suspect,
                       attributes
                  FROM products
                 WHERE barcode = ANY(CAST(:barcodes AS text[]));
                """
            ),
            {"barcodes": requested_exact_barcodes},
        ).mappings()
        for pr in prod_rows:
            meta = _row_to_product_meta(pr)
            products_by_barcode[meta.barcode] = meta

    # Query 1: Candidate tracked active stores within straight-line radius_km (capped at 60)
    store_rows = db.execute(
        text(CANDIDATE_STORES_SQL),
        {
            "lat": payload.location.lat,
            "lng": payload.location.lng,
            "radius_m": payload.location.radius_km * 1000.0,
            "excluded_chain_ids": payload.constraints.excluded_chain_ids,
        },
    ).mappings().all()

    stores: list[CandidateStoreRow] = [
        CandidateStoreRow(
            store_id=int(sr["store_id"]),
            chain_id=str(sr["chain_id"]),
            chain_name_he=str(sr["chain_name_he"]),
            sub_chain_id=str(sr["sub_chain_id"]),
            sub_chain_name=str(sr["sub_chain_name"]) if sr["sub_chain_name"] is not None else None,
            store_code=str(sr["store_code"]),
            store_name=str(sr["store_name"]),
            address_raw=str(sr["address_raw"]) if sr["address_raw"] is not None else None,
            city=str(sr["city"]) if sr["city"] is not None else None,
            distance_km=float(sr["distance_km"]),
            stale=is_chain_stale(sr["last_file_published_at"], check_ts),
        )
        for sr in store_rows
    ]

    if not stores:
        unpriced_all = [
            _build_missing_item_out(idx, it, products_by_barcode, categories_he_by_slug)
            for idx, it in enumerate(payload.items)
        ]
        return BasketOptimizeResponse(
            recommendation="NO_VALID_STORE",
            distance_type="straight_line",
            travel_penalty_nis=penalty_nis_out,
            total_items=num_items,
            gross_savings=None,
            net_savings=None,
            best_single_store=None,
            best_two_store_split=None,
            partial_coverage_alternatives=[],
            low_coverage_stores=[],
            unpriced_items=unpriced_all,
        )

    store_ids = [s.store_id for s in stores]
    store_idx_by_id = {s.store_id: idx for idx, s in enumerate(stores)}

    # Query A (exact barcodes) + suspect-mismatch precheck + Query B params preparation
    direct_prices_by_store_bc, mismatch_barcodes, cand_params = prepare_queries_and_candidate_params(
        db=db,
        payload=payload,
        store_ids=store_ids,
        products_by_barcode=products_by_barcode,
    )

    num_stores = len(stores)
    cost_agorot = np.zeros((num_stores, num_items), dtype=np.int64)
    valid_mask = np.zeros((num_stores, num_items), dtype=np.bool_)
    resolved_grid: list[list[ResolvedStoreItem | None]] = [
        [None] * num_items for _ in range(num_stores)
    ]

    # Populate direct EXACT_BARCODE cells from Query A
    exact_item_idx_by_bc = {
        it.barcode: idx for idx, it in enumerate(payload.items) if isinstance(it, ExactBarcodeItemIn)
    }
    for (sid, bc), unit_price_ag in direct_prices_by_store_bc.items():
        s_idx = store_idx_by_id.get(sid)
        i_idx = exact_item_idx_by_bc.get(bc)
        prod_meta = products_by_barcode.get(bc)
        if s_idx is None or i_idx is None or prod_meta is None:
            continue
        req_exact = payload.items[i_idx]
        assert isinstance(req_exact, ExactBarcodeItemIn)
        total_ag = unit_price_ag * req_exact.quantity
        resolved_cell = ResolvedStoreItem(
            cost_agorot=total_ag,
            unit_price_agorot=unit_price_ag,
            chosen_product=prod_meta,
            quantity=req_exact.quantity,
            packs_to_buy=None,
            substituted=False,
            original_product=None,
            price_warning=bc in mismatch_barcodes,
        )
        cost_agorot[s_idx, i_idx] = np.int64(total_ag)
        valid_mask[s_idx, i_idx] = True
        resolved_grid[s_idx][i_idx] = resolved_cell

    # Query B: Top-1 per-(spec, store) CATEGORY & SUBSTITUTE candidates
    if cand_params is not None:
        cand_rows = db.execute(text(CANDIDATE_RANKING_SQL), cand_params).mappings()
        for row in cand_rows:
            i_idx = int(row["spec_idx"])
            sid = int(row["store_id"])
            s_idx = store_idx_by_id.get(sid)
            if s_idx is None:
                continue
            bc = str(row["barcode"])
            chosen_meta = products_by_barcode.get(bc)
            if chosen_meta is None:
                chosen_meta = _row_to_product_meta(row)
                products_by_barcode[bc] = chosen_meta

            unit_price_ag = nis_to_agorot(row["price"])
            req_item = payload.items[i_idx]
            if isinstance(req_item, ExactBarcodeItemIn):
                orig_meta = products_by_barcode.get(req_item.barcode)
                total_ag = unit_price_ag * req_item.quantity
                resolved_cell = ResolvedStoreItem(
                    cost_agorot=total_ag,
                    unit_price_agorot=unit_price_ag,
                    chosen_product=chosen_meta,
                    quantity=req_item.quantity,
                    packs_to_buy=None,
                    substituted=True,
                    original_product=orig_meta,
                    price_warning=False,
                )
            else:
                packs = int(row["packs_to_buy"])
                total_ag = packs * unit_price_ag
                resolved_cell = ResolvedStoreItem(
                    cost_agorot=total_ag,
                    unit_price_agorot=unit_price_ag,
                    chosen_product=chosen_meta,
                    quantity=None,
                    packs_to_buy=packs,
                    substituted=False,
                    original_product=None,
                    price_warning=False,
                )
            cost_agorot[s_idx, i_idx] = np.int64(total_ag)
            valid_mask[s_idx, i_idx] = True
            resolved_grid[s_idx][i_idx] = resolved_cell

    engine_res = optimize_matrix(
        cost_agorot=cost_agorot,
        valid_mask=valid_mask,
        store_ids=store_ids,
        distances_km=[s.distance_km for s in stores],
        chain_ids=[s.chain_id for s in stores],
        max_stores=payload.constraints.max_stores,
        travel_penalty_agorot=penalty_agorot,
        missing_policy=payload.constraints.missing_policy,
    )

    # Collect barcodes actually used in returned plans for tightly scoped promo lookup
    needed_promo_barcodes_set: set[str] = set()
    needed_promo_store_ids_set: set[int] = set()

    def _collect_single_promos(plan: SingleStorePlan) -> None:
        sid = stores[plan.store_index].store_id
        needed_promo_store_ids_set.add(sid)
        for i_idx in plan.covered_item_indices:
            res_cell = resolved_grid[plan.store_index][i_idx]
            if res_cell is not None:
                needed_promo_barcodes_set.add(res_cell.chosen_product.barcode)

    def _collect_pair_promos(plan: TwoStorePlan) -> None:
        sid1 = stores[plan.store_1_index].store_id
        sid2 = stores[plan.store_2_index].store_id
        needed_promo_store_ids_set.add(sid1)
        needed_promo_store_ids_set.add(sid2)
        for i_idx in plan.store_1_item_indices:
            res_cell = resolved_grid[plan.store_1_index][i_idx]
            if res_cell is not None:
                needed_promo_barcodes_set.add(res_cell.chosen_product.barcode)
        for i_idx in plan.store_2_item_indices:
            res_cell = resolved_grid[plan.store_2_index][i_idx]
            if res_cell is not None:
                needed_promo_barcodes_set.add(res_cell.chosen_product.barcode)

    if engine_res.best_single_store is not None:
        _collect_single_promos(engine_res.best_single_store)
    if engine_res.best_two_store_split is not None:
        _collect_pair_promos(engine_res.best_two_store_split)
    for alt in engine_res.partial_coverage_alternatives:
        if isinstance(alt, SingleStorePlan):
            _collect_single_promos(alt)
        else:
            _collect_pair_promos(alt)
    for low_s in engine_res.low_coverage_stores:
        _collect_single_promos(low_s)

    # Query 4: Bulk active promo flags strictly for surviving winning barcodes
    promos_map: dict[tuple[int, str], tuple[bool, bool]] = {}
    if needed_promo_barcodes_set and needed_promo_store_ids_set:
        promo_rows = db.execute(
            text(PROMO_FLAGS_SQL),
            {
                "store_ids": sorted(needed_promo_store_ids_set),
                "barcodes": sorted(needed_promo_barcodes_set),
            },
        ).mappings()
        for pr in promo_rows:
            promos_map[(int(pr["store_id"]), str(pr["barcode"]))] = (
                bool(pr["has_promo"]),
                bool(pr["has_club_promo"]),
            )

    def _serialize_single_plan(plan: SingleStorePlan) -> SingleStoreOptionOut:
        st = stores[plan.store_index]
        lines: list[ShoppingListLineOut] = []
        for i_idx in plan.covered_item_indices:
            resolved = resolved_grid[plan.store_index][i_idx]
            assert resolved is not None
            p_flags = promos_map.get((st.store_id, resolved.chosen_product.barcode), (False, False))
            lines.append(
                _build_shopping_line_out(
                    item_index=i_idx,
                    req_item=payload.items[i_idx],
                    resolved=resolved,
                    store_stale=st.stale,
                    promo_flags=p_flags,
                )
            )
        missing_out = [
            _build_missing_item_out(i_idx, payload.items[i_idx], products_by_barcode, categories_he_by_slug)
            for i_idx in plan.missing_item_indices
        ]
        cov_pct = round(100.0 * plan.covered_count / plan.total_items, 1)
        return SingleStoreOptionOut(
            store_id=st.store_id,
            chain_id=st.chain_id,
            chain_name_he=st.chain_name_he,
            sub_chain_id=st.sub_chain_id,
            sub_chain_name=st.sub_chain_name,
            store_code=st.store_code,
            store_name=st.store_name,
            address_raw=st.address_raw,
            city=st.city,
            distance_km=st.distance_km,
            stale=st.stale,
            subtotal=agorot_to_nis(plan.subtotal_agorot),
            total=agorot_to_nis(plan.total_agorot),
            covered_count=plan.covered_count,
            total_items=plan.total_items,
            coverage_pct=cov_pct,
            is_partial_coverage=plan.is_partial_coverage,
            missing_count=len(missing_out),
            missing_items=missing_out,
            items=lines,
        )

    def _serialize_pair_plan(plan: TwoStorePlan) -> TwoStoreSplitOptionOut:
        st1 = stores[plan.store_1_index]
        st2 = stores[plan.store_2_index]

        lines1: list[ShoppingListLineOut] = []
        for i_idx in plan.store_1_item_indices:
            resolved = resolved_grid[plan.store_1_index][i_idx]
            assert resolved is not None
            p_flags = promos_map.get((st1.store_id, resolved.chosen_product.barcode), (False, False))
            lines1.append(
                _build_shopping_line_out(
                    item_index=i_idx,
                    req_item=payload.items[i_idx],
                    resolved=resolved,
                    store_stale=st1.stale,
                    promo_flags=p_flags,
                )
            )

        lines2: list[ShoppingListLineOut] = []
        for i_idx in plan.store_2_item_indices:
            resolved = resolved_grid[plan.store_2_index][i_idx]
            assert resolved is not None
            p_flags = promos_map.get((st2.store_id, resolved.chosen_product.barcode), (False, False))
            lines2.append(
                _build_shopping_line_out(
                    item_index=i_idx,
                    req_item=payload.items[i_idx],
                    resolved=resolved,
                    store_stale=st2.stale,
                    promo_flags=p_flags,
                )
            )

        leg1 = SplitStoreLegOut(
            store_id=st1.store_id,
            chain_id=st1.chain_id,
            chain_name_he=st1.chain_name_he,
            sub_chain_id=st1.sub_chain_id,
            sub_chain_name=st1.sub_chain_name,
            store_code=st1.store_code,
            store_name=st1.store_name,
            address_raw=st1.address_raw,
            city=st1.city,
            distance_km=st1.distance_km,
            stale=st1.stale,
            subtotal=agorot_to_nis(plan.store_1_subtotal_agorot),
            assigned_count=len(lines1),
            items=lines1,
        )
        leg2 = SplitStoreLegOut(
            store_id=st2.store_id,
            chain_id=st2.chain_id,
            chain_name_he=st2.chain_name_he,
            sub_chain_id=st2.sub_chain_id,
            sub_chain_name=st2.sub_chain_name,
            store_code=st2.store_code,
            store_name=st2.store_name,
            address_raw=st2.address_raw,
            city=st2.city,
            distance_km=st2.distance_km,
            stale=st2.stale,
            subtotal=agorot_to_nis(plan.store_2_subtotal_agorot),
            assigned_count=len(lines2),
            items=lines2,
        )
        missing_out = [
            _build_missing_item_out(i_idx, payload.items[i_idx], products_by_barcode, categories_he_by_slug)
            for i_idx in plan.missing_item_indices
        ]
        cov_pct = round(100.0 * plan.covered_count / plan.total_items, 1)
        return TwoStoreSplitOptionOut(
            stores=[leg1, leg2],
            subtotal=agorot_to_nis(plan.subtotal_agorot),
            travel_penalty_nis=agorot_to_nis(plan.travel_penalty_agorot),
            total=agorot_to_nis(plan.total_agorot),
            total_distance_km=round(st1.distance_km + st2.distance_km, 2),
            stale=st1.stale or st2.stale,
            covered_count=plan.covered_count,
            total_items=plan.total_items,
            coverage_pct=cov_pct,
            is_partial_coverage=plan.is_partial_coverage,
            missing_count=len(missing_out),
            missing_items=missing_out,
        )

    best_single_out = (
        _serialize_single_plan(engine_res.best_single_store)
        if engine_res.best_single_store is not None
        else None
    )
    best_pair_out = (
        _serialize_pair_plan(engine_res.best_two_store_split)
        if engine_res.best_two_store_split is not None
        else None
    )
    alts_out: list[AlternativeOptionOut] = [
        _serialize_single_plan(alt) if isinstance(alt, SingleStorePlan) else _serialize_pair_plan(alt)
        for alt in engine_res.partial_coverage_alternatives
    ]
    low_cov_out = [_serialize_single_plan(low_s) for low_s in engine_res.low_coverage_stores]
    unpriced_out = [
        _build_missing_item_out(i_idx, payload.items[i_idx], products_by_barcode, categories_he_by_slug)
        for i_idx in engine_res.unpriced_item_indices
    ]

    return BasketOptimizeResponse(
        recommendation=engine_res.recommendation,
        distance_type="straight_line",
        travel_penalty_nis=penalty_nis_out,
        total_items=num_items,
        gross_savings=(
            agorot_to_nis(engine_res.gross_savings_agorot)
            if engine_res.gross_savings_agorot is not None
            else None
        ),
        net_savings=(
            agorot_to_nis(engine_res.net_savings_agorot)
            if engine_res.net_savings_agorot is not None
            else None
        ),
        best_single_store=best_single_out,
        best_two_store_split=best_pair_out,
        partial_coverage_alternatives=alts_out,
        low_coverage_stores=low_cov_out,
        unpriced_items=unpriced_out,
    )
