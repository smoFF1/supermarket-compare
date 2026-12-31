from __future__ import annotations

import math
import re
from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from app.etl.classifier import ALLOWED_ATTRIBUTE_KEY_SET
from app.etl.normalize import normalize_search_text

_BARCODE_RE = re.compile(r"^(?:\d{8}|\d{13})$")

BOOL_ATTRIBUTE_KEYS: frozenset[str] = frozenset(
    {"sugar_free", "gluten_free", "lactose_free", "organic", "whole_grain"}
)
STR_ATTRIBUTE_KEYS: frozenset[str] = frozenset({"flavor", "diet_type"})


def _reject_bool_number(v: Any, field_name: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float, Decimal)):
        raise ValueError(f"{field_name} must be a finite number")
    f = float(v)
    if not math.isfinite(f):
        raise ValueError(f"{field_name} must be finite")
    return f


class BasketLocationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lat: float = Field(..., ge=-90.0, le=90.0, allow_inf_nan=False)
    lng: float = Field(..., ge=-180.0, le=180.0, allow_inf_nan=False)
    radius_km: float = Field(default=5.0, ge=0.5, le=50.0, allow_inf_nan=False)

    @field_validator("lat", "lng", "radius_km", mode="before")
    @classmethod
    def _validate_numeric_coords(cls, v: Any, info: Any) -> float:
        return _reject_bool_number(v, str(info.field_name))


class BasketConstraintsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_stores: StrictInt = Field(default=2, ge=1, le=2)
    travel_penalty_nis: float = Field(default=0.0, ge=0.0, le=500.0, allow_inf_nan=False)
    missing_policy: Literal["SUBSTITUTE", "STRICT"] = "SUBSTITUTE"
    excluded_chain_ids: list[StrictStr] = Field(default_factory=list, max_length=20)

    @field_validator("travel_penalty_nis", mode="before")
    @classmethod
    def _validate_penalty(cls, v: Any) -> float:
        return _reject_bool_number(v, "travel_penalty_nis")

    @field_validator("excluded_chain_ids")
    @classmethod
    def _validate_excluded_chains(cls, v: list[str]) -> list[str]:
        cleaned: list[str] = []
        for raw in v:
            s = raw.strip()
            if not s or len(s) > 50:
                raise ValueError("excluded_chain_ids entries must be 1..50 non-whitespace characters")
            cleaned.append(s)
        return cleaned


class CategoryFiltersIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    brands: list[StrictStr] | None = Field(default=None, max_length=20)
    min_size: float | None = Field(default=None, ge=0.0, le=100000.0, allow_inf_nan=False)
    max_size: float | None = Field(default=None, gt=0.0, le=100000.0, allow_inf_nan=False)
    attributes: dict[str, Any] | None = None

    @field_validator("min_size", "max_size", mode="before")
    @classmethod
    def _validate_size_bounds(cls, v: Any, info: Any) -> float | None:
        if v is None:
            return None
        return _reject_bool_number(v, str(info.field_name))

    @field_validator("brands")
    @classmethod
    def _validate_brands(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        if len(v) > 20:
            raise ValueError("brands may contain at most 20 entries")
        cleaned: list[str] = []
        for entry in v:
            if len(entry) > 100 or not entry.strip():
                raise ValueError("Each brand filter entry must be non-empty and <= 100 chars")
            cleaned.append(entry.strip())
        return cleaned

    @field_validator("attributes")
    @classmethod
    def _validate_attributes(cls, v: dict[str, Any] | None) -> dict[str, Any] | None:
        if v is None:
            return None
        if not isinstance(v, dict):
            raise ValueError("attributes must be an object")
        cleaned: dict[str, Any] = {}
        for key, val in v.items():
            if not isinstance(key, str) or key not in ALLOWED_ATTRIBUTE_KEY_SET:
                raise ValueError(f"Unsupported attribute filter key: {key!r}")
            if key == "fat_percent":
                num = _reject_bool_number(val, "fat_percent")
                if not (0.0 <= num <= 100.0):
                    raise ValueError("fat_percent must be between 0 and 100")
                cleaned[key] = num
            elif key in BOOL_ATTRIBUTE_KEYS:
                if not isinstance(val, bool):
                    raise ValueError(f"Attribute {key!r} must be strictly a boolean")
                cleaned[key] = val
            elif key in STR_ATTRIBUTE_KEYS:
                if not isinstance(val, str):
                    raise ValueError(f"Attribute {key!r} must be a string")
                stripped = val.strip()
                if not stripped or len(stripped) > 100:
                    raise ValueError(f"Attribute {key!r} must be a non-empty string <= 100 chars")
                cleaned[key] = stripped
        return cleaned

    @model_validator(mode="after")
    def _check_min_max_order(self) -> CategoryFiltersIn:
        if self.min_size is not None and self.max_size is not None and self.min_size > self.max_size:
            raise ValueError("min_size cannot be greater than max_size")
        return self


class ExactBarcodeItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_type: Literal["EXACT_BARCODE"]
    barcode: StrictStr
    quantity: StrictInt = Field(default=1, ge=1, le=99)
    allow_substitute: StrictBool = True
    client_item_id: StrictStr | None = Field(default=None, max_length=100)

    @field_validator("barcode")
    @classmethod
    def _validate_barcode(cls, v: str) -> str:
        bc = v.strip()
        if not _BARCODE_RE.fullmatch(bc):
            raise ValueError("barcode must be digits-only of length 8 or 13")
        return bc


class CategoryItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_type: Literal["CATEGORY"]
    category_slug: StrictStr
    target_amount: float = Field(..., gt=0.0, le=100000.0, allow_inf_nan=False)
    target_unit: Literal["g", "ml", "unit"]
    filters: CategoryFiltersIn = Field(default_factory=CategoryFiltersIn)
    client_item_id: StrictStr | None = Field(default=None, max_length=100)

    @field_validator("category_slug")
    @classmethod
    def _validate_slug(cls, v: str) -> str:
        slug = v.strip()
        if not slug or len(slug) > 80:
            raise ValueError("category_slug must be non-empty and <= 80 characters")
        if slug == "other":
            raise ValueError("category_slug 'other' cannot be optimized")
        return slug

    @field_validator("target_amount", mode="before")
    @classmethod
    def _validate_target_amount(cls, v: Any) -> float:
        return _reject_bool_number(v, "target_amount")

    @field_validator("filters", mode="before")
    @classmethod
    def _default_filters_when_none(cls, v: Any) -> Any:
        return CategoryFiltersIn() if v is None else v


BasketRequestItem = Annotated[
    ExactBarcodeItemIn | CategoryItemIn,
    Field(discriminator="item_type"),
]


def canonical_category_dedup_key(item: CategoryItemIn) -> tuple[Any, ...]:
    flt = item.filters
    brands_key = tuple(
        sorted({normalize_search_text(b) for b in (flt.brands or []) if normalize_search_text(b)})
    )
    min_key = round(float(flt.min_size), 4) if flt.min_size is not None else None
    max_key = round(float(flt.max_size), 4) if flt.max_size is not None else None
    attrs_items: list[tuple[str, Any]] = []
    for k, val in (flt.attributes or {}).items():
        if k == "fat_percent":
            attrs_items.append((k, round(float(val), 4)))
        elif isinstance(val, str):
            attrs_items.append((k, normalize_search_text(val)))
        else:
            attrs_items.append((k, val))
    attrs_key = tuple(sorted(attrs_items))
    return (item.category_slug, item.target_unit, brands_key, min_key, max_key, attrs_key)


class BasketOptimizeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    location: BasketLocationIn
    constraints: BasketConstraintsIn = Field(default_factory=BasketConstraintsIn)
    items: list[BasketRequestItem] = Field(..., min_length=1, max_length=60)

    @field_validator("constraints", mode="before")
    @classmethod
    def _default_constraints_when_none(cls, v: Any) -> Any:
        return BasketConstraintsIn() if v is None else v

    @model_validator(mode="after")
    def _reject_duplicate_items(self) -> BasketOptimizeRequest:
        seen_barcodes: set[str] = set()
        seen_categories: set[tuple[Any, ...]] = set()
        for item in self.items:
            if isinstance(item, ExactBarcodeItemIn):
                if item.barcode in seen_barcodes:
                    raise ValueError(f"Duplicate EXACT_BARCODE item: {item.barcode}")
                seen_barcodes.add(item.barcode)
            else:
                dedup_key = canonical_category_dedup_key(item)
                if dedup_key in seen_categories:
                    raise ValueError(
                        f"Duplicate identical CATEGORY item for {item.category_slug!r} ({item.target_unit})"
                    )
                seen_categories.add(dedup_key)
        return self


# ---------------------------------------------------------------------------
# Response Models
# ---------------------------------------------------------------------------

RecommendationLiteral = Literal["SINGLE_STORE", "SPLIT", "SPLIT_FOR_COVERAGE", "NO_VALID_STORE"]


class BasketMissingItemOut(BaseModel):
    item_index: int
    client_item_id: str | None = None
    item_type: Literal["EXACT_BARCODE", "CATEGORY"]
    barcode: str | None = None
    name: str | None = None
    category_slug: str | None = None
    quantity: int | None = None
    target_amount: float | None = None
    target_unit: Literal["g", "ml", "unit"] | None = None


class ShoppingListLineOut(BaseModel):
    item_index: int
    client_item_id: str | None = None
    item_type: Literal["EXACT_BARCODE", "CATEGORY"]
    barcode: str
    name: str
    brand: str | None = None
    category_slug: str | None = None
    normalized_amount: float | None = None
    normalized_unit: str | None = None
    pack_count: int = 1
    unit_price: float
    quantity: int | None = None
    packs_to_buy: int | None = None
    line_total: float
    substituted: bool = False
    original_barcode: str | None = None
    original_name: str | None = None
    original_normalized_amount: float | None = None
    original_normalized_unit: str | None = None
    original_pack_count: int | None = None
    substitute_barcode: str | None = None
    substitute_name: str | None = None
    substitute_normalized_amount: float | None = None
    substitute_normalized_unit: str | None = None
    substitute_pack_count: int | None = None
    has_promo: bool = False
    has_club_promo: bool = False
    stale: bool = False
    price_warning: bool = False


class SingleStoreOptionOut(BaseModel):
    option_type: Literal["SINGLE_STORE"] = "SINGLE_STORE"
    store_id: int
    chain_id: str
    chain_name_he: str
    sub_chain_id: str
    sub_chain_name: str | None = None
    store_code: str
    store_name: str
    address_raw: str | None = None
    city: str | None = None
    distance_km: float
    stale: bool = False
    subtotal: float
    total: float
    covered_count: int
    total_items: int
    coverage_pct: float
    is_partial_coverage: bool
    missing_count: int
    missing_items: list[BasketMissingItemOut] = Field(default_factory=list)
    items: list[ShoppingListLineOut] = Field(default_factory=list)


class SplitStoreLegOut(BaseModel):
    store_id: int
    chain_id: str
    chain_name_he: str
    sub_chain_id: str
    sub_chain_name: str | None = None
    store_code: str
    store_name: str
    address_raw: str | None = None
    city: str | None = None
    distance_km: float
    stale: bool = False
    subtotal: float
    assigned_count: int
    items: list[ShoppingListLineOut] = Field(default_factory=list)


class TwoStoreSplitOptionOut(BaseModel):
    option_type: Literal["TWO_STORE_SPLIT"] = "TWO_STORE_SPLIT"
    stores: list[SplitStoreLegOut]
    subtotal: float
    travel_penalty_nis: float
    total: float
    total_distance_km: float
    stale: bool = False
    covered_count: int
    total_items: int
    coverage_pct: float
    is_partial_coverage: bool
    missing_count: int
    missing_items: list[BasketMissingItemOut] = Field(default_factory=list)


AlternativeOptionOut = Annotated[
    SingleStoreOptionOut | TwoStoreSplitOptionOut,
    Field(discriminator="option_type"),
]


class BasketOptimizeResponse(BaseModel):
    recommendation: RecommendationLiteral
    distance_type: Literal["straight_line"] = "straight_line"
    travel_penalty_nis: float
    total_items: int
    gross_savings: float | None = None
    net_savings: float | None = None
    best_single_store: SingleStoreOptionOut | None = None
    best_two_store_split: TwoStoreSplitOptionOut | None = None
    partial_coverage_alternatives: list[AlternativeOptionOut] = Field(default_factory=list)
    low_coverage_stores: list[SingleStoreOptionOut] = Field(default_factory=list)
    unpriced_items: list[BasketMissingItemOut] = Field(default_factory=list)
