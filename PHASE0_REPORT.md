# PHASE 0 REPORT — Milestone M0 Verification
Generated reproducibly by `scripts/analyze_phase0.py` on **2026-11-27T13:07:14+02:00** from real supermarket files downloaded into `samples/` and scraper journals in `samples/_download_log/`.
## 1. Environment, Tooling & Download Summary
| Component | Recorded Value |
| --- | --- |
| OS / Platform | `Linux-6.6.87.2-microsoft-standard-WSL2-x86_64-with-glibc2.39` |
| Python version (`.venv`) | `3.12.3` |
| `il-supermarket-scraper` version | `1.1.2` |
| `lxml` version | `5.4.0` |
| Scraper API & README options used | `il_supermarket_scarper.ScarpingTask` with `enabled_scrapers`, `files_types` (`STORE_FILE`, `PRICE_FULL_FILE`, `PRICE_FILE`, `PROMO_FULL_FILE`, `PROMO_FILE`), `file_name_regex`, `limit`, `output_configuration={'output_mode': 'disk', ...}`, `status_configuration={'database_type': 'json', ...}` |
| Observation window | 2 full portal listing passes ~18.2 hours apart (`2026-11-26 18:27+02:00` and `2026-11-27 12:36+02:00`) + sample downloads into `samples/<CHAIN>/` |

> [!NOTE]
> **File-name preservation & automatic gunzip in `il-supermarket-scraper` 1.1.2:** `DiskFileOutput` (`il_supermarket_scarper/utils/files/gzip_utils.py::extract_if_compressed`) always decompresses `.gz`/`.zip` streams in memory and writes `<original_stem>.xml` to disk, preserving the exact chain ID, sub-chain ID, store ID, and timestamp in the filename. Original on-portal filenames, download URLs, and compressed byte sizes are recorded by the scraper's status journal (`saw` events in `samples/_download_log/status/*.json` and `samples/_download_log/listings/*.json`).

### Downloaded Sample Inventory (`samples/<CHAIN>/`)
| Chain | Type | Files | Uncompressed MB | Distinct Stores | Filename Timestamp Span & Payload Summary |
| --- | --- | --- | --- | --- | --- |
| `SHUFERSAL` | `stores` | 2 | 0.18 | 1 | `2026-11-26 02:00` → `2026-11-27 02:00` (418 stores in latest) |
| `SHUFERSAL` | `pricefull` | 3 | 16.44 | 3 | `2026-11-27 04:00` → `2026-11-27 04:00` (min 6,219, med 6,507, max 7,459 items/file) |
| `SHUFERSAL` | `price` | 417 | 4.06 | 417 | `2026-11-27 02:40` → `2026-11-27 12:00` (min 1, med 12, max 97 items/file) |
| `SHUFERSAL` | `promofull` | 43 | 235.29 | 43 | `2026-11-27 04:00` → `2026-11-27 04:00` (64,040 promos / 378,426 item links) |
| `SHUFERSAL` | `promo` | 419 | 31.05 | 419 | `2026-11-26 02:00` → `2026-11-27 12:00` (2,086 promos / 64,264 item links) |
| `RAMI_LEVY` | `stores` | 2 | 0.07 | 1 | `2026-11-24 05:05` → `2026-11-27 05:05` (99 stores in latest) |
| `RAMI_LEVY` | `pricefull` | 3 | 29.13 | 3 | `2026-11-27 12:00` → `2026-11-27 12:15` (min 7,625, med 12,931, max 14,631 items/file) |
| `RAMI_LEVY` | `price` | 59 | 39.49 | 11 | `2026-11-27 06:00` → `2026-11-27 12:00` (min 170, med 883, max 1,030 items/file) |
| `RAMI_LEVY` | `promofull` | 47 | 432.59 | 18 | `2026-11-27 00:10` → `2026-11-27 12:16` (129,953 promos / 680,716 item links) |
| `RAMI_LEVY` | `promo` | 265 | 3.64 | 68 | `2026-10-11 10:02` → `2026-11-27 12:00` (2,137 promos / 4,528 item links) |
| `YOHANANOF` | `stores` | 2 | 0.04 | 1 | `2026-11-24 01:00` → `2026-11-27 01:00` (51 stores in latest) |
| `YOHANANOF` | `pricefull` | 3 | 26.64 | 3 | `2026-11-27 00:40` → `2026-11-27 00:40` (min 10,744, med 11,117, max 12,001 items/file) |
| `YOHANANOF` | `price` | 236 | 0.33 | 47 | `2026-11-27 06:40` → `2026-11-27 11:40` (min 1, med 1, max 19 items/file) |
| `YOHANANOF` | `promofull` | 51 | 299.65 | 47 | `2024-11-01 05:01` → `2026-11-27 00:40` (122,187 promos / 406,595 item links) |
| `YOHANANOF` | `promo` | 154 | 1.42 | 43 | `2026-11-27 09:40` → `2026-11-27 12:40` (299 promos / 2,447 item links) |
| `OSHER_AD` | `stores` | 2 | 0.02 | 1 | `2026-11-24 08:05` → `2026-11-27 08:05` (24 stores in latest) |
| `OSHER_AD` | `pricefull` | 3 | 15.50 | 3 | `2026-11-27 11:05` → `2026-11-27 11:05` (min 5,801, med 6,308, max 6,516 items/file) |
| `OSHER_AD` | `price` | 54 | 2.20 | 22 | `2026-11-27 08:00` → `2026-11-27 12:00` (min 1, med 8, max 519 items/file) |
| `OSHER_AD` | `promofull` | 48 | 115.44 | 24 | `2026-11-27 07:00` → `2026-11-27 11:15` (43,636 promos / 162,319 item links) |
| `OSHER_AD` | `promo` | 20 | 0.29 | 11 | `2026-11-27 09:00` → `2026-11-27 12:01` (106 promos / 411 item links) |
| `VICTORY` | — | 0 | 0.0 | 0 | — (deprecated scraper; see Section 2) |
| `VICTORY_NEW_SOURCE` | `stores` | 1 | 0.01 | 1 | `2026-11-27 06:01` → `2026-11-27 06:01` (70 stores in latest) |
| `VICTORY_NEW_SOURCE` | `pricefull` | 3 | 20.77 | 3 | `2026-11-27 05:01` → `2026-11-27 05:01` (min 8,041, med 8,421, max 8,927 items/file) |
| `VICTORY_NEW_SOURCE` | `price` | 61 | 426.53 | 43 | `2026-11-27 06:01` → `2026-11-27 12:08` (min 4,590, med 8,456, max 10,447 items/file) |
| `VICTORY_NEW_SOURCE` | `promofull` | 70 | 382.82 | 70 | `2026-11-27 05:00` → `2026-11-27 05:18` (237,901 promos / 249,599 item links) |
| `VICTORY_NEW_SOURCE` | `promo` | 458 | 142.62 | 70 | `2026-11-27 06:00` → `2026-11-27 12:08` (87,870 promos / 93,663 item links) |

**Total downloaded & parsed:** **2,426 XML files** (**2226.2 MB** uncompressed) across 5 active chains.

**Sampled `PriceFull` stores per chain (3 stores/chain; first store used for single-store A3):**

| Chain | Single-Store A3 Baseline | All 3 Sampled `PriceFull` Files |
| --- | --- | --- |
| `SHUFERSAL` | `1` (`PriceFull7290027600007-001-001-20261127-040048.xml`) | `1` (`PriceFull7290027600007-001-001-20261127-040048.xml`, 6,507 items), `2` (`PriceFull7290027600007-001-002-20261127-040048.xml`, 7,459 items), `3` (`PriceFull7290027600007-001-003-20261127-040048.xml`, 6,219 items) |
| `RAMI_LEVY` | `24` (`PriceFull7290058140886-001-024-20261127-121500.xml`) | `24` (`PriceFull7290058140886-001-024-20261127-121500.xml`, 14,631 items), `1` (`PriceFull7290058140886-001-001-20261127-121500.xml`, 12,931 items), `3` (`PriceFull7290058140886-001-003-20261127-120017.xml`, 7,625 items) |
| `YOHANANOF` | `26` (`PriceFull7290803800003-000-026-20261127-004056.xml`) | `26` (`PriceFull7290803800003-000-026-20261127-004056.xml`, 12,001 items), `1` (`PriceFull7290803800003-000-001-20261127-004056.xml`, 10,744 items), `4` (`PriceFull7290803800003-000-004-20261127-004056.xml`, 11,117 items) |
| `OSHER_AD` | `18` (`PriceFull7290103152017-001-018-20261127-110501.xml`) | `18` (`PriceFull7290103152017-001-018-20261127-110501.xml`, 6,308 items), `22` (`PriceFull7290103152017-001-022-20261127-110502.xml`, 5,801 items), `3` (`PriceFull7290103152017-001-003-20261127-110502.xml`, 6,516 items) |
| `VICTORY_NEW_SOURCE` | `2` (`PriceFull7290696200003-001-002-20261127-050149.xml`) | `2` (`PriceFull7290696200003-001-002-20261127-050149.xml`, 8,927 items), `3` (`PriceFull7290696200003-001-003-20261127-050117.xml`, 8,421 items), `5` (`PriceFull7290696200003-001-005-20261127-050103.xml`, 8,041 items) |

## 2. Errors, Blocks, Malformed Files & Discrepancies vs. `SPEC.md`
### 2.1 Scraper / Download / XML Parse Errors
| Chain | Log / File | Category | Exact Observed Error |
| --- | --- | --- | --- |
| `VICTORY` | `VICTORY.listing.txt` | Scraper runtime exception | multiprocessing.pool.RemoteTraceback: / ValueError: class_names VICTORY not found |
| `VICTORY` | `VICTORY.listing2.txt` | Scraper runtime exception | multiprocessing.pool.RemoteTraceback: / ValueError: class_names VICTORY not found |
| `VICTORY` | `VICTORY.stores.txt` | Scraper runtime exception | multiprocessing.pool.RemoteTraceback: / ValueError: class_names VICTORY not found |

Full verbatim traceback from `VICTORY` (`samples/_download_log/console/VICTORY.stores.txt`):

```text
Exception in thread Thread-1 (_run):
multiprocessing.pool.RemoteTraceback: 
"""
Traceback (most recent call last):
  File "/usr/lib/python3.12/multiprocessing/pool.py", line 125, in worker
    result = (True, func(*args, **kwds))
                    ^^^^^^^^^^^^^^^^^^^
  File "/usr/lib/python3.12/multiprocessing/pool.py", line 51, in starmapstar
    return list(itertools.starmap(args[0], args[1]))
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "<repo>/.venv/lib/python3.12/site-packages/il_supermarket_scarper/scrapper_runner.py", line 185, in scrape_one_wrap
    return loop.run_until_complete(_scrape_one(chain_scrapper_class, **kwargs))
           ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "/usr/lib/python3.12/asyncio/base_events.py", line 687, in run_until_complete
    return future.result()
           ^^^^^^^^^^^^^^^
  File "<repo>/.venv/lib/python3.12/site-packages/il_supermarket_scarper/scrapper_runner.py", line 90, in _scrape_one
    chain_scrapper_constractor = ScraperFactory.get(chain_scrapper_class)
                                 ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  File "<repo>/.venv/lib/python3.12/site-packages/il_supermarket_scarper/scrappers_factory.py", line 122, in get
    raise ValueError(f"class_names {class_name} not found")
ValueError: class_names VICTORY not found
"""

The above exception was the direct cause of the following exception:

Traceback (most recent call last):
  File "/usr/lib/python3.12/threading.py", line 1073, in _bootstrap_inner
    self.run()
  File "/usr/lib/python3.12/threading.py", line 1010, in run
    self._target(*self._args, **self._kwargs)
  File "<repo>/.venv/lib/python3.12/site-packages/il_supermarket_scarper/main.py", line 149, in _run
    self.runner.run(
  File "<repo>/.venv/lib/python3.12/site-packages/il_supermarket_scarper/scrapper_runner.py", line 304, in run
    result = async_result.get() if async_result.ready() else []
             ^^^^^^^^^^^^^^^^^^
  File "/usr/lib/python3.12/multiprocessing/pool.py", line 774, in get
    raise self._value
ValueError: class_names VICTORY not found
```

- **`VICTORY` primary scraper failure (expected fallback triggered):** In `il-supermarket-scraper` `1.1.2`, `VICTORY` is listed in `DeprecatedScrapers` (`scrappers_factory.py:56`), so `ScraperFactory.get('VICTORY')` raises `ValueError: class_names VICTORY not found` and yields 0 files. Falling back to `VICTORY_NEW_SOURCE` (`https://laibcatalog.co.il`) succeeded with **0 download or parse errors**.
- **Malformed XML check across all 2,426 downloaded files:** **0** decode failures and **0** `lxml` `recover=True` warnings/errors.

