from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

from geoalchemy2 import Geography
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    desc,
    func,
)
from sqlalchemy.dialects.postgresql import CHAR, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Chain(Base):
    __tablename__ = "chains"

    chain_id: Mapped[str] = mapped_column(String(20), primary_key=True)
    name_he: Mapped[str] = mapped_column(String(100), nullable=False)
    scraper_key: Mapped[str] = mapped_column(String(60), nullable=False)
    publish_cadence_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class Store(Base):
    __tablename__ = "stores"
    __table_args__ = (
        UniqueConstraint("chain_id", "sub_chain_id", "store_code"),
        CheckConstraint(
            "match_quality IS NULL OR match_quality IN ('precise', 'needs_manual_check')",
            name="ck_stores_match_quality",
        ),
        Index("idx_stores_location", "location", postgresql_using="gist"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    chain_id: Mapped[str] = mapped_column(String(20), ForeignKey("chains.chain_id"), nullable=False)
    sub_chain_id: Mapped[str] = mapped_column(String(20), nullable=False)
    sub_chain_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    store_code: Mapped[str] = mapped_column(String(20), nullable=False)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    address_raw: Mapped[str | None] = mapped_column(String(255), nullable=True)
    city: Mapped[str | None] = mapped_column(String(100), nullable=True)
    location: Mapped[Any | None] = mapped_column(
        Geography(geometry_type="POINT", srid=4326, spatial_index=False), nullable=True
    )
    coord_source: Mapped[str | None] = mapped_column(String(30), nullable=True)
    match_quality: Mapped[str | None] = mapped_column(String(30), nullable=True)
    is_tracked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_synced_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_file_published_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Category(Base):
    __tablename__ = "categories"
    __table_args__ = (
        CheckConstraint("default_unit IN ('g', 'ml', 'unit')", name="ck_categories_default_unit"),
    )

    slug: Mapped[str] = mapped_column(String(80), primary_key=True)
    parent_slug: Mapped[str | None] = mapped_column(String(80), ForeignKey("categories.slug"), nullable=True)
    name_he: Mapped[str] = mapped_column(String(100), nullable=False)
    default_unit: Mapped[str] = mapped_column(String(10), nullable=False)


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint(
            "normalized_unit IS NULL OR normalized_unit IN ('g', 'ml', 'unit')",
            name="ck_products_normalized_unit",
        ),
        CheckConstraint(
            "size_source IN ('XML_FIELDS', 'NAME_REGEX', 'NONE')",
            name="ck_products_size_source",
        ),
        CheckConstraint(
            "classification_status IN ('PENDING', 'DONE', 'NEEDS_REVIEW', 'FAILED')",
            name="ck_products_classification_status",
        ),
        CheckConstraint(
            "classification_source IN ('NONE', 'DETERMINISTIC', 'LLM', 'MANUAL')",
            name="ck_products_classification_source",
        ),
        CheckConstraint("pack_count >= 1", name="ck_products_pack_count_positive"),
        Index(
            "idx_products_search_trgm",
            "search_text",
            postgresql_using="gin",
            postgresql_ops={"search_text": "gin_trgm_ops"},
        ),
        Index("idx_products_category", "category_slug"),
    )

    barcode: Mapped[str] = mapped_column(String(20), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    search_text: Mapped[str] = mapped_column(Text, nullable=False)
    manufacturer: Mapped[str | None] = mapped_column(String(150), nullable=True)
    brand: Mapped[str | None] = mapped_column(String(100), nullable=True)
    image_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    image_checked_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    category_slug: Mapped[str | None] = mapped_column(String(80), ForeignKey("categories.slug"), nullable=True)
    normalized_amount: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    normalized_unit: Mapped[str | None] = mapped_column(String(10), nullable=True)
    pack_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    size_source: Mapped[str] = mapped_column(String(20), nullable=False, default="NONE")
    size_conflict: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    price_ratio_suspect: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    classification_status: Mapped[str] = mapped_column(String(20), nullable=False, default="PENDING")
    classification_source: Mapped[str] = mapped_column(String(20), nullable=False, default="NONE")
    confidence_score: Mapped[Decimal | None] = mapped_column(Numeric(3, 2), nullable=True)
    enrichment_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    review_reason: Mapped[str | None] = mapped_column(String(50), nullable=True)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ProductNameObservation(Base):
    __tablename__ = "product_name_observations"
    __table_args__ = (Index("idx_product_name_obs_barcode", "barcode"),)

    chain_id: Mapped[str] = mapped_column(String(20), ForeignKey("chains.chain_id"), primary_key=True)
    barcode: Mapped[str] = mapped_column(
        String(20), ForeignKey("products.barcode", ondelete="CASCADE"), primary_key=True
    )
    raw_name: Mapped[str] = mapped_column(String(255), nullable=False)
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(10, 3), nullable=True)
    unit_of_measure: Mapped[str | None] = mapped_column(String(50), nullable=True)
    unit_qty: Mapped[str | None] = mapped_column(String(50), nullable=True)
    last_seen_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class StorePrice(Base):
    __tablename__ = "store_prices"
    __table_args__ = (
        CheckConstraint("price > 0", name="ck_store_prices_positive"),
        Index("idx_store_prices_barcode_price", "barcode", "price"),
    )

    store_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("stores.id", ondelete="CASCADE"), primary_key=True
    )
    barcode: Mapped[str] = mapped_column(
        String(20), ForeignKey("products.barcode", ondelete="CASCADE"), primary_key=True
    )
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    price_updated_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PriceHistory(Base):
    __tablename__ = "price_history"
    __table_args__ = (
        Index("idx_price_history_lookup", "barcode", "store_id", desc("recorded_at")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    store_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("stores.id", ondelete="CASCADE"), nullable=False
    )
    barcode: Mapped[str] = mapped_column(
        String(20), ForeignKey("products.barcode", ondelete="CASCADE"), nullable=False
    )
    old_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    new_price: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    valid_from: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    recorded_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class StorePromoFlag(Base):
    __tablename__ = "store_promo_flags"

    store_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("stores.id", ondelete="CASCADE"), primary_key=True
    )
    # Intentionally no FK to products(barcode) per SPEC v2.3 Section 4:
    # PromoFull files often reference chain-wide barcodes not stocked in this store's PriceFull.
    barcode: Mapped[str] = mapped_column(String(20), primary_key=True)
    promo_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    club_id: Mapped[str] = mapped_column(String(100), nullable=False, default="0")
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    ends_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class IngestionFile(Base):
    __tablename__ = "ingestion_files"
    __table_args__ = (
        UniqueConstraint("chain_id", "file_name", "file_hash"),
        CheckConstraint(
            "file_type IN ('Stores', 'PriceFull', 'PromoFull', 'Price', 'Promo')",
            name="ck_ingestion_files_type",
        ),
        CheckConstraint(
            "status IN ('SUCCESS', 'FAILED', 'PARTIAL')",
            name="ck_ingestion_files_status",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chain_id: Mapped[str] = mapped_column(String(20), ForeignKey("chains.chain_id"), nullable=False)
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    file_type: Mapped[str] = mapped_column(String(20), nullable=False)
    file_published_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    file_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    rows_read: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    rows_loaded: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    rows_rejected: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    invalid_ean13_check_count: Mapped[int | None] = mapped_column(Integer, nullable=True, default=0)
    rejected_weighted_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rejected_short_code_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rejected_invalid_check_digit_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rejected_nonpositive_price_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    xml_recover_errors: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    processed_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
