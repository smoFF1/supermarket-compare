from __future__ import annotations

import datetime as dt
from decimal import Decimal

from pydantic import BaseModel, Field


class CityCentroidOut(BaseModel):
    city_he: str
    lat: float
    lng: float


class NearbyStoreOut(BaseModel):
    store_id: int
    chain_id: str
    chain_name_he: str
    sub_chain_id: str
    sub_chain_name: str | None = None
    store_code: str
    name: str
    address_raw: str | None = None
    city: str | None = None
    match_quality: str | None = None
    distance_km: float | None = None
    last_synced_at: dt.datetime | None = None
    last_file_published_at: dt.datetime | None = None
    stale: bool = False


class CategoryOut(BaseModel):
    slug: str
    parent_slug: str | None = None
    name_he: str
    default_unit: str


class StorePromoItemOut(BaseModel):
    promo_id: str
    description: str
    is_club_only: bool = False
    ends_at: dt.datetime | None = None


class StorePriceOfferOut(BaseModel):
    store_id: int
    chain_id: str
    chain_name_he: str
    sub_chain_id: str | None = None
    sub_chain_name: str | None = None
    store_code: str
    store_name: str
    address_raw: str | None = None
    city: str | None = None
    match_quality: str | None = None
    distance_km: float | None = None
    price: Decimal
    price_per_100: Decimal | None = None
    price_per_unit: Decimal | None = None
    last_seen_at: dt.datetime
    has_promo: bool = False
    has_club_promo: bool = False
    promo_description: str | None = None
    promotions: list[StorePromoItemOut] = Field(default_factory=list)
    stale: bool = False


class ProductSearchItemOut(BaseModel):
    barcode: str
    display_name: str
    manufacturer: str | None = None
    brand: str | None = None
    image_url: str | None = None
    has_local_image: bool = False
    image_checked: bool = False
    category_slug: str | None = None
    normalized_amount: Decimal | None = None
    normalized_unit: str | None = None
    pack_count: int = 1
    size_conflict: bool = False
    price_ratio_suspect: bool = False
    similarity_score: float = Field(ge=0.0)
    min_price: Decimal | None = None
    max_price: Decimal | None = None
    store_prices: list[StorePriceOfferOut] = Field(default_factory=list)


class ResolveImagesRequest(BaseModel):
    barcodes: list[str] = Field(default_factory=list, max_length=40)


class ResolveImagesResponse(BaseModel):
    fetch_enabled: bool = False
    images: dict[str, str | None] = Field(default_factory=dict)


class ProductSearchResponse(BaseModel):
    query: str
    normalized_query: str
    matching_categories: list[CategoryOut] = Field(default_factory=list)
    products: list[ProductSearchItemOut] = Field(default_factory=list)


class ProductPricesResponse(BaseModel):
    barcode: str
    display_name: str
    manufacturer: str | None = None
    image_url: str | None = None
    has_local_image: bool = False
    category_slug: str | None = None
    normalized_amount: Decimal | None = None
    normalized_unit: str | None = None
    pack_count: int = 1
    size_conflict: bool = False
    price_ratio_suspect: bool = False
    prices: list[StorePriceOfferOut] = Field(default_factory=list)


class StoreFreshnessOut(BaseModel):
    store_id: int
    chain_id: str
    chain_name_he: str
    sub_chain_id: str
    sub_chain_name: str | None = None
    store_code: str
    name: str
    city: str | None = None
    last_file_published_at: dt.datetime | None = None
    stale: bool


class ChainFreshnessOut(BaseModel):
    chain_id: str
    name_he: str
    scraper_key: str
    publish_cadence_hours: int | None = None
    threshold_hours: int = 48
    last_successful_run: dt.datetime | None = None
    last_promo_run: dt.datetime | None = None
    last_stores_run: dt.datetime | None = None
    tracked_stores_count: int
    stores_without_data: int = 0
    fresh_stores_count: int
    fresh_stores_pct: float
    is_stale: bool
    is_promo_stale: bool = True


class SystemFreshnessResponse(BaseModel):
    checked_at: dt.datetime
    total_tracked_stores: int
    stores_without_data: int = 0
    chains: list[ChainFreshnessOut]
    stores: list[StoreFreshnessOut] = Field(default_factory=list)