### 2.2 Real-Data Discrepancies Against `SPEC.md` (Section 0 Mandatory Report)
Per Section 0 (*"If a real file contradicts this specification: stop, report the exact discrepancy, and do not guess"*), the real XML files in `samples/` reveal **7 concrete discrepancies** against assumptions or field names in `SPEC.md`:

1. **`<PriceUpdateTime>` vs. `PriceUpdateDate` (SPEC Section 2 A1, Section 4):** Across all **842** downloaded `PriceFull` and `Price` files from all 5 active chains, `<PriceUpdateDate>` appears **0 times**. Every chain uses **`<PriceUpdateTime>`** (ISO-like `YYYY-MM-DDTHH:MM:SS` or `.000`), alongside an additional `<LastSaleDateTime>` tag.
2. **`<ManufactureName>` spelling (SPEC Section 4 `products.manufacturer`):** All 5 chains spell the XML tags **`<ManufactureName>`**, **`<ManufactureCountry>`**, and **`<ManufactureItemDescription>`** (no second `r`).
3. **`Stores` XML root tag, tag casing, and numeric `<City>` codes (SPEC Section 4 & A9):**
   - Root tag is `<Chain>` in `SHUFERSAL` vs. `<Root>` in the other 4 chains.
   - Sub-chain / postal tags are `<SubChainID>` and `<ZIPCode>` in 4 chains vs. **`<SubChainId>`** and **`<ZipCode>`** in `VICTORY_NEW_SOURCE`.
   - `<City>` contains **numeric Israeli CBS locality codes** (e.g., `3000` for Jerusalem, `6400` for Herzliya) in `SHUFERSAL`, `RAMI_LEVY`, and `OSHER_AD`, literal `'0'` in `YOHANANOF`, and Hebrew city names only in `VICTORY_NEW_SOURCE`. Also `VICTORY_NEW_SOURCE`'s `Stores` header reports `<LastUpdateDate>2026-06-17</LastUpdateDate>`.
4. **Two distinct `PromoFull` / `Promo` XML schemas in active listings (SPEC Section 4 `store_promo_flags`):**
   - **Current schema** (all 5 chains' 2026 `Promo`/`PromoFull` files): `<PromotionID>`, `<PromotionDescription>`, `<PromotionUpdateTime>`, `<PromotionStartDateTime>`, `<PromotionEndDateTime>`, `<ClubID>`, with item barcodes nested at `Promotion/Groups/Group/PromotionItems/PromotionItem/ItemCode`.
   - **Legacy schema** (still served on FTP for `RAMI_LEVY` branch `039` lowercase `promo*` files and 4 stale 2024–2025 `YOHANANOF` `PromoFull0000000000000*` files): `<PromotionId>`, `<PromotionUpdateDate>`, `<PromotionEndDate>` + `<PromotionEndHour>`, `<Clubs>/<ClubId>`, and items at `Promotion/PromotionItems/Item/ItemCode`.
5. **10- and 11-digit leading-zero-stripped barcodes (SPEC Section 5.2 & A2):** SPEC 5.2 pads only 12-digit UPC-A codes and excludes 10–11 digit codes. In all 5 chains, imported UPC-A / EAN-13 codes starting with `00` or `000` had leading zeros stripped to **10 or 11 digits** (e.g., `11182700954` → `0011182700954`); **99.5%–100%** of 10–12 digit non-weighted codes pass the EAN-13 check digit when left-padded via `zfill(13)`.
6. **`<UnitQty>` is `'לא ידוע'` on major portions of `OSHER_AD` and `RAMI_LEVY` (SPEC Section 5.3 & A4):** In `OSHER_AD` (48.9% of non-weighted rows: 8,363/17,085) and `RAMI_LEVY` (7.5% of non-weighted rows: 2,537/33,827, including nearly all litre beverages), `<UnitQty>` is `'לא ידוע'` while `<Quantity>` holds the true amount and `<UnitOfMeasure>` identifies the unit family (`100 מ"ל`, `ליטר`, `ק"ג`, `100 גרם`). Also in `OSHER_AD`, 2,690 unit-priced items (`UnitQty='יחידות'`) have `<Quantity>0.00</Quantity>`.
7. **`VICTORY_NEW_SOURCE` hourly `Price` files are full-catalog dumps, not deltas (SPEC Section 5.1 & A6):** Every hourly `Price7290696200003-...` file contains ~8,000–9,000 items (~6.8 MB XML) — the entire branch catalog rather than only changed prices.

## 3. Observed XML Schemas & Exact Field Names
### `PriceFull` & `Price` XML Tags
| Chain | Root Tag (files) | Header Tags | Record Tag | Item Child Tags (exact spelling) |
| --- | --- | --- | --- | --- |
| `SHUFERSAL` | `Root` (420) | `ChainID`, `SubChainID`, `StoreID`, `BikoretNo` | `Item` | `PriceUpdateTime`, `ItemCode`, `LastSaleDateTime`, `ItemType`, `ItemName`, `ManufactureName`, `ManufactureCountry`, `ManufactureItemDescription`, `UnitQty`, `Quantity`, `UnitOfMeasure`, `bIsWeighted`, `QtyInPackage`, `ItemPrice`, `UnitOfMeasurePrice`, `AllowDiscount`, `ItemStatus` |
| `RAMI_LEVY` | `Root` (62) | `ChainID`, `SubChainID`, `StoreID`, `BikoretNo` | `Item` | `PriceUpdateTime`, `ItemCode`, `LastSaleDateTime`, `ItemType`, `ItemName`, `ManufactureName`, `ManufactureCountry`, `ManufactureItemDescription`, `UnitQty`, `Quantity`, `UnitOfMeasure`, `bIsWeighted`, `QtyInPackage`, `ItemPrice`, `UnitOfMeasurePrice`, `AllowDiscount`, `ItemStatus` |
| `YOHANANOF` | `Root` (239) | `ChainID`, `SubChainID`, `StoreID`, `BikoretNo` | `Item` | `PriceUpdateTime`, `ItemCode`, `LastSaleDateTime`, `ItemType`, `ItemName`, `ManufactureName`, `ManufactureCountry`, `ManufactureItemDescription`, `UnitQty`, `Quantity`, `UnitOfMeasure`, `bIsWeighted`, `QtyInPackage`, `ItemPrice`, `UnitOfMeasurePrice`, `AllowDiscount`, `ItemStatus` |
| `OSHER_AD` | `Root` (57) | `ChainID`, `SubChainID`, `StoreID`, `BikoretNo` | `Item` | `PriceUpdateTime`, `ItemCode`, `LastSaleDateTime`, `ItemType`, `ItemName`, `ManufactureName`, `ManufactureCountry`, `ManufactureItemDescription`, `UnitQty`, `Quantity`, `UnitOfMeasure`, `bIsWeighted`, `QtyInPackage`, `ItemPrice`, `UnitOfMeasurePrice`, `AllowDiscount`, `ItemStatus` |
| `VICTORY_NEW_SOURCE` | `Root` (64) | `ChainID`, `SubChainID`, `StoreID`, `BikoretNo` | `Item` | `PriceUpdateTime`, `ItemCode`, `LastSaleDateTime`, `ItemType`, `ItemName`, `ManufactureName`, `ManufactureCountry`, `ManufactureItemDescription`, `UnitQty`, `Quantity`, `UnitOfMeasure`, `bIsWeighted`, `QtyInPackage`, `ItemPrice`, `UnitOfMeasurePrice`, `AllowDiscount`, `ItemStatus` |

### `PromoFull` & `Promo` XML Tags
| Chain | Promos Parsed | Promo Item Links | Item Path(s) | Promotion Child Tags | Top `<ClubID>` / `<ClubId>` Values |
| --- | --- | --- | --- | --- | --- |
| `SHUFERSAL` | 66,126 | 442,690 | `Promotion/Groups/Group/PromotionItems/PromotionItem` (442,690) | `AdditionalIsCoupon`, `AdditionalRestrictions`, `AllowMultipleDiscounts`, `ClubID`, `Groups`, `IsGiftItem`, `MinNoOfItemOffered`, `PromotionDays`, `PromotionDescription`, `PromotionEndDateTime`, `PromotionEndHour`, `PromotionID`, `PromotionStartDateTime`, `PromotionStartHour`, `PromotionUpdateTime`, `RedemptionLimit`, `Remarks` | `0 - כלל הלקוחות`:65,987, `2 - מועדון אשראי של הקמעונאי`:139 |
| `RAMI_LEVY` | 132,090 | 685,244 | `Promotion/Groups/Group/PromotionItems/PromotionItem` (682,755), `Promotion/PromotionItems/Item` (2,489) | `AdditionalIsCoupon`, `AdditionalRestrictions`, `AllowMultipleDiscounts`, `ClubID`, `DiscountRate`, `DiscountType`, `DiscountedPrice`, `DiscountedPricePerMida`, `Groups`, `IsGiftItem`, `MAXQTY`, `MinNoOfItemOfered`, `MinNoOfItemOffered`, `MinQty`, `PromotionDays`, `PromotionDescription`, `PromotionEndDate`, `PromotionEndDateTime`, `PromotionEndHour`, `PromotionID`, `PromotionId`, `PromotionItems`, `PromotionStartDate`, `PromotionStartDateTime`, `PromotionStartHour`, `PromotionUpdateDate`, `PromotionUpdateTime`, `RedemptionLimit`, `Remarks`, `RewardType` | `0`:131,572, `((2=מועדון לקוחות אשראי))&(3=תווי זיכוי מימוש\|3=עיגול אגורות\|3=מולטיפס תו רמי לוי)`:270, `(1=מועדון חברתי\|1=מועדון שיווק   השקמה\|1=מועדון לקוחות אשראי\|1=מועדון נטען\|1=לקוחות ארנק)`:94, `(1=מועדון שיווק   השקמה\|1=מועדון חברתי)`:47 |
| `YOHANANOF` | 122,486 | 409,042 | `Promotion/PromotionItems/Item` (24,801), `Promotion/Groups/Group/PromotionItems/PromotionItem` (384,241) | `AdditionalIsCoupon`, `AdditionalRestrictions`, `AllowMultipleDiscounts`, `ClubID`, `Clubs`, `DiscountRate`, `DiscountType`, `DiscountedPrice`, `DiscountedPricePerMida`, `Groups`, `IsGiftItem`, `IsWeightedPromo`, `MaxQty`, `MinNoOfItemOfered`, `MinNoOfItemOffered`, `MinPurchaseAmnt`, `MinQty`, `PromotionDays`, `PromotionDescription`, `PromotionEndDate`, `PromotionEndDateTime`, `PromotionEndHour`, `PromotionID`, `PromotionId`, `PromotionItems`, `PromotionStartDate`, `PromotionStartDateTime`, `PromotionStartHour`, `PromotionUpdateDate`, `PromotionUpdateTime`, `RedemptionLimit`, `Remarks`, `RewardType`, `WeightUnit` | `0 - כלל הלקוחות`:116,457, `0`:4,576, `1 - מועדון עובדים`:1,246, `5`:207 |
| `OSHER_AD` | 43,742 | 162,730 | `Promotion/Groups/Group/PromotionItems/PromotionItem` (162,730) | `AdditionalIsCoupon`, `AdditionalRestrictions`, `AllowMultipleDiscounts`, `ClubID`, `Groups`, `IsGiftItem`, `MinNoOfItemOffered`, `PromotionDays`, `PromotionDescription`, `PromotionEndDateTime`, `PromotionEndHour`, `PromotionID`, `PromotionStartDateTime`, `PromotionStartHour`, `PromotionUpdateTime`, `RedemptionLimit`, `Remarks` | `0`:43,742 |
| `VICTORY_NEW_SOURCE` | 325,771 | 343,262 | `Promotion/Groups/Group/PromotionItems/PromotionItem` (343,262) | `AdditionalIsCoupon`, `AdditionalRestrictions`, `AllowMultipleDiscounts`, `ClubID`, `Groups`, `IsGiftItem`, `MinNoOfItemOffered`, `PromotionDays`, `PromotionDescription`, `PromotionEndDateTime`, `PromotionEndHour`, `PromotionID`, `PromotionStartDateTime`, `PromotionStartHour`, `PromotionUpdateTime`, `RedemptionLimit`, `Remarks` | `0`:312,593, `2`:13,178 |

## A1. Does `PriceUpdateDate` (`<PriceUpdateTime>`) Reflect Actual Price Changes?
**Observed field name:** `<PriceUpdateTime>` (`<PriceUpdateDate>` is absent in all 5 chains; `<LastSaleDateTime>` is also present on every `<Item>`).

### Distribution Across Sampled `PriceFull` Files (3 Stores per Chain)
| Chain | Store | File Timestamp | Items | Min → Max `<PriceUpdateTime>` | ≤1d | 1–30d | 30–365d | >365d | Distinct Values (Modal Value) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `SHUFERSAL` | `1` | `2026-11-27 04:00` | 6,507 | `2014-05-07` → `2026-11-26 11:43` | 0.1% | 2.5% | 30.8% | 66.5% | 1,071 (`2024-12-22T14:18:00` ×230, 3.5%) |
| `SHUFERSAL` | `2` | `2026-11-27 04:00` | 7,459 | `2014-10-28` → `2026-11-24 09:27` | 0.0% | 2.3% | 30.6% | 67.0% | 1,126 (`2024-12-31T11:12:00` ×245, 3.3%) |
| `SHUFERSAL` | `3` | `2026-11-27 04:00` | 6,219 | `2014-10-29` → `2026-11-24 07:15` | 0.0% | 2.1% | 30.3% | 67.6% | 1,003 (`2024-12-31T20:01:00` ×291, 4.7%) |
| `RAMI_LEVY` | `24` | `2026-11-27 12:15` | 14,631 | `2014-01-25` → `2026-11-27 11:19` | 0.2% | 4.0% | 46.9% | 48.9% | 11,284 (`2026-11-24T21:43:10.000` ×5, 0.0%) |
| `RAMI_LEVY` | `1` | `2026-11-27 12:15` | 12,931 | `2013-09-30` → `2026-11-27 07:09` | 0.0% | 4.6% | 46.8% | 48.6% | 8,924 (`2026-10-07T14:13:53.000` ×48, 0.4%) |
| `RAMI_LEVY` | `3` | `2026-11-27 12:00` | 7,625 | `2017-11-26` → `2026-11-27 11:31` | 0.0% | 5.7% | 93.8% | 0.5% | 2,265 (`2026-11-10T07:47:58.000` ×35, 0.5%) |
| `YOHANANOF` | `26` | `2026-11-27 00:40` | 12,001 | `2025-10-10` → `2026-11-26 13:58` | 0.1% | 6.0% | 34.8% | 59.2% | 786 (`2025-10-27T19:42:00` ×4,926, 41.0%) |
| `YOHANANOF` | `1` | `2026-11-27 00:40` | 10,744 | `2025-10-19` → `2026-11-25 16:25` | 0.0% | 5.9% | 61.5% | 32.6% | 952 (`2026-02-08T12:22:00` ×2,139, 19.9%) |
| `YOHANANOF` | `4` | `2026-11-27 00:40` | 11,117 | `2025-06-03` → `2026-11-26 15:39` | 0.0% | 6.3% | 41.1% | 52.6% | 1,249 (`2025-06-03T21:42:00` ×2,083, 18.7%) |
| `OSHER_AD` | `18` | `2026-11-27 11:05` | 6,308 | `2025-10-21` → `2026-11-25 14:58` | 0.0% | 4.2% | 28.2% | 67.6% | 1,247 (`2025-10-21T19:09:58.000` ×45, 0.7%) |
| `OSHER_AD` | `22` | `2026-11-27 11:05` | 5,801 | `2015-01-01` → `2026-11-25 10:31` | 0.0% | 3.8% | 26.4% | 69.8% | 2,765 (`2015-01-01T00:00:00.000` ×148, 2.6%) |
| `OSHER_AD` | `3` | `2026-11-27 11:05` | 6,516 | `2015-01-01` → `2026-11-25 13:02` | 0.0% | 4.1% | 28.2% | 67.8% | 3,086 (`2015-01-01T00:00:00.000` ×169, 2.6%) |
| `VICTORY_NEW_SOURCE` | `2` | `2026-11-27 05:01` | 8,927 | `2013-11-17` → `2026-11-26 14:28` | 0.0% | 4.6% | 23.2% | 72.2% | 1,918 (`2025-05-13T06:14:12.000` ×100, 1.1%) |
| `VICTORY_NEW_SOURCE` | `3` | `2026-11-27 05:01` | 8,421 | `2013-11-17` → `2026-11-25 15:28` | 0.0% | 5.0% | 24.8% | 70.2% | 1,681 (`2024-12-30T09:20:35.000` ×97, 1.2%) |
| `VICTORY_NEW_SOURCE` | `5` | `2026-11-27 05:01` | 8,041 | `2012-12-05` → `2026-11-26 13:56` | 0.0% | 2.0% | 23.3% | 74.6% | 1,744 (`2024-12-23T08:50:25.000` ×112, 1.4%) |

### Cross-Check: `Price` Files vs. `PriceFull` of the Same Store
Comparing items in `Price` files of the 3 sampled stores against the same store's `PriceFull` (note: for `SHUFERSAL`, `YOHANANOF`, and `VICTORY_NEW_SOURCE`, `PriceFull` is published early in the morning so all same-day `Price` files are newer; for `RAMI_LEVY` and `OSHER_AD`, `PriceFull` is regenerated mid-day so we compare both earlier and later `Price` files of the same day against `PriceFull`):

| Chain | Same-Day `Price` Files (3 Stores) | Total Item Rows | Matched in `PriceFull` | `ItemPrice` Differs from `PriceFull` | `PriceUpdateTime` > `PriceFull` ts (on newer deltas) | Newer `PriceUpdateTime` Yet **Identical** `ItemPrice` |
| --- | --- | --- | --- | --- | --- | --- |
| `SHUFERSAL` | 3 | 33 | 33 | 2 (6.1%) | 2 (6.1%) | 0 (0.0%) |
| `RAMI_LEVY` | 19 | 14,154 | 14,154 | 6 (0.0%) | 0 (0.0%) | 0 (0.0%) |
| `YOHANANOF` | 16 | 47 | 42 | 32 (76.2%) | 42 (89.4%) | 10 (23.8%) |
| `OSHER_AD` | 11 | 588 | 588 | 12 (2.0%) | 0 (0.0%) | 0 (0.0%) |
| `VICTORY_NEW_SOURCE` | 21 | 178,367 | 177,723 | 11 (0.0%) | 11 (0.0%) | 0 (0.0%) |

**Verdict on A1 — PARTIALLY TRUE (historical distribution is real, NOT a bulk nightly touch), but UNSAFE for business freshness logic (keep SPEC fallback):**
- Unlike portals that overwrite every row's date daily, `<PriceUpdateTime>` spans **2012–2026** across 786–11,284 distinct timestamps per store (`≤1d` is **0.0%–0.2%** across all 15 sampled stores; `>365d` is **32.6%–74.6%** in 14 of 15 stores, and 0.5% with 93.8% in `30–365d` in Rami Levy store `3`).
- **However**, `<PriceUpdateTime>` also updates when non-price item metadata changes in the chain's ERP (e.g., in `YOHANANOF`, 10 of 42 matched delta items — **23.8%** — carry a `<PriceUpdateTime>` newer than `PriceFull` even though `<ItemPrice>` is unchanged), and in `VICTORY_NEW_SOURCE` every hourly `Price` file re-emits all ~8,950 items. Therefore, per SPEC Section 2 A1 fallback and Section 4, **`last_seen_at` must remain the sole freshness source of truth**, and `<PriceUpdateTime>` (mapped to `price_updated_at`) should remain informational only.

## A2. Are Barcodes Standard EAN-13?
Evaluated across all rows of the **3 sampled `PriceFull` files per chain**:

| Chain | Rows (3 Stores) | Length Distribution | Non-Digit | Leading `0` | 13-Digit Valid EAN-13 | 13-Digit `729*` | `<ItemType>` | `<bIsWeighted>` | Kept (SPEC 5.2) | Kept (10–12→13 Calibrated) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `SHUFERSAL` | 20,185 | 8:204, 10:3, 11:218, 12:177, 13:19,583 | 0 | 0 | 19,571/19,583 (99.9%) | 83.6% | `1`:20,173, `0`:12 | `0`:18,711, `1`:1,474 | 18,490 (91.6%) | 18,711 (92.7%) [+221] |
| `RAMI_LEVY` | 35,187 | 8:341, 10:13, 11:447, 12:470, 13:33,916 | 0 | 0 | 33,452/33,916 (98.6%) | 81.7% | `1`:35,187 | `0`:33,827, `1`:1,360 | 33,367 (94.8%) | 33,824 (96.1%) [+457] |
| `YOHANANOF` | 33,862 | 1:3, 2:9, 3:211, 4:12, 5:249, 6:1,012, 7:149, 8:310, 9:3, 10:8, 11:408, 12:576, 13:30,912 | 0 | 0 | 30,900/30,912 (100.0%) | 80.3% | `1`:32,195, `0`:1,667 | `0`:31,473, `1`:2,389 | 30,869 (91.2%) | 31,283 (92.4%) [+414] |
| `OSHER_AD` | 18,625 | 8:108, 10:1, 11:453, 12:1,251, 13:16,812 | 0 | 0 | 16,804/16,812 (100.0%) | 89.2% | `1`:18,625 | `0`:17,085, `1`:1,540 | 16,631 (89.3%) | 17,085 (91.7%) [+454] |
| `VICTORY_NEW_SOURCE` | 25,389 | 2:2, 3:14, 4:319, 5:52, 6:172, 7:555, 8:312, 10:3, 11:261, 12:612, 13:23,087 | 0 | 0 | 23,078/23,087 (100.0%) | 80.9% | `1`:23,087, `0`:2,302 | `0`:24,272, `1`:1,117 | 23,885 (94.1%) | 24,143 (95.1%) [+258] |

- **`SHUFERSAL`:** non-weighted 10–12 digit codes passing `zfill(13)` EAN-13 check: **390/390** (100.0%), of which **221/221** are 10–11 digits (examples: `10900302814`→`0010900302814`, `11182700954`→`0011182700954`, `11210000032`→`0011210000032`, `11210000094`→`0011210000094`); non-weighted `<8`-digit internal PLUs: none.
- **`RAMI_LEVY`:** non-weighted 10–12 digit codes passing `zfill(13)` EAN-13 check: **924/927** (99.7%), of which **460/460** are 10–11 digits (examples: `50000578436`→`0050000578436`, `11120272130`→`0011120272130`, `34000470563`→`0034000470563`, `82184090473`→`0082184090473`); non-weighted `<8`-digit internal PLUs: none.
- **`YOHANANOF`:** non-weighted 10–12 digit codes passing `zfill(13)` EAN-13 check: **985/987** (99.8%), of which **415/416** are 10–11 digits (examples: `11120272413`→`0011120272413`, `11120274707`→`0011120274707`, `11120279931`→`0011120279931`, `11210000094`→`0011210000094`); non-weighted `<8`-digit internal PLUs: `101114`, `105307`, `14098`, `14265`, `14364`.
- **`OSHER_AD`:** non-weighted 10–12 digit codes passing `zfill(13)` EAN-13 check: **1,705/1,705** (100.0%), of which **454/454** are 10–11 digits (examples: `96619420100`→`0096619420100`, `96619365395`→`0096619365395`, `64144090051`→`0064144090051`, `43427003278`→`0043427003278`); non-weighted `<8`-digit internal PLUs: none.
- **`VICTORY_NEW_SOURCE`:** non-weighted 10–12 digit codes passing `zfill(13)` EAN-13 check: **870/876** (99.3%), of which **261/264** are 10–11 digits (examples: `9800800056`→`0009800800056`, `10900885515`→`0010900885515`, `11120272130`→`0011120272130`, `16000185517`→`0016000185517`); non-weighted `<8`-digit internal PLUs: `14`, `142`, `196`, `319`, `321`.

**Verdict on A2 — FALSE (not purely EAN-13; update SPEC 5.2 normalization rule):**
1. **Zero non-digit codes** (`0` across all 133,248 rows), and **98.6%–100.0%** of 13-digit codes have a valid EAN-13 check digit.
2. **Leading zeros are stripped across ALL chains** (`leading 0 = 0` in almost every chain!), turning 13-digit EAN/UPC codes starting with `0` into 12-digit codes AND codes starting with `00`/`000` into **11- or 10-digit codes** (221 rows in Shufersal, 460 in Rami Levy, 415 in Yohananof, **454 in Osher Ad**, 261 in Victory).
3. **`<ItemType>` vs `<bIsWeighted>` inconsistency:** `SHUFERSAL`, `RAMI_LEVY`, and `OSHER_AD` use `ItemType=1` for standard items, whereas `YOHANANOF` and `VICTORY_NEW_SOURCE` also have hundreds/thousands of items with `ItemType=0` (internal PLUs and weighted items, plus some barcoded items in Yohananof). Filtering weighted items by **`bIsWeighted == '1'`** AND requiring valid 8-digit EAN-8 or 10–13-digit EAN-13 (via `zfill(13)` + check-digit validation on 10–12 digit codes) cleanly rejects internal PLUs (`<8` digits) while rescuing 10–11 digit imports.

## A3. Cross-Chain Barcode Overlap (Target: ≥40% in ≥3 of 4 Chains)
> [!IMPORTANT]
> **Single-store basis statement (required by task instructions):** Section A3.1 below is computed using **one `PriceFull` file per chain — a single store per chain** (`SHUFERSAL` store `1`, `RAMI_LEVY` store `24`, `YOHANANOF` store `26`, `OSHER_AD` store `18`, `VICTORY_NEW_SOURCE` store `2`). Because individual branches carry different assortment sizes (5,800–14,600 items), Section A3.2 also reports the **union of the 3 sampled stores per chain** (per SPEC Section 2 A3).

### A3.1 Single Store per Chain (1 `PriceFull` per Chain)
| Chain | Unique Barcodes (SPEC 5.2) | Unique Barcodes (Calibrated 10–12→13) | Recovered Imports |
| --- | --- | --- | --- |
| `SHUFERSAL` | 5,920 | 5,996 | +76 |
| `RAMI_LEVY` | 13,752 | 13,911 | +159 |
| `YOHANANOF` | 10,836 | 10,996 | +160 |
| `OSHER_AD` | 5,627 | 5,784 | +157 |
| `VICTORY_NEW_SOURCE` | 8,394 | 8,487 | +93 |

**Pairwise overlap** (cell = shared barcodes and % of **row** chain's barcodes present in column chain, calibrated normalization):

| Row \ Col | `SHUFERSAL` | `RAMI_LEVY` | `YOHANANOF` | `OSHER_AD` | `VICTORY_NEW_SOURCE` |
| --- | --- | --- | --- | --- | --- |
| `SHUFERSAL` | — | 3,029 (50.5%) | 3,059 (51.0%) | 1,365 (22.8%) | 2,860 (47.7%) |
| `RAMI_LEVY` | 3,029 (21.8%) | — | 6,517 (46.8%) | 2,740 (19.7%) | 5,243 (37.7%) |
| `YOHANANOF` | 3,059 (27.8%) | 6,517 (59.3%) | — | 2,576 (23.4%) | 5,341 (48.6%) |
| `OSHER_AD` | 1,365 (23.6%) | 2,740 (47.4%) | 2,576 (44.5%) | — | 2,275 (39.3%) |
| `VICTORY_NEW_SOURCE` | 2,860 (33.7%) | 5,243 (61.8%) | 5,341 (62.9%) | 2,275 (26.8%) | — |

- **Across all 5 chains combined:** union = **25,497** barcodes (SPEC 5.2: 25,106); present in **≥3 of 5 chains**: **5,800 (22.7%)** (SPEC 5.2: 22.8%); present in **all 5 chains**: **1,092 (4.3%)**.

**All 4-chain and 3-chain combinations** (`in ≥3 chains` = in at least 3 of 4 chains for k=4, or in all 3 chains for k=3):

| k | Chain Combination | Union (Calib.) | In ≥3 Chains (% of Union, Calib.) | In ≥3 Chains (SPEC 5.2) | In ≥2 Chains (% of Union) | Per-Chain Coverage of `≥3` Set |
| --- | --- | --- | --- | --- | --- | --- |
| 4 | `SHUFERSAL` + `RAMI_LEVY` + `YOHANANOF` + `VICTORY_NEW_SOURCE` | 22,937 | **5,200 (22.7%)** | 5,137 (22.7%) | 9,055 (39.5%) | SHUFERSAL:51%, RAMI_LEVY:35%, YOHANANOF:46%, VICTORY_NEW_SOURCE:56% |
| 4 | `RAMI_LEVY` + `YOHANANOF` + `OSHER_AD` + `VICTORY_NEW_SOURCE` | 23,215 | **5,055 (21.8%)** | 4,996 (21.9%) | 9,071 (39.1%) | RAMI_LEVY:35%, YOHANANOF:44%, OSHER_AD:44%, VICTORY_NEW_SOURCE:55% |
| 4 | `SHUFERSAL` + `YOHANANOF` + `OSHER_AD` + `VICTORY_NEW_SOURCE` | 19,541 | **3,502 (17.9%)** | 3,455 (18.0%) | 7,094 (36.3%) | SHUFERSAL:44%, YOHANANOF:31%, OSHER_AD:37%, VICTORY_NEW_SOURCE:40% |
| 4 | `SHUFERSAL` + `RAMI_LEVY` + `YOHANANOF` + `OSHER_AD` | 23,580 | **3,805 (16.1%)** | 3,756 (16.2%) | 8,115 (34.4%) | SHUFERSAL:46%, RAMI_LEVY:27%, YOHANANOF:34%, OSHER_AD:41% |
| 4 | `SHUFERSAL` + `RAMI_LEVY` + `OSHER_AD` + `VICTORY_NEW_SOURCE` | 22,374 | **3,416 (15.3%)** | 3,374 (15.3%) | 7,242 (32.4%) | SHUFERSAL:42%, RAMI_LEVY:24%, OSHER_AD:38%, VICTORY_NEW_SOURCE:39% |
| 3 | `RAMI_LEVY` + `YOHANANOF` + `VICTORY_NEW_SOURCE` | 20,629 | **4,336 (21.0%)** | 4,286 (21.0%) | 8,429 (40.9%) | RAMI_LEVY:31%, YOHANANOF:39%, VICTORY_NEW_SOURCE:51% |
| 3 | `SHUFERSAL` + `YOHANANOF` + `VICTORY_NEW_SOURCE` | 16,680 | **2,461 (14.8%)** | 2,424 (14.7%) | 6,338 (38.0%) | SHUFERSAL:41%, YOHANANOF:22%, VICTORY_NEW_SOURCE:29% |
| 3 | `SHUFERSAL` + `RAMI_LEVY` + `YOHANANOF` | 20,911 | **2,613 (12.5%)** | 2,576 (12.5%) | 7,379 (35.3%) | SHUFERSAL:44%, RAMI_LEVY:19%, YOHANANOF:24% |
| 3 | `SHUFERSAL` + `RAMI_LEVY` + `VICTORY_NEW_SOURCE` | 19,646 | **2,384 (12.1%)** | 2,352 (12.1%) | 6,364 (32.4%) | SHUFERSAL:40%, RAMI_LEVY:17%, VICTORY_NEW_SOURCE:28% |
| 3 | `YOHANANOF` + `OSHER_AD` + `VICTORY_NEW_SOURCE` | 17,050 | **1,975 (11.6%)** | 1,956 (11.7%) | 6,242 (36.6%) | YOHANANOF:18%, OSHER_AD:34%, VICTORY_NEW_SOURCE:23% |
| 3 | `RAMI_LEVY` + `YOHANANOF` + `OSHER_AD` | 21,098 | **2,240 (10.6%)** | 2,221 (10.7%) | 7,353 (34.9%) | RAMI_LEVY:16%, YOHANANOF:20%, OSHER_AD:39% |
| 3 | `RAMI_LEVY` + `OSHER_AD` + `VICTORY_NEW_SOURCE` | 19,939 | **2,015 (10.1%)** | 1,999 (10.2%) | 6,228 (31.2%) | RAMI_LEVY:14%, OSHER_AD:35%, VICTORY_NEW_SOURCE:24% |
| 3 | `SHUFERSAL` + `OSHER_AD` + `VICTORY_NEW_SOURCE` | 14,960 | **1,193 (8.0%)** | 1,182 (8.0%) | 4,114 (27.5%) | SHUFERSAL:20%, OSHER_AD:21%, VICTORY_NEW_SOURCE:14% |
| 3 | `SHUFERSAL` + `YOHANANOF` + `OSHER_AD` | 17,027 | **1,251 (7.3%)** | 1,238 (7.4%) | 4,498 (26.4%) | SHUFERSAL:21%, YOHANANOF:11%, OSHER_AD:22% |
| 3 | `SHUFERSAL` + `RAMI_LEVY` + `OSHER_AD` | 19,819 | **1,262 (6.4%)** | 1,249 (6.4%) | 4,610 (23.3%) | SHUFERSAL:21%, RAMI_LEVY:9%, OSHER_AD:22% |

### A3.2 Union of 3 Sampled Stores per Chain
| Chain | Unique Barcodes (SPEC 5.2) | Unique Barcodes (Calibrated 10–12→13) | Recovered Imports |
| --- | --- | --- | --- |
| `SHUFERSAL` | 7,493 | 7,582 | +89 |
| `RAMI_LEVY` | 15,269 | 15,520 | +251 |
| `YOHANANOF` | 11,834 | 12,006 | +172 |
| `OSHER_AD` | 6,778 | 6,973 | +195 |
| `VICTORY_NEW_SOURCE` | 10,356 | 10,478 | +122 |

**Pairwise overlap** (cell = shared barcodes and % of **row** chain's barcodes present in column chain, calibrated normalization):

| Row \ Col | `SHUFERSAL` | `RAMI_LEVY` | `YOHANANOF` | `OSHER_AD` | `VICTORY_NEW_SOURCE` |
| --- | --- | --- | --- | --- | --- |
| `SHUFERSAL` | — | 3,914 (51.6%) | 3,990 (52.6%) | 1,834 (24.2%) | 3,884 (51.2%) |
| `RAMI_LEVY` | 3,914 (25.2%) | — | 7,156 (46.1%) | 3,361 (21.7%) | 6,374 (41.1%) |
| `YOHANANOF` | 3,990 (33.2%) | 7,156 (59.6%) | — | 3,041 (25.3%) | 6,390 (53.2%) |
| `OSHER_AD` | 1,834 (26.3%) | 3,361 (48.2%) | 3,041 (43.6%) | — | 2,864 (41.1%) |
| `VICTORY_NEW_SOURCE` | 3,884 (37.1%) | 6,374 (60.8%) | 6,390 (61.0%) | 2,864 (27.3%) | — |

- **Across all 5 chains combined:** union = **29,030** barcodes (SPEC 5.2: 28,533); present in **≥3 of 5 chains**: **6,973 (24.0%)** (SPEC 5.2: 24.1%); present in **all 5 chains**: **1,482 (5.1%)**.

**All 4-chain and 3-chain combinations** (`in ≥3 chains` = in at least 3 of 4 chains for k=4, or in all 3 chains for k=3):

| k | Chain Combination | Union (Calib.) | In ≥3 Chains (% of Union, Calib.) | In ≥3 Chains (SPEC 5.2) | In ≥2 Chains (% of Union) | Per-Chain Coverage of `≥3` Set |
| --- | --- | --- | --- | --- | --- | --- |
| 4 | `SHUFERSAL` + `RAMI_LEVY` + `YOHANANOF` + `VICTORY_NEW_SOURCE` | 26,000 | **6,294 (24.2%)** | 6,214 (24.2%) | 10,378 (39.9%) | SHUFERSAL:53%, RAMI_LEVY:38%, YOHANANOF:50%, VICTORY_NEW_SOURCE:56% |
| 4 | `RAMI_LEVY` + `YOHANANOF` + `OSHER_AD` + `VICTORY_NEW_SOURCE` | 26,347 | **6,000 (22.8%)** | 5,927 (22.9%) | 10,352 (39.3%) | RAMI_LEVY:38%, YOHANANOF:48%, OSHER_AD:44%, VICTORY_NEW_SOURCE:53% |
| 4 | `SHUFERSAL` + `YOHANANOF` + `OSHER_AD` + `VICTORY_NEW_SOURCE` | 22,553 | **4,469 (19.8%)** | 4,413 (19.9%) | 8,493 (37.7%) | SHUFERSAL:47%, YOHANANOF:36%, OSHER_AD:39%, VICTORY_NEW_SOURCE:41% |
| 4 | `SHUFERSAL` + `RAMI_LEVY` + `YOHANANOF` + `OSHER_AD` | 26,595 | **4,646 (17.5%)** | 4,591 (17.6%) | 9,258 (34.8%) | SHUFERSAL:47%, RAMI_LEVY:29%, YOHANANOF:38%, OSHER_AD:41% |
| 4 | `SHUFERSAL` + `RAMI_LEVY` + `OSHER_AD` + `VICTORY_NEW_SOURCE` | 25,769 | **4,327 (16.8%)** | 4,279 (16.9%) | 8,897 (34.5%) | SHUFERSAL:44%, RAMI_LEVY:27%, OSHER_AD:39%, VICTORY_NEW_SOURCE:40% |
| 3 | `RAMI_LEVY` + `YOHANANOF` + `VICTORY_NEW_SOURCE` | 23,284 | **5,200 (22.3%)** | 5,137 (22.4%) | 9,520 (40.9%) | RAMI_LEVY:34%, YOHANANOF:43%, VICTORY_NEW_SOURCE:50% |
| 3 | `SHUFERSAL` + `YOHANANOF` + `VICTORY_NEW_SOURCE` | 19,106 | **3,304 (17.3%)** | 3,260 (17.3%) | 7,656 (40.1%) | SHUFERSAL:44%, YOHANANOF:28%, VICTORY_NEW_SOURCE:32% |
| 3 | `SHUFERSAL` + `RAMI_LEVY` + `YOHANANOF` | 23,409 | **3,361 (14.4%)** | 3,317 (14.4%) | 8,338 (35.6%) | SHUFERSAL:44%, RAMI_LEVY:22%, YOHANANOF:28% |
| 3 | `SHUFERSAL` + `RAMI_LEVY` + `VICTORY_NEW_SOURCE` | 22,579 | **3,171 (14.0%)** | 3,131 (14.1%) | 7,830 (34.7%) | SHUFERSAL:42%, RAMI_LEVY:20%, VICTORY_NEW_SOURCE:30% |
| 3 | `YOHANANOF` + `OSHER_AD` + `VICTORY_NEW_SOURCE` | 19,602 | **2,440 (12.4%)** | 2,418 (12.6%) | 7,415 (37.8%) | YOHANANOF:20%, OSHER_AD:35%, VICTORY_NEW_SOURCE:23% |
| 3 | `RAMI_LEVY` + `YOHANANOF` + `OSHER_AD` | 23,617 | **2,676 (11.3%)** | 2,653 (11.5%) | 8,206 (34.7%) | RAMI_LEVY:17%, YOHANANOF:22%, OSHER_AD:38% |
| 3 | `RAMI_LEVY` + `OSHER_AD` + `VICTORY_NEW_SOURCE` | 22,890 | **2,518 (11.0%)** | 2,496 (11.1%) | 7,563 (33.0%) | RAMI_LEVY:16%, OSHER_AD:36%, VICTORY_NEW_SOURCE:24% |
| 3 | `SHUFERSAL` + `OSHER_AD` + `VICTORY_NEW_SOURCE` | 18,081 | **1,630 (9.0%)** | 1,615 (9.1%) | 5,322 (29.4%) | SHUFERSAL:21%, OSHER_AD:23%, VICTORY_NEW_SOURCE:16% |
| 3 | `SHUFERSAL` + `YOHANANOF` + `OSHER_AD` | 19,363 | **1,667 (8.6%)** | 1,653 (8.7%) | 5,531 (28.6%) | SHUFERSAL:22%, YOHANANOF:14%, OSHER_AD:24% |
| 3 | `SHUFERSAL` + `RAMI_LEVY` + `OSHER_AD` | 22,654 | **1,688 (7.5%)** | 1,672 (7.5%) | 5,733 (25.3%) | SHUFERSAL:22%, RAMI_LEVY:11%, OSHER_AD:24% |

**Verdict on A3 (`≥40%` of union barcodes in `≥3` of 4 chains):**
- **Strictly as `% of total multi-chain union`: FALSE (22.7% single-store; 24.2% 3-store union)** for the highest-overlap 4-chain set (`SHUFERSAL` + `RAMI_LEVY` + `YOHANANOF` + `VICTORY_NEW_SOURCE`). The union denominator (22,937–26,000 distinct barcodes) is inflated by long-tail non-food items (housewares, seasonal imports, private labels: Shufersal brand, Rami Levy brand, Kirkland/Osher Ad).
- **Per-chain perspective (what a shopper's basket actually hits):** In the top 4-chain set, **35%–56%** (single store: SHUFERSAL:51%, RAMI_LEVY:35%, YOHANANOF:46%, VICTORY_NEW_SOURCE:56%) and **38%–56%** (3-store union: SHUFERSAL:53%, RAMI_LEVY:38%, YOHANANOF:50%, VICTORY_NEW_SOURCE:56%) of an individual chain's barcodes appear in ≥3 of the 4 chains, and **39.5%** (single store) / **39.9%** (3-store union) of the 4-chain union appears in ≥2 chains. This directly validates SPEC's **CATEGORY + `SUBSTITUTE`** design (Section 7) alongside `EXACT_BARCODE`.

## A4. Do `Quantity`, `UnitQty`, `UnitOfMeasure` Suffice Without Regex or LLM?
Evaluated over all **non-weighted (`bIsWeighted == '0'`)** rows in the 3 sampled `PriceFull` files per chain, comparing:
1. **Strict `<UnitQty>` only:** `Quantity > 0` and `<UnitQty>` directly names `g`/`kg`/`ml`/`L` or `unit`.
2. **`<UnitQty>` + `<UnitOfMeasure>` unit-family fallback:** when `<UnitQty>` is `'לא ידוע'`/empty and `Quantity > 0`, infer the unit family from `<UnitOfMeasure>` (`100 גרם`/`גרם` → `g`, `ק"ג`/`קילוגרם` → `kg`, `100 מ"ל`/`מיליליטר` → `ml`, `ליטר` → `L`, `יחידה`/`יחידות` → `unit`).

| Chain | Non-Weighted Rows | `g`/`ml` (`UnitQty` Only) | `g`/`ml` (+`UnitOfMeasure` Fallback) | `g` / `ml` Split | Resolved to `unit` | **Total Deterministic (`g`/`ml`/`unit`)** | Unresolved (`NONE`) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `SHUFERSAL` | 18,711 | 16,421 (87.8%) | 16,421 (87.8%) | 12,053 g / 4,368 ml | 2,189 (11.7%) | **18,610 (99.5%)** | 101 (0.5%) |
| `RAMI_LEVY` | 33,827 | 22,847 (67.5%) | 25,322 (74.9%) | 17,274 g / 8,048 ml | 8,330 (24.6%) | **33,652 (99.5%)** | 175 (0.5%) |
| `YOHANANOF` | 31,473 | 25,169 (80.0%) | 25,169 (80.0%) | 17,644 g / 7,525 ml | 6,128 (19.5%) | **31,297 (99.4%)** | 176 (0.6%) |
| `OSHER_AD` | 17,085 | 5,731 (33.5%) | 13,980 (81.8%) | 9,847 g / 4,133 ml | 286 (1.7%) | **14,266 (83.5%)** | 2,819 (16.5%) |
| `VICTORY_NEW_SOURCE` | 24,272 | 22,936 (94.5%) | 22,936 (94.5%) | 16,690 g / 6,246 ml | 1,044 (4.3%) | **23,980 (98.8%)** | 292 (1.2%) |

- **`SHUFERSAL`:** `<UnitQty>`={'גרם': 11528, 'מיליליטר': 2828, 'יחידות': 2189, 'ליטר': 1546, 'קילוגרם': 525, 'מטרים': 95}; `<UnitOfMeasure>`={'100 גרם': 11528, '100 מיליליטר': 2828, 'יחידות': 2189, '1ליטר': 1546, '1קילוגרם': 525, 'מטרים': 95}; top unresolved `(Quantity, UnitQty, UnitOfMeasure)`=[(('573.00', 'מטרים', 'מטרים'), 12), (('844.00', 'מטרים', 'מטרים'), 9), (('60.00', 'מטרים', 'מטרים'), 6), (('0.00', 'ליטר', '1ליטר'), 6)].
- **`RAMI_LEVY`:** `<UnitQty>`={'גרם': 16421, 'יחידות': 8324, 'מיליליטר': 5581, 'לא ידוע': 2537, 'קילוגרם': 845, 'מטרים': 119}; `<UnitOfMeasure>`={'100 גרם': 16408, 'יחידות': 8324, '100 מיליליטר': 5581, 'ליטר': 2467, 'קילוגרם': 845, 'מטרים': 119}; top unresolved `(Quantity, UnitQty, UnitOfMeasure)`=[(('1.00', 'לא ידוע', '1'), 30), (('7.50', 'מטרים', 'מטרים'), 15), (('0.00', 'לא ידוע', 'לא ידוע'), 15), (('100.00', 'מטרים', 'מטרים'), 9)]; fallback verified vs `ItemPrice/UnitOfMeasurePrice` on 2,469/2,475 (99.8%) rows.
- **`YOHANANOF`:** `<UnitQty>`={'גרם': 16566, 'יחידות': 6128, 'מיליליטר': 5079, 'ליטר': 2452, 'קילוגרם': 1078, 'מטרים': 170}; `<UnitOfMeasure>`={'100 גרם': 16566, 'יחידות': 6128, '100 מיליליטר': 5079, '1ליטר': 2452, '1קילוגרם': 1078, 'מטרים': 170}; top unresolved `(Quantity, UnitQty, UnitOfMeasure)`=[(('7.50', 'מטרים', 'מטרים'), 12), (('15.00', 'מטרים', 'מטרים'), 12), (('150.00', 'מטרים', 'מטרים'), 9), (('60.00', 'מטרים', 'מטרים'), 9)].
- **`OSHER_AD`:** `<UnitQty>`={'לא ידוע': 8363, 'גרם': 5745, 'יחידות': 2976, 'מיליליטר': 1}; `<UnitOfMeasure>`={'100 גרם': 8708, 'יחידה': 2976, '100 מ"ל': 2151, 'ליטר': 1987, 'ק"ג': 1127, 'מטר': 101}; top unresolved `(Quantity, UnitQty, UnitOfMeasure)`=[(('0.00', 'יחידות', 'יחידה'), 2690), (('0.00', 'גרם', '100 גרם'), 15), (('30.00', 'לא ידוע', 'מטר'), 9), (('0.00', 'לא ידוע', '100 גרם'), 7)]; fallback verified vs `ItemPrice/UnitOfMeasurePrice` on 5,994/8,242 (72.7%) rows.
- **`VICTORY_NEW_SOURCE`:** `<UnitQty>`={'גרם': 13473, 'מיליליטר': 4285, 'קילוגרם': 3223, 'ליטר': 1963, 'יחידות': 1044, '(empty)': 284}; `<UnitOfMeasure>`={'גרם 100': 13473, 'מיליליטר 100': 4285, '1 קילוגרם': 2580, 'ליטר 1': 1963, 'יחידות 1': 1044, 'קילוגרם 1': 643}; top unresolved `(Quantity, UnitQty, UnitOfMeasure)`=[(('(empty)', '(empty)', '(empty)'), 202), (('(empty)', '(empty)', '100 גרם'), 54), (('(empty)', '(empty)', 'יחידות'), 24), (('0', 'גרם', 'גרם 100'), 6)].

**Verdict on A4 — TRUE (with `<UnitOfMeasure>` fallback; caveats for `Quantity=0` unit items & multipacks):**
- With the `<UnitOfMeasure>` unit-family fallback, deterministic `g`/`ml` weight/volume extraction covers **74.9%–94.5%** of non-weighted rows across all 5 chains (`SHUFERSAL` 87.8%, `RAMI_LEVY` 74.9%, `YOHANANOF` 80.0%, `OSHER_AD` 81.8%, `VICTORY_NEW_SOURCE` 94.5%). Including `unit`-resolved items (`Quantity > 0`), total deterministic coverage is **98.8%–99.5%** in 4 chains and **83.5%** in `OSHER_AD` (where **2,690 of the 2,819** unresolved rows are single-unit items with `UnitQty='יחידות', UnitOfMeasure='יחידה', Quantity='0.00'` — defaulting `Quantity=0` to `pack_count=1` when `UnitQty='יחידות'` raises `OSHER_AD` total deterministic coverage to **99.2%**).
- Remaining genuinely unresolved items are **0.5%–1.2%** across all chains (mostly paper goods in `מטרים`/`מטר` and 284 blank-unit rows in `VICTORY_NEW_SOURCE`).
- **Important M3 caveat discovered in real rows:** Some chains mark weight-bearing items as `UnitQty='יחידות', Quantity='1.00'` even when the product name states a weight (e.g. Shufersal `מארז אוכמניות 125 גרם`, `5סכיני גילוח חד"פ גילט`), and `<QtyInPackage>` is `'לא ידוע'`/`'0'`/`'1'` even on multipacks (e.g. `מים מינרלים טבעיים500*12` has `Quantity=6.00` L total content, `QtyInPackage=1`). In M3, regex over `ItemName` should still run on `unit`-resolved items to capture `pack_count` or explicit gram/ml weights.

## A5. Name or Weight Contradictions Across Chains for the Same Barcode
| Cross-Chain Comparison Metric (3-Store Union, Calibrated Barcodes) | Count / Share |
| --- | --- |
| Barcodes observed in ≥2 chains | 11,144 |
| Exact `<ItemName>` differs across chains | **10,841 (97.3%)** |
| Normalized `<ItemName>` differs across chains | **10,828 (97.2%)** |
| Barcodes with deterministic size in ≥2 chains | 10,949 |
| Unit-type contradiction (e.g., `g`/`ml` in one chain vs `unit` in another) | **1,644 (15.0%)** |
| Same unit, numeric amount differs by >2% (e.g., multipack single-unit vs total weight) | **1,372 (12.5%)** |
| Total size/unit contradictions | **3,016 (27.5%)** |

**Sample cross-chain name variations (note 20-char ERP truncation in `RAMI_LEVY`, `OSHER_AD`, `YOHANANOF`):**

| Barcode | Observed `<ItemName>` per Chain |
| --- | --- |
| `0011210000094` | `SHUFERSAL`: רוטב טבסקו 60 מ"ל · `RAMI_LEVY`: רוטב חריף טבסקו 60 מ · `YOHANANOF`: רוטב טבסקו 60 מ"ל · `VICTORY_NEW_SOURCE`: טבסקו 60 מל ציון תורגמן |
| `0011210698055` | `SHUFERSAL`: טבסקו סרירצה 566 מ"ל · `RAMI_LEVY`: טבסקו סוריצ'ה חריף 5 · `OSHER_AD`: רוטב סרירצ'ה טבסקו 5 · `VICTORY_NEW_SOURCE`: טבסקו רוטב סרירצה 556 גר ציון תורגמן |
| `0016000423534` | `SHUFERSAL`: חטיף שיבולת ושוקולד5 · `RAMI_LEVY`: חטיף ש'ש ושוק' מריר1 · `YOHANANOF`: קראנצי חטיף שיבולת · `OSHER_AD`: מארז נייטשר ואלי  קר · `VICTORY_NEW_SOURCE`: נייטשר וואלי שיבולת שועל ושוקולד מריר 21 |
| `0016000548404` | `SHUFERSAL`: חטיף נייטשר וואלי דבש5יח · `RAMI_LEVY`: חטיף 1/5 שבולת שועל · `YOHANANOF`: קראנצי חטיף שיבולת · `OSHER_AD`: מארז נייטשר ואלי  קר · `VICTORY_NEW_SOURCE`: קראנצ'י שיבולת שועל דבש |
| `0016000548503` | `SHUFERSAL`: נייטשר וואלי מייפל 5יח · `RAMI_LEVY`: חטיף 1/5 מייפל וסוכר · `YOHANANOF`: קראנצי חטיף שיבולת · `OSHER_AD`: מארז נייטשר ואלי קרא · `VICTORY_NEW_SOURCE`: נייטשר וואלי מייפל וסוכר חום 210 גר` |

**Sample cross-chain size/unit contradictions:**

| Barcode | Parsed `(amount, unit)` & Name per Chain |
| --- | --- |
| `0011210000032` | `SHUFERSAL`: `(360.0, 'ml')` (רוטב טבסקו משפחתי 360מ"ל) · `VICTORY_NEW_SOURCE`: `(60.0, 'ml')` (טבסקו משפחתי) |
| `0016000548404` | `SHUFERSAL`: `(210.0, 'g')` (חטיף נייטשר וואלי דבש5יח) · `RAMI_LEVY`: `(210.0, 'g')` (חטיף 1/5 שבולת שועל) · `YOHANANOF`: `(210.0, 'g')` (קראנצי חטיף שיבולת) · `OSHER_AD`: `(175.0, 'g')` (מארז נייטשר ואלי  קר) · `VICTORY_NEW_SOURCE`: `(210.0, 'g')` (קראנצ'י שיבולת שועל דבש) |
| `0018000701223` | `SHUFERSAL`: `(425.0, 'g')` (תערובת לעוגת שוקולד425גר) · `RAMI_LEVY`: `(500.0, 'g')` (פילסברי שוקולד תערוב) · `YOHANANOF`: `(425.0, 'g')` (תערובת להכנת עוגה בט) · `OSHER_AD`: `(425.0, 'g')` (תערובת לעוגת שוקולד) · `VICTORY_NEW_SOURCE`: `(425.0, 'g')` (תערובת שוקולד פילסברי) |
| `0022200956932` | `SHUFERSAL`: `(85.0, 'g')` (ספיד סטיק גל24/7כחול85ג) · `RAMI_LEVY`: `(51.0, 'g')` (דאודורנט 24/7 ג'ל כח) · `YOHANANOF`: `(85.0, 'g')` (ספיד סטיק 24/7 גל כח) · `OSHER_AD`: `(85.0, 'g')` (דאו גל ספיד סטיק כחו) · `VICTORY_NEW_SOURCE`: `(85.0, 'g')` (דאודורנט ג'ל 24/7 פרש ראש) |
| `0011210698055` | `SHUFERSAL`: `(566.0, 'ml')` (טבסקו סרירצה 566 מ"ל) · `RAMI_LEVY`: `(566.0, 'g')` (טבסקו סוריצ'ה חריף 5) · `OSHER_AD`: `(566.0, 'g')` (רוטב סרירצ'ה טבסקו 5) · `VICTORY_NEW_SOURCE`: `(556.0, 'ml')` (טבסקו רוטב סרירצה 556 גר ציון תורגמן) |
| `3014260287030` | `SHUFERSAL`: `(1.0, 'unit')` (5סכיני גילוח חד"פ גילט) · `VICTORY_NEW_SOURCE`: `(1000.0, 'g')` (ג`ילט סכיני גילוח חדפ לגבר יבוא מקביל) |
| `3141360054405` | `SHUFERSAL`: `(4.0, 'ml')` (מ.ריח למדיח לימון4 פיניש) · `RAMI_LEVY`: `(1.0, 'unit')` (פיניש מפיץ ריח למדיח) · `YOHANANOF`: `(1.0, 'unit')` (מפיץ ריח למדיח בניחו) · `OSHER_AD`: `None` (מפיץ ריח פיניש לימון) · `VICTORY_NEW_SOURCE`: `(27.0, 'g')` (מפיץ ריח לימון פיניש) |
| `0033383220291` | `SHUFERSAL`: `(125.0, 'g')` (אוכמניות טריות 125גרם) · `RAMI_LEVY`: `(1.0, 'unit')` (אוכמניות 125 גרם) |

**Verdict on A5 — TRUE (contradictions are widespread for names and non-trivial for sizes):**
- Over **96%** of shared barcodes differ in `<ItemName>` across chains (notably `RAMI_LEVY`, `OSHER_AD`, and `YOHANANOF` truncate many `<ItemName>` strings at **20 characters**, while `SHUFERSAL` and `VICTORY_NEW_SOURCE` preserve longer names!). Thus SPEC 5.2's majority-vote + **longest-string tie-break** is essential — and for size/unit (`products.normalized_amount`), majority vote across chains preferring `g`/`ml` over `unit` avoids losing category eligibility when one chain miscodes an item as `1 יחידות`.

## A6. Publishing Cadence & Inter-File Gaps (from File-Name Timestamps)
Evaluated across **two full site-wide listing snapshots ~18.2 hours apart** (`Pass 1` on Thursday `2026-11-26 ~18:27+02:00`, `Pass 2` on Friday `2026-11-27 ~12:36+02:00`) plus all downloaded files:

### `SHUFERSAL`
| Listing Snapshot Time | Unique Listed Files | Counts by Type | Naming Styles |
| --- | --- | --- | --- |
| `2026-11-26T18:27:31+02:00` | 1,683 | `pricefull`:426, `price`:417, `promofull`:421, `promo`:419 | `current`:1,683 |
| `2026-11-27T12:52:30+02:00` | 1,684 | `stores`:1, `pricefull`:426, `price`:417, `promofull`:421, `promo`:419 | `current`:1,684 |

| Type | Stores | Current-Style Files | Files / Store / Day | Observed Inter-File Gaps | Hour-of-Day Distribution |
| --- | --- | --- | --- | --- | --- |
| `stores` | 1 | 1 | min 1, med 1, max 1 | only 1 file observed; gap undetermined | `02h`:1 |
| `pricefull` | 426 | 843 | min 1, med 1, max 1 | 0 intra-snapshot gaps (1 file/store retained); across 2 snapshots (417 gaps): min 24.00 h (1440 min), **med 25.01 h (1501 min)**, max 25.01 h (1501 min) | `03h`:433, `04h`:410 |
| `price` | 417 | 834 | min 1, med 1, max 1 | 0 intra-snapshot gaps (1 file/store retained); across 2 snapshots (417 gaps): min 9.00 h (540 min), **med 25.00 h (1500 min)**, max 72.00 h (4320 min) | `02h`:350, `03h`:317, `12h`:94, `17h`:2, `18h`:71 |
| `promofull` | 421 | 842 | min 1, med 1, max 1 | 0 intra-snapshot gaps (1 file/store retained); across 2 snapshots (421 gaps): min 24.00 h (1440 min), **med 25.01 h (1501 min)**, max 25.01 h (1501 min) | `03h`:428, `04h`:414 |
| `promo` | 419 | 829 | min 1, med 1, max 1 | 0 intra-snapshot gaps (1 file/store retained); across 2 snapshots (410 gaps): min 9.00 h (540 min), **med 9.00 h (540 min)**, max 25.00 h (1500 min) | `02h`:13, `03h`:224, `11h`:3, `12h`:180, `17h`:6, `18h`:403 |

### `RAMI_LEVY`
| Listing Snapshot Time | Unique Listed Files | Counts by Type | Naming Styles |
| --- | --- | --- | --- |
| `2026-11-26T18:27:54+02:00` | 2,703 | `stores`:3, `pricefull`:377, `price`:1,317, `promofull`:380, `promo`:626 | `current`:2,084, `legacy`:619 |
| `2026-11-27T12:50:10+02:00` | 1,812 | `stores`:3, `pricefull`:310, `price`:919, `promofull`:315, `promo`:265 | `current`:1,187, `legacy`:625 |

| Type | Stores | Current-Style Files | Files / Store / Day | Observed Inter-File Gaps | Hour-of-Day Distribution |
| --- | --- | --- | --- | --- | --- |
| `stores` | 1 | 4 | min 1, med 1, max 1 | 0 intra-snapshot gaps (1 file/store retained); across 2 snapshots (3 gaps): min 24.00 h (1440 min), **med 24.00 h (1440 min)**, max 24.00 h (1440 min) | `05h`:4 |
| `pricefull` | 98 | 594 | min 1, med 3, max 22 | intra-day (401 gaps): min 1.2 min, p25 5.83 h (350 min), **med 6.00 h (360 min)**, p75 6.00 h (360 min), max 12.08 h (725 min) | `00h`:193, `01h`:10, `02h`:2, `03h`:2, `04h`:2, `05h`:2, `06h`:126, `07h`:3, `08h`:2, `09h`:2, `10h`:2, `11h`:2, `12h`:178, `13h`:1, `14h`:1, `15h`:1, `16h`:1, `17h`:1, `18h`:63 |
| `price` | 97 | 1,376 | min 1, med 6, max 12 | intra-day (1186 gaps): min 59.8 min, p25 59.8 min, **med 60.1 min**, p75 60.2 min, max 5.00 h (300 min) | `06h`:7, `07h`:177, `08h`:187, `09h`:184, `10h`:171, `11h`:147, `12h`:52, `13h`:88, `14h`:87, `15h`:82, `16h`:80, `17h`:75, `18h`:39 |
| `promofull` | 98 | 602 | min 1, med 3, max 23 | intra-day (407 gaps): min 0.9 min, p25 5.83 h (350 min), **med 6.00 h (360 min)**, p75 6.00 h (360 min), max 12.10 h (726 min) | `00h`:193, `01h`:10, `02h`:2, `03h`:2, `04h`:2, `05h`:2, `06h`:125, `07h`:3, `08h`:2, `09h`:2, `10h`:2, `11h`:2, `12h`:185, `13h`:1, `14h`:1, `15h`:1, `16h`:1, `17h`:1, `18h`:65 |
| `promo` | 95 | 693 | min 1, med 3, max 11 | intra-day (536 gaps): min 57.9 min, p25 59.9 min, **med 60.2 min**, p75 120.0 min, max 8.00 h (480 min) | `06h`:5, `07h`:109, `08h`:29, `09h`:55, `10h`:129, `11h`:80, `12h`:15, `13h`:69, `14h`:63, `15h`:62, `16h`:65, `17h`:9, `18h`:2, `21h`:1 |
- **Legacy / stale files also sitting on portal:** `legacy` `price`: 432 files, `legacy` `pricefull`: 47 files, `legacy` `promo`: 99 files, `legacy` `promofull`: 47 files.

### `YOHANANOF`
| Listing Snapshot Time | Unique Listed Files | Counts by Type | Naming Styles |
| --- | --- | --- | --- |
| `2026-11-26T18:28:34+02:00` | 851 | `stores`:3, `pricefull`:66, `price`:315, `promofull`:51, `promo`:416 | `current`:828, `legacy`:19, `zero_chain_legacy`:4 |
| `2026-11-27T12:47:15+02:00` | 510 | `stores`:3, `pricefull`:66, `price`:236, `promofull`:51, `promo`:154 | `current`:487, `legacy`:19, `zero_chain_legacy`:4 |

| Type | Stores | Current-Style Files | Files / Store / Day | Observed Inter-File Gaps | Hour-of-Day Distribution |
| --- | --- | --- | --- | --- | --- |
| `stores` | 1 | 4 | min 1, med 1, max 1 | 0 intra-snapshot gaps (1 file/store retained); across 2 snapshots (3 gaps): min 24.00 h (1440 min), **med 24.00 h (1440 min)**, max 24.00 h (1440 min) | `01h`:4 |
| `pricefull` | 47 | 94 | min 1, med 1, max 1 | 0 intra-snapshot gaps (1 file/store retained); across 2 snapshots (47 gaps): min 24.01 h (1440 min), **med 24.01 h (1440 min)**, max 24.01 h (1440 min) | `00h`:94 |
| `price` | 47 | 551 | min 2, med 5, max 12 | intra-day (466 gaps): min 60.0 min, p25 60.0 min, **med 60.0 min**, p75 60.0 min, max 60.0 min | `06h`:2, `07h`:52, `08h`:61, `09h`:71, `10h`:74, `11h`:77, `12h`:33, `13h`:34, `14h`:34, `15h`:37, `16h`:38, `17h`:38 |
| `promofull` | 47 | 94 | min 1, med 1, max 1 | 0 intra-snapshot gaps (1 file/store retained); across 2 snapshots (47 gaps): min 24.01 h (1440 min), **med 24.01 h (1440 min)**, max 24.01 h (1440 min) | `00h`:94 |
| `promo` | 47 | 570 | min 2, med 9, max 9 | intra-day (480 gaps): min 60.0 min, p25 60.0 min, **med 60.0 min**, p75 60.0 min, max 60.0 min | `09h`:77, `10h`:88, `11h`:89, `12h`:84, `13h`:46, `14h`:46, `15h`:46, `16h`:47, `17h`:47 |
- **Legacy / stale files also sitting on portal:** `legacy` `pricefull`: 19 files, `zero_chain_legacy` `promofull`: 4 files.

### `OSHER_AD`
| Listing Snapshot Time | Unique Listed Files | Counts by Type | Naming Styles |
| --- | --- | --- | --- |
| `2026-11-26T18:28:42+02:00` | 427 | `stores`:3, `pricefull`:72, `price`:138, `promofull`:72, `promo`:142 | `current`:427 |
| `2026-11-27T12:46:02+02:00` | 173 | `stores`:3, `pricefull`:48, `price`:54, `promofull`:48, `promo`:20 | `current`:173 |

| Type | Stores | Current-Style Files | Files / Store / Day | Observed Inter-File Gaps | Hour-of-Day Distribution |
| --- | --- | --- | --- | --- | --- |
| `stores` | 1 | 4 | min 1, med 1, max 1 | 0 intra-snapshot gaps (1 file/store retained); across 2 snapshots (3 gaps): min 24.00 h (1440 min), **med 24.00 h (1440 min)**, max 24.00 h (1440 min) | `08h`:4 |
| `pricefull` | 24 | 120 | min 2, med 2.5, max 3 | intra-day (72 gaps): min 2.83 h (170 min), p25 3.00 h (180 min), **med 3.08 h (185 min)**, p75 3.08 h (185 min), max 4.08 h (245 min) | `07h`:4, `08h`:44, `10h`:4, `11h`:44, `13h`:2, `14h`:22 |
| `price` | 24 | 192 | min 1, med 4, max 9 | intra-day (146 gaps): min 59.8 min, p25 59.9 min, **med 60.2 min**, p75 60.2 min, max 5.00 h (300 min) | `08h`:1, `09h`:27, `10h`:36, `11h`:21, `12h`:22, `13h`:11, `14h`:16, `15h`:24, `16h`:21, `17h`:9, `18h`:4 |
| `promofull` | 24 | 120 | min 2, med 2.5, max 3 | intra-day (72 gaps): min 2.83 h (170 min), p25 3.00 h (180 min), **med 3.08 h (185 min)**, p75 3.08 h (185 min), max 4.08 h (245 min) | `07h`:4, `08h`:44, `10h`:4, `11h`:44, `13h`:2, `14h`:22 |
| `promo` | 24 | 162 | min 1, med 5, max 10 | intra-day (127 gaps): min 59.6 min, p25 59.9 min, **med 60.2 min**, p75 60.2 min, max 9.00 h (540 min) | `08h`:1, `09h`:15, `10h`:24, `11h`:27, `12h`:21, `13h`:17, `14h`:18, `15h`:9, `16h`:17, `17h`:10, `18h`:3 |

### `VICTORY`
No files listed (`VICTORY` is deprecated in `il-supermarket-scraper` 1.1.2; see `VICTORY_NEW_SOURCE`).

### `VICTORY_NEW_SOURCE`
| Listing Snapshot Time | Unique Listed Files | Counts by Type | Naming Styles |
| --- | --- | --- | --- |
| `2026-11-26T18:28:47+02:00` | 1,859 | `stores`:1, `pricefull`:70, `price`:858, `promofull`:70, `promo`:860 | `current`:1,859 |
| `2026-11-27T12:49:05+02:00` | 1,059 | `stores`:1, `pricefull`:70, `price`:460, `promofull`:70, `promo`:458 | `current`:1,059 |

| Type | Stores | Current-Style Files | Files / Store / Day | Observed Inter-File Gaps | Hour-of-Day Distribution |
| --- | --- | --- | --- | --- | --- |
| `stores` | 1 | 2 | min 1, med 1, max 1 | 0 intra-snapshot gaps (1 file/store retained); across 2 snapshots (1 gaps): min 24.00 h (1440 min), **med 24.00 h (1440 min)**, max 24.00 h (1440 min) | `06h`:2 |
| `pricefull` | 70 | 140 | min 1, med 1, max 1 | 0 intra-snapshot gaps (1 file/store retained); across 2 snapshots (70 gaps): min 23.86 h (1431 min), **med 24.00 h (1440 min)**, max 24.00 h (1440 min) | `05h`:140 |
| `price` | 70 | 1,318 | min 4, med 7, max 13 | intra-day (1178 gaps): min 58.8 min, p25 60.1 min, **med 60.3 min**, p75 60.8 min, max 6.02 h (361 min) | `06h`:140, `07h`:140, `08h`:139, `09h`:139, `10h`:140, `11h`:139, `12h`:111, `13h`:69, `14h`:69, `15h`:69, `16h`:70, `17h`:70, `18h`:23 |
| `promofull` | 70 | 140 | min 1, med 1, max 1 | 0 intra-snapshot gaps (1 file/store retained); across 2 snapshots (70 gaps): min 23.86 h (1431 min), **med 24.00 h (1440 min)**, max 24.00 h (1440 min) | `05h`:140 |
| `promo` | 70 | 1,318 | min 5, med 9, max 13 | intra-day (1178 gaps): min 58.8 min, p25 60.1 min, **med 60.3 min**, p75 60.8 min, max 61.3 min | `06h`:134, `07h`:140, `08h`:140, `09h`:140, `10h`:140, `11h`:140, `12h`:112, `13h`:70, `14h`:70, `15h`:70, `16h`:70, `17h`:70, `18h`:22 |

### Summary Verdict on A6
| Chain | What Was Actually Published & Measured Gaps | Suggested `publish_cadence_hours` | Additional Observation Needed |
| --- | --- | --- | --- |
| `SHUFERSAL` | Portal **overwrites/retains only 1 `Price` file per store** at any moment. Pass 1 (Thu 18:27) showed `02:00` & `18:00` slots; Pass 2 (Fri 12:36, +18h) showed `03:00` & `12:00` slots (observed hours: 02:00, 03:00, 12:00, 17:00, 18:00). | **Undetermined from 2 snapshots** (bounded to ≤6–9h; appears ~2–4 batch windows/day, not hourly retention) | Poll `--list-only` every **1–2 hours over a 24-hour weekday** (plus Shabbat) and diff filenames per store so overwritten intermediate slots (e.g. `06:00`/`09:00`/`15:00`) are not missed. |
| `RAMI_LEVY` | Hourly / near-hourly `Price` files retained intra-day: median gap **60.1 min** (1186 intra-day gaps) (`PriceFull` also regenerated ~2×/day around 00:10 & 12:00–12:30) | `publish_cadence_hours = 1` | Weekday intra-day cadence is measured; run one weekend check across Friday afternoon → Sunday morning to calibrate Shabbat silence window (SPEC Section 10). |
| `YOHANANOF` | Hourly / near-hourly `Price` files retained intra-day: median gap **60.0 min** (466 intra-day gaps) | `publish_cadence_hours = 1` | Weekday intra-day cadence is measured; run one weekend check across Friday afternoon → Sunday morning to calibrate Shabbat silence window (SPEC Section 10). |
| `OSHER_AD` | Hourly / near-hourly `Price` files retained intra-day: median gap **60.2 min** (146 intra-day gaps) (`PriceFull` also regenerated every ~3 hours: 08:00, 11:05, 14:05) | `publish_cadence_hours = 1` | Weekday intra-day cadence is measured; run one weekend check across Friday afternoon → Sunday morning to calibrate Shabbat silence window (SPEC Section 10). |
| `VICTORY` | 0 files (deprecated scraper) | Use `VICTORY_NEW_SOURCE` | n/a |
| `VICTORY_NEW_SOURCE` | Hourly / near-hourly `Price` files retained intra-day: median gap **60.3 min** (1178 intra-day gaps) (NOTE: each hourly `Price` file is a **full ~8,950-item catalog**, not a small delta!) | `publish_cadence_hours = 1` | Weekday intra-day cadence is measured; run one weekend check across Friday afternoon → Sunday morning to calibrate Shabbat silence window (SPEC Section 10). |

## A7. Are Encoding and Compression Formats Uniform?
| Chain | Type | Portal Compression | XML Encoding | Line Endings | Root Tag | XML Declaration | Files |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `OSHER_AD` | `price` | gzip (.gz) | UTF-8 with BOM | CRLF | `<Root>` | `(none)` | 54 |
| `OSHER_AD` | `pricefull` | gzip (.gz) | UTF-8 with BOM | CRLF | `<Root>` | `(none)` | 3 |
| `OSHER_AD` | `promo` | gzip (.gz) | UTF-8 with BOM | CRLF | `<Root>` | `(none)` | 20 |
| `OSHER_AD` | `promofull` | gzip (.gz) | UTF-8 with BOM | CRLF | `<Root>` | `(none)` | 48 |
| `OSHER_AD` | `stores` | uncompressed (.xml) | UTF-16 LE with BOM | none (single line) | `<Root>` | `(none)` | 2 |
| `RAMI_LEVY` | `price` | gzip (.gz) | UTF-8 with BOM | CRLF | `<Root>` | `(none)` | 59 |
| `RAMI_LEVY` | `pricefull` | gzip (.gz) | UTF-8 with BOM | CRLF | `<Root>` | `(none)` | 3 |
| `RAMI_LEVY` | `promo` | gzip (.gz) | UTF-8 (no BOM) | CRLF | `<Root>` | `(none)` | 99 |
| `RAMI_LEVY` | `promo` | gzip (.gz) | UTF-8 with BOM | CRLF | `<Root>` | `(none)` | 166 |
| `RAMI_LEVY` | `promofull` | gzip (.gz) | UTF-8 with BOM | CRLF | `<Root>` | `(none)` | 47 |
| `RAMI_LEVY` | `stores` | uncompressed (.xml) | UTF-16 LE with BOM | none (single line) | `<Root>` | `(none)` | 2 |
| `SHUFERSAL` | `price` | gzip (.gz) | UTF-8 with BOM | CRLF | `<Root>` | `(none)` | 417 |
| `SHUFERSAL` | `pricefull` | gzip (.gz) | UTF-8 with BOM | CRLF | `<Root>` | `(none)` | 3 |
| `SHUFERSAL` | `promo` | gzip (.gz) | UTF-8 with BOM | CRLF | `<Root>` | `(none)` | 419 |
| `SHUFERSAL` | `promofull` | gzip (.gz) | UTF-8 with BOM | CRLF | `<Root>` | `(none)` | 43 |
| `SHUFERSAL` | `stores` | gzip (.gz) | UTF-8 with BOM | none (single line) | `<Chain>` | `<?xml version="1.0" encoding="UTF-8"?>` | 2 |
| `VICTORY_NEW_SOURCE` | `price` | gzip (.gz via URL; no ext in API FileNm) | UTF-8 (no BOM) | CRLF | `<Root>` | `(none)` | 61 |
| `VICTORY_NEW_SOURCE` | `pricefull` | gzip (.gz via URL; no ext in API FileNm) | UTF-8 (no BOM) | CRLF | `<Root>` | `(none)` | 3 |
| `VICTORY_NEW_SOURCE` | `promo` | gzip (.gz via URL; no ext in API FileNm) | UTF-8 (no BOM) | CRLF | `<Root>` | `(none)` | 458 |
| `VICTORY_NEW_SOURCE` | `promofull` | gzip (.gz via URL; no ext in API FileNm) | UTF-8 (no BOM) | CRLF | `<Root>` | `(none)` | 70 |
| `VICTORY_NEW_SOURCE` | `stores` | gzip (.gz via URL; no ext in API FileNm) | UTF-8 (no BOM) | none (single line) | `<Root>` | `(none)` | 1 |
| `YOHANANOF` | `price` | gzip (.gz) | UTF-8 with BOM | CRLF | `<Root>` | `(none)` | 236 |
| `YOHANANOF` | `pricefull` | gzip (.gz) | UTF-8 with BOM | CRLF | `<Root>` | `(none)` | 3 |
| `YOHANANOF` | `promo` | gzip (.gz) | UTF-8 with BOM | CRLF | `<Root>` | `(none)` | 154 |
| `YOHANANOF` | `promofull` | gzip (.gz) | UTF-8 with BOM | CRLF | `<Root>` | `(none)` | 51 |
| `YOHANANOF` | `stores` | uncompressed (.xml) | UTF-16 LE with BOM | none (single line) | `<Root>` | `(none)` | 2 |

**Verdict on A7 — FALSE (neither compression nor encoding is uniform; use SPEC 5.1 auto-detect fallback):**
- **Compression:** Most `PriceFull`/`Price`/`PromoFull`/`Promo` files are **gzip (`.gz`)**, whereas `Stores` on Cerberus chains (`RAMI_LEVY`, `YOHANANOF`, `OSHER_AD`) are **uncompressed `.xml`**, and `VICTORY_NEW_SOURCE` lists file names *without* a `.gz` extension in its JSON API while serving `.gz` payloads at the download URL.
- **Character encoding:** **3 distinct encodings** observed across the 2,426 files:
  1. **`UTF-16 LE with BOM`** (`0xff 0xfe`, no XML declaration) — `Stores` files of `RAMI_LEVY`, `YOHANANOF`, `OSHER_AD`.
  2. **`UTF-8 with BOM`** (`0xef 0xbb 0xbf`) — all `SHUFERSAL` files and all `Price*`/`Promo*` files of `RAMI_LEVY`, `YOHANANOF`, `OSHER_AD`.
  3. **`UTF-8 (no BOM)`** — all 593 `VICTORY_NEW_SOURCE` files and all 99 legacy `RAMI_LEVY` store `039` `promo*` files.
- Zero `windows-1255` files appeared in these 5 chains, but keeping BOM + declaration + `windows-1255` fallback in the streaming parser (SPEC 5.1) handles all observed variants cleanly.

## A8. Portal Geo-Blocking & Reachability
| Chain | Portal / Transport | Runs | Listed (`saw`) | Downloaded | Result |
| --- | --- | --- | --- | --- | --- |
| `SHUFERSAL` | `prices.shufersal.co.il` + Azure Blob (`pricesprodpublic.blob.core.windows.net`) | 12 | 5,923 | 884 | 100% reachable locally, 0 HTTP/FTP blocks |
| `RAMI_LEVY` | Cerberus FTP (`url.retail.publishedprices.co.il`, user `RamiLevi`) | 11 | 6,690 | 376 | 100% reachable locally, 0 HTTP/FTP blocks |
| `YOHANANOF` | Cerberus FTP (`url.retail.publishedprices.co.il`, user `yohananof`) | 11 | 2,236 | 446 | 100% reachable locally, 0 HTTP/FTP blocks |
| `OSHER_AD` | Cerberus FTP (`url.retail.publishedprices.co.il`, user `osherad`) | 11 | 895 | 127 | 100% reachable locally, 0 HTTP/FTP blocks |
| `VICTORY` | Deprecated scraper (`ValueError: class_names VICTORY not found`) | 3 | 0 | 0 | Deprecated in package (`VICTORY_NEW_SOURCE` used) |
| `VICTORY_NEW_SOURCE` | LaibCatalog REST API (`https://laibcatalog.co.il/webapi/...`) | 10 | 4,549 | 593 | 100% reachable locally, 0 HTTP/FTP blocks |

**Verdict on A8 — All 5 active portals succeeded with 0 blocks from the local machine (timezone `IST` / `UTC+0200`); target-VPS check still required before M5:**
- As documented in the `il-supermarket-scraper` README, Cerberus (`publishedprices.co.il`) and several Israeli portals geo-block non-Israeli IPs. Local runs from Israel succeeded across HTTPS, Azure Blob SAS links, Cerberus FTP, and LaibCatalog API without Playwright/CAPTCHA triggers. Before provisioning the M5 VPS, run one probe from that server's IP as specified in SPEC Section 2 A8.

## A9. `Stores` XML Fields (Street Addresses vs. Coordinates)
| Chain | Latest `Stores` File | Header `LastUpdate` | SubChains | Stores | Observed `<Store>` Child Tags | Valid `<Address>` | `<City>` Values | Non-Zero `<ZIPCode>`/`<ZipCode>` | Coordinate Fields |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `SHUFERSAL` | `Stores7290027600007-000-20261127-020.xml` | `2026-11-27 02:01:19` | 11 | 418 | `StoreID`, `BikoretNo`, `StoreType`, `StoreName`, `Address`, `City`, `ZIPCode` | 416/418 (99.5%) | 416/418 numeric (0 `'0'`); e.g. '2530', '6400', '8300' | 411/418 (98.3%) | **NONE (0)** |
| `RAMI_LEVY` | `Stores7290058140886-000-20261127-050500.xml` | `2026-11-27 05:05:00.450` | 1 | 99 | `StoreID`, `BikoretNo`, `StoreType`, `StoreName`, `Address`, `City`, `ZIPCode` | 97/99 (98.0%) | 99/99 numeric (3 `'0'`); e.g. '3000', '3000', '3000' | 56/99 (56.6%) | **NONE (0)** |
| `YOHANANOF` | `Stores7290803800003-000-20261127-010000.xml` | `2026-11-27 01:00:00.280` | 1 | 51 | `StoreID`, `BikoretNo`, `StoreType`, `StoreName`, `Address`, `City`, `ZIPCode` | 25/51 (49.0%) | 51/51 numeric (51 `'0'`); e.g. '0', '0', '0' | 0/51 (0.0%) | **NONE (0)** |
| `OSHER_AD` | `Stores7290103152017-000-20261127-080500.xml` | `2026-11-27 08:05:00.970` | 1 | 24 | `StoreID`, `BikoretNo`, `StoreType`, `StoreName`, `Address`, `City`, `ZIPCode` | 24/24 (100.0%) | 24/24 numeric (0 `'0'`); e.g. '874', '3000', '9500' | 23/24 (95.8%) | **NONE (0)** |
| `VICTORY_NEW_SOURCE` | `Stores7290696200003-000-20261127060100-060100.xml` | `2026-06-17 12:46:03.000` | 1 | 70 | `StoreID`, `BikoretNo`, `StoreType`, `StoreName`, `Address`, `City`, `ZipCode` | 70/70 (100.0%) | 0/70 numeric (0 `'0'`); e.g. 'גן יבנה', 'גדרה', 'שדרות' | 68/70 (97.1%) | **NONE (0)** |

**Verdict on A9 — TRUE (zero coordinate fields in all 5 chains; plus `<City>` is a numeric code or `'0'` in 4 of 5 chains):**
- Every chain provides `<StoreID>`, `<BikoretNo>`, `<StoreType>`, `<StoreName>`, `<Address>`, `<City>`, and `<ZIPCode>`/`<ZipCode>`, and **none** provides latitude/longitude. External store geocoding via `data/store_coordinates.csv` (SPEC Section 11) is confirmed necessary.
- **Extra data-quality notes for M1/M2:** (a) Map numeric `<City>` codes using the official Israeli CBS (`למ"ס`) locality table (and fall back to `<StoreName>`/`<Address>` for `YOHANANOF`, where `<City>` is `'0'` on all 51 stores and 26 stores have `Address='unknown'`); (b) `SHUFERSAL` has 11 `<SubChain>`s (including BE pharmacies), so `(chain_id, sub_chain_id, store_code)` uniqueness in SPEC Section 4 is essential; (c) `VICTORY_NEW_SOURCE`'s `Stores` header `<LastUpdateDate>` is `2026-06-17` even though the file itself is published daily.

## 4. Data-Backed Recommendation of 3–4 Chains for v1
| Chain | Download / Parse Errors | Stores in XML | Barcodes (1 Store) | Barcodes (3 Stores) | `g`/`ml` Size Coverage | Operational & Data Assessment |
| --- | --- | --- | --- | --- | --- | --- |
| `SHUFERSAL` | 0 / 0 | 418 | 5,996 | 7,582 | 87.8% | Largest branch network (418 stores across 11 sub-chains), clean small deltas (med 12 items), 87.8% `g`/`ml` (99.5% total) deterministic size, untruncated product names; portal retains only latest 1 delta/store. |
| `RAMI_LEVY` | 0 / 0 | 99 | 13,911 | 15,520 | 74.9% | Major discounter (99 stores), 0 errors, hourly deltas retained intra-day, 74.9% `g`/`ml` (99.5% total, +UOM fallback) deterministic size; truncates `<ItemName>` to 20 chars & has legacy branch `039` files. |
| `YOHANANOF` | 0 / 0 | 51 | 10,996 | 12,006 | 80.0% | Mid-size discounter (51 stores), 0 errors, tiny hourly deltas (med 1 item), strong pairwise overlap (59.3% in Rami Levy, 48.6% in Victory), 80.0% `g`/`ml` (99.4% total) size; `Stores` `<City>` is `'0'` (26 `'unknown'` addresses) & 23 stale 2024–2025 files on FTP. |
| `OSHER_AD` | 0 / 0 | 24 | 5,784 | 6,973 | 81.8% | Major discounter (24 large branches), 0 errors, tiny hourly deltas + ~3h `PriceFull`, 81.8% `g`/`ml` size (+UOM fallback; 2,690 unit items have `Quantity=0.00`); heavy US/Kirkland imports (~10% 10–12 digit UPCs) lower cross-chain overlap. |
| `VICTORY_NEW_SOURCE` | 0 / 0 | 70 | 8,487 | 10,478 | 94.5% | 70 stores via LaibCatalog REST API, 0 errors, untruncated `<ItemName>` & Hebrew `<City>` in `Stores`, 94.5% `g`/`ml` (98.8% total) size, strong overlap (61.8% in Rami Levy, 62.9% in Yohananof); **caveat:** every hourly `Price` file is a full ~8,450-item catalog (~6.8 MB XML). |

### Recommended v1 Chain Selection

1. **Recommended 4-chain set (highest cross-chain barcode overlap + 100% reliability): `SHUFERSAL` + `RAMI_LEVY` + `YOHANANOF` + `VICTORY_NEW_SOURCE`**
   - **Why:** Ranks **#1 out of all 4-chain combinations** on both single-store overlap (**5,200 / 22,937 = 22.7%** of union in ≥3 chains; per-chain coverage: SHUFERSAL:51%, RAMI_LEVY:35%, YOHANANOF:46%, VICTORY_NEW_SOURCE:56%) and 3-store union overlap (**6,294 / 26,000 = 24.2%**; per-chain coverage: SHUFERSAL:53%, RAMI_LEVY:38%, YOHANANOF:50%, VICTORY_NEW_SOURCE:56%). Zero download or XML errors across all 4 chains, and `SHUFERSAL` + `VICTORY_NEW_SOURCE` supply untruncated Hebrew product names that compensate for Cerberus chains' 20-character `<ItemName>` truncation.
   - **Operational rule for `VICTORY_NEW_SOURCE`:** Because its `Price` files are full-catalog dumps, filter `Price` downloads strictly to `is_tracked = TRUE` store codes (`store_id` / `file_name_regex`) every 2–4 hours rather than ingesting all 70 branches hourly.
2. **Alternative 4-chain set (if the owner shops at Osher Ad or prefers tiny true-delta files only): `SHUFERSAL` + `RAMI_LEVY` + `YOHANANOF` + `OSHER_AD`**
   - Single-store ≥3-chain overlap is **3,805 / 23,580 = 16.1%** (per-chain: SHUFERSAL:46%, RAMI_LEVY:27%, YOHANANOF:34%, OSHER_AD:41%), with tiny delta payloads (<0.5 MB across all branches) and 3 shared Cerberus scrapers.
3. **Recommended 3-chain minimum set (if starting with 3 chains): `RAMI_LEVY` + `YOHANANOF` + `VICTORY_NEW_SOURCE`** — **4,336 / 20,629 = 21.0%** in all 3 chains (RAMI_LEVY:31%, YOHANANOF:39%, VICTORY_NEW_SOURCE:51%).
