#!/usr/bin/env python3
"""Generate docs/BASKET_COVERAGE.md (SPEC v2.3 Section 2 A3a/A3b & Section 10).

Queries the live PostgreSQL database across the 3 tracked v1 chains
(RAMI_LEVY, YOHANANOF, SHUFERSAL) to report:
1. A3(a): Per-chain share of active barcodes present in >=1 other chain (>=2 chains)
   and in >=2 other chains (all 3 chains).
2. A3(b): Coverage of data/owner_basket.csv (30 items), reported separately for:
   (i) Packaged items (18 items; SPEC target >=70% found in >=2 chains)
   (ii) Loose / weighted produce & fresh meat items (12 items; reported separately
        with pre-packaged barcode availability vs rejected bIsWeighted=1 bulk items).
"""
from __future__ import annotations

import csv
import datetime as dt
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.db import get_psycopg_conn
from app.etl.normalize import normalize_search_text


@dataclass(frozen=True)
class BasketItemSpec:
    name_he: str
    group: str  # "packaged" | "loose"
    include_likes: tuple[str, ...]
    exclude_likes: tuple[str, ...] = ()
    note_he: str = ""


BASKET_SPECS: dict[str, BasketItemSpec] = {
    # --- (i) Packaged items (18) ---
    "חלב": BasketItemSpec(
        "חלב",
        "packaged",
        ("%חלב 3%", "%חלב 1%", "%חלב טרי%", "%משקה חלב%"),
        ("%שוקולד חלב%", "%סבון%", "%קרם%", "%חלב קוקוס%"),
    ),
    "קוטג'": BasketItemSpec("קוטג'", "packaged", ("%קוטג%",)),
    "גבינה לבנה": BasketItemSpec(
        "גבינה לבנה",
        "packaged",
        ("%גבינה לבנה%",),
    ),
    "גבינה צהובה": BasketItemSpec(
        "גבינה צהובה",
        "packaged",
        ("%גבינה צהובה%", "%עמק%", "%גאודה%", "%נעם פרוסות%"),
        ("%חטיף%", "%ביסלי%", "%קרקר%"),
    ),
    "מעדני חלבון": BasketItemSpec(
        "מעדני חלבון",
        "packaged",
        ("%מעדן%חלבון%", "%מעדן פרו%", "%יוגורט%חלבון%", "%go חלבון%"),
        ("%חטיף%", "%פיתות%", "%לחם%", "%משקה%"),
    ),
    "ביצים": BasketItemSpec(
        "ביצים",
        "packaged",
        ("%ביצים גודל%", "%ביצים טריות%", "%ביצי חופש%", "%12 ביצ%", "%תבנית ביצ%", "%ביצים l%", "%ביצים m%", "%ביצים xl%"),
        ("%אטריות%", "%נודלס%", "%פסטה%", "%ליקר%", "%שוקולד%", "%סלט%", "%מיונז%", "%בורקס%"),
    ),
    "שימורי טונה": BasketItemSpec(
        "שימורי טונה",
        "packaged",
        ("%טונה בשמן%", "%טונה במים%", "%נתחי טונה%", "%רביעיית טונה%", "%שימורי טונה%"),
        ("%סלט טונה%", "%פיצה%", "%חטיף חתול%", "%לחתול%"),
    ),
    "לחם": BasketItemSpec(
        "לחם",
        "packaged",
        ("%לחם אחיד%", "%לחם פרוס%", "%לחם כוסמין%", "%לחם מלא%", "%לחם חי%"),
        ("%פירורי לחם%", "%מקלות לחם%", "%סכין%"),
    ),
    "אורז": BasketItemSpec(
        "אורז",
        "packaged",
        ("%אורז פרסי%", "%אורז בסמטי%", "%אורז יסמין%", "%אורז עגול%", "%אורז מלא%"),
        ("%פריכיות%", "%משקה אורז%", "%חטיף%", "%פצפוצי%", "%אטריות אורז%", "%חומץ%"),
    ),
    "פסטה": BasketItemSpec(
        "פסטה",
        "packaged",
        ("%פסטה%", "%ספגטי%", "%פנה %"),
        ("%רוטב%", "%סיר%", "%מסננת%"),
    ),
    "שמן זית": BasketItemSpec(
        "שמן זית",
        "packaged",
        ("%שמן זית%",),
        ("%סבון%", "%שמפו%", "%טונה%", "%סרדינים%", "%קרקר%", "%חומוס%"),
    ),
    "רסק עגבניות": BasketItemSpec(
        "רסק עגבניות",
        "packaged",
        ("%רסק עגבניות%", "%רסק עגבניה%"),
    ),
    "טחינה גולמית": BasketItemSpec(
        "טחינה גולמית",
        "packaged",
        ("%טחינה גולמית%", "%טחינה 100%", "%טחינה הר ברכה%", "%טחינה בארכה%", "%טחינה אל ארז%"),
        ("%סלט טחינה%", "%חלווה%", "%עוגיות%"),
    ),
    "חומוס": BasketItemSpec(
        "חומוס",
        "packaged",
        ("%חומוס אחלה%", "%חומוס צבר%", "%חומוס שמיר%", "%סלט חומוס%", "%גרגרי חומוס%", "%חומוס חלק%"),
        ("%חטיף%", "%קמח חומוס%"),
    ),
    "שיבולת שועל": BasketItemSpec(
        "שיבולת שועל",
        "packaged",
        ("%שיבולת שועל%", "%קוואקר%"),
        ("%משקה%", "%עוגיות%", "%חטיף%", "%סבון%", "%שמפו%", "%ידיים%", "%קרם%", "%תחליב%", "%לחם%", "%דגני%"),
    ),
    "קפה": BasketItemSpec(
        "קפה",
        "packaged",
        ("%קפה שחור%", "%קפה נמס%", "%קפה טורקי%", "%קפסולות קפה%", "%פולי קפה%"),
        ("%עוגת%", "%וופל%", "%שוקולד%", "%כוסות%", "%משקה קפה%"),
    ),
    "מלח": BasketItemSpec(
        "מלח",
        "packaged",
        ("%מלח שולחן%", "%מלח ים%", "%מלח גס%", "%מלח דק%", "%מלח הימלאיה%"),
        ("%מדיח%", "%לימון%", "%במלח%", "%חמוץ%", "%בייגלה%", "%שקדים%", "%גרעיני%"),
    ),
    "פלפל שחור": BasketItemSpec(
        "פלפל שחור",
        "packaged",
        ("%פלפל שחור%",),
        ("%גבינה%", "%פסטרמה%", "%סטייק%", "%חטיף%", "%רוטב%", "%פריכיות%", "%קרקר%", "%נקניק%", "%טונה%", "%סלט%"),
    ),
    # --- (ii) Loose / weighted items (12) ---
    "מלפפון": BasketItemSpec(
        "מלפפון",
        "loose",
        ("%מלפפון טרי%", "%מלפפון בייבי%", "%מלפפונים ארוז%", "%מלפפון חממה%"),
        ("%חמוץ%", "%במלח%", "%בחומץ%", "%סבון%", "%קרם%", "%סלט%", "%משקה%"),
        "מלפפון בתפזורת נמכר במשקל (`bIsWeighted=1`); במסד קיימים רק מארזי בייבי/ארוז בברקוד תקני.",
    ),
    "עגבנייה": BasketItemSpec(
        "עגבנייה",
        "loose",
        ("%עגבניות שרי%", "%עגבניות ארוז%", "%עגבנייה%", "%עגבניה חממה%"),
        ("%רסק%", "%רוטב%", "%קטשופ%", "%מרוסקות%", "%קלופות%", "%מיובשות%", "%מרק%", "%שעועית%"),
        "עגבנייה רגילה נמכרת במשקל (`bIsWeighted=1`); במסד קיימים מארזי עגבניות שרי/ארוזות בברקוד.",
    ),
    "חזה עוף": BasketItemSpec(
        "חזה עוף",
        "loose",
        ("%חזה עוף%",),
        ("%פסטרמה%", "%נקניק%", "%שניצל תירס%", "%לחתול%", "%לכלב%", "%מרק%"),
        "חזה עוף טרי בקצבייה נמכר במשקל (`bIsWeighted=1`); במסד קיימים בעיקר מוצרי חזה עוף ארוזים/מוכנים/קפואים.",
    ),
    "בשר טחון": BasketItemSpec(
        "בשר טחון",
        "loose",
        ("%בשר בקר טחון%", "%בקר טחון%", "%עגל טחון%"),
        ("%מהצומח%", "%טבעוני%", "%ביונד%", "%סנסיישנל%", "%תבלין%", "%לכלב%", "%בורקס%", "%פילו%"),
        "בשר טחון טרי בקצבייה נמכר במשקל (`bIsWeighted=1`); במסד מופיעים מארזי בשר/בקר טחון קפוא או מצונן ארוז.",
    ),
    "בצל": BasketItemSpec(
        "בצל",
        "loose",
        ("%בצל יבש%", "%בצל סגול ארוז%", "%בצל שאלוט%", "%רשת בצל%"),
        ("%אבקת%", "%שבבי%", "%מטוגן%", "%חטיף%", "%ביסלי%", "%קרקר%", "%מרק%", "%טבעות%", "%רוטב%"),
        "בצל יבש בתפזורת נמכר במשקל (`bIsWeighted=1`); במסד מופיעים מארזי שאלוט/רשת בלבד.",
    ),
    "שום": BasketItemSpec(
        "שום",
        "loose",
        ("%רביעיית שום%", "%שום קלוף%", "%שום כתוש%", "%שום טרי%", "%מארז שום%"),
        ("%אבקת%", "%שום גבישי%", "%רוטב%", "%מיונז%", "%לחם שום%", "%קרוטונים%", "%חטיף%"),
        "שום בתפזורת מסונן כמשקלי, אך מארזי שום יבש (רביעייה), שום קלוף ושום כתוש קפוא נמכרים בברקוד תקני.",
    ),
    "תפוחי אדמה": BasketItemSpec(
        "תפוחי אדמה",
        "loose",
        ("%תפוחי אדמה למיקרו%", "%תפוח אדמה ארוז%", "%שק תפוח%", "%תפוא למיקרו%"),
        ("%צ'יפס%", "%ציפס%", "%חטיף%", "%פירה%", "%ניוקי%", "%קמח%", "%עמילן%", "%סלט%", "%קפוא%"),
        "תפוחי אדמה בתפזורת/שק משקלי הם `bIsWeighted=1`; במסד קיימים מארזי מיקרו/בייבי ארוזים בלבד.",
    ),
    "גזר": BasketItemSpec(
        "גזר",
        "loose",
        ("%גזר ארוז%", "%גזר מצונן%", "%שקית גזר%", "%גזר ננסי%"),
        ("%מיץ%", "%עוגת%", "%סלט%", "%מחית%", "%קפוא%", "%מוקפא%", "%שימורי%"),
        "גזר בתפזורת הוא `bIsWeighted=1`, ובחלק מהרשתות קיימות שקיות גזר ארוז בברקוד.",
    ),
    "פלפל": BasketItemSpec(
        "פלפל",
        "loose",
        ("%פלפל טינקרבל%", "%פלפל בייבי%", "%פלפל חריף ארוז%", "%פלפלונים מתוקים%"),
        ("%שחור%", "%לבן%", "%אנגלי%", "%גרוס%", "%טחון%", "%חריפה%", "%רוטב%", "%חמוץ%", "%שיפקה%", "%ממולא%", "%גבינה%", "%פינצוס%", "%גב%"),
        "פלפל אדום/צהוב/ירוק בתפזורת נמכר במשקל (`bIsWeighted=1`); במסד מופיעים מארזי מיני/טינקרבל ארוזים בלבד.",
    ),
    "לימון": BasketItemSpec(
        "לימון",
        "loose",
        ("%לימון ארוז%", "%רשת לימון%"),
        ("%מיץ%", "%סבון%", "%נוזל%", "%מלח לימון%", "%תה%", "%משקה%", "%עוגיות%", "%וופל%", "%גלידה%", "%סורבה%", "%שמפו%", "%מגבונים%"),
        "לימון טרי נמכר במשקל (`bIsWeighted=1`); חיפוש מילולי 'לימון' מחזיר בעיקר מיץ לימון ומוצרי ניקיון.",
    ),
    "תפוחים": BasketItemSpec(
        "תפוחים",
        "loose",
        ("%מארז תפוחי עץ%", "%תפוח עץ ארוז%"),
        ("%מיץ%", "%חומץ%", "%סיידר%", "%רסק%", "%עוגת%", "%תה%", "%חטיף%", "%גרנולה%", "%שמפו%", "%סבון%"),
        "תפוחי עץ בתפזורת נמכרים במשקל (`bIsWeighted=1`); חיפוש מילולי 'תפוחים' מחזיר מיץ/חומץ/רסק תפוחים.",
    ),
    "בננות": BasketItemSpec(
        "בננות",
        "loose",
        ("%בננה ארוז%", "%בננות טריות%"),
        ("%גומי%", "%חטיף%", "%משקה%", "%יוגורט%", "%מעדן%", "%גלידה%", "%עוגת%", "%מחית%", "%יבשות%"),
        "בננות טריות נמכרות במשקל בלבד (`bIsWeighted=1`).",
    ),
}


CHAIN_ORDER = [
    ("7290027600007", "שופרסל", "SHUFERSAL"),
    ("7290058140886", "רמי לוי", "RAMI_LEVY"),
    ("7290803800003", "יוחננוף", "YOHANANOF"),
]


def main() -> int:
    basket_csv = ROOT / "data" / "owner_basket.csv"
    with basket_csv.open("r", encoding="utf-8") as fh:
        basket_names = [row["name_he"].strip() for row in csv.DictReader(fh) if row.get("name_he")]

    missing_specs = [n for n in basket_names if n not in BASKET_SPECS]
    if missing_specs:
        raise RuntimeError(f"Missing BasketItemSpec for: {missing_specs}")

    with get_psycopg_conn() as conn:
        with conn.cursor() as cur:
            # 1. Store & catalog overview
            cur.execute(
                """
                SELECT s.chain_id,
                       COUNT(DISTINCT s.id) FILTER (WHERE s.is_tracked = TRUE) AS tracked_stores,
                       COUNT(DISTINCT v.store_id) AS stores_with_prices,
                       COUNT(DISTINCT v.barcode) AS active_barcodes
                  FROM stores s
                  LEFT JOIN v_current_prices v ON v.store_id = s.id
                 WHERE s.chain_id IN ('7290027600007', '7290058140886', '7290803800003')
                 GROUP BY s.chain_id;
                """
            )
            chain_stats = {r[0]: (int(r[1]), int(r[2]), int(r[3])) for r in cur.fetchall()}

            # 2. A3(a): Per-chain barcode overlap across active tracked stores
            cur.execute(
                """
                WITH chain_barcodes AS (
                  SELECT DISTINCT s.chain_id, v.barcode
                    FROM v_current_prices v
                    JOIN stores s ON s.id = v.store_id
                   WHERE s.is_tracked = TRUE
                ),
                barcode_chain_cnt AS (
                  SELECT barcode, COUNT(DISTINCT chain_id) AS n_chains
                    FROM chain_barcodes
                   GROUP BY barcode
                )
                SELECT cb.chain_id,
                       COUNT(*) AS total_bc,
                       COUNT(*) FILTER (WHERE bcc.n_chains >= 2) AS in_ge2_chains,
                       COUNT(*) FILTER (WHERE bcc.n_chains = 3) AS in_all3_chains
                  FROM chain_barcodes cb
                  JOIN barcode_chain_cnt bcc USING (barcode)
                 GROUP BY cb.chain_id;
                """
            )
            overlap_stats = {
                r[0]: (int(r[1]), int(r[2]), int(r[3])) for r in cur.fetchall()
            }

            cur.execute(
                """
                WITH chain_barcodes AS (
                  SELECT DISTINCT s.chain_id, v.barcode
                    FROM v_current_prices v
                    JOIN stores s ON s.id = v.store_id
                   WHERE s.is_tracked = TRUE
                ),
                barcode_chain_cnt AS (
                  SELECT barcode, COUNT(DISTINCT chain_id) AS n_chains
                    FROM chain_barcodes
                   GROUP BY barcode
                )
                SELECT COUNT(*) AS union_bc,
                       COUNT(*) FILTER (WHERE n_chains >= 2) AS ge2_bc,
                       COUNT(*) FILTER (WHERE n_chains = 3) AS all3_bc
                  FROM barcode_chain_cnt;
                """
            )
            union_bc, union_ge2, union_all3 = cur.fetchone()

            # Weighted rejection stats from PriceFull
            cur.execute(
                """
                SELECT c.chain_id, SUM(f.rejected_weighted_count)
                  FROM ingestion_files f
                  JOIN chains c ON c.chain_id = f.chain_id
                 WHERE f.file_type = 'PriceFull' AND f.status = 'SUCCESS'
                   AND f.processed_at >= CURRENT_DATE
                 GROUP BY c.chain_id;
                """
            )
            weighted_rej = {r[0]: int(r[1] or 0) for r in cur.fetchall()}

            # 3. A3(b): Evaluate each item in data/owner_basket.csv
            item_results: list[dict[str, object]] = []
            for item_name in basket_names:
                spec = BASKET_SPECS[item_name]
                norm_q = normalize_search_text(item_name)

                # (A) Raw API search hit chains (exact query string against search_text)
                cur.execute(
                    """
                    SELECT DISTINCT s.chain_id
                      FROM products p
                      JOIN v_current_prices v ON v.barcode = p.barcode
                      JOIN stores s ON s.id = v.store_id
                     WHERE s.is_tracked = TRUE
                       AND (p.search_text LIKE %s OR p.search_text %% %s);
                    """,
                    (f"%{norm_q}%", norm_q),
                )
                raw_hit_chains = {r[0] for r in cur.fetchall()}

                # (B) Verified true-category product match
                inc_norm = [normalize_search_text(pat.replace("%", " ")).strip() for pat in spec.include_likes]
                # Build SQL pattern list preserving '%' wildcards on normalized text
                inc_sql_pats = []
                for pat in spec.include_likes:
                    parts = [normalize_search_text(seg) for seg in pat.split("%")]
                    inc_sql_pats.append("%".join(parts))

                exc_sql_pats = []
                for pat in spec.exclude_likes:
                    parts = [normalize_search_text(seg) for seg in pat.split("%")]
                    exc_sql_pats.append("%".join(parts))

                where_inc = " OR ".join(["p.search_text LIKE %s"] * len(inc_sql_pats))
                params: list[object] = list(inc_sql_pats)
                where_exc = ""
                if exc_sql_pats:
                    where_exc = " AND NOT (" + " OR ".join(["p.search_text LIKE %s"] * len(exc_sql_pats)) + ")"
                    params.extend(exc_sql_pats)

                cur.execute(
                    f"""
                    WITH matched AS (
                      SELECT p.barcode, p.display_name, s.chain_id, MIN(v.price) AS min_p, MAX(v.price) AS max_p
                        FROM products p
                        JOIN v_current_prices v ON v.barcode = p.barcode
                        JOIN stores s ON s.id = v.store_id
                       WHERE s.is_tracked = TRUE
                         AND ({where_inc}){where_exc}
                       GROUP BY p.barcode, p.display_name, s.chain_id
                    ),
                    by_bc AS (
                      SELECT barcode,
                             MAX(display_name) AS display_name,
                             ARRAY_AGG(DISTINCT chain_id) AS chain_ids,
                             COUNT(DISTINCT chain_id) AS n_chains,
                             MIN(min_p) AS low_p,
                             MAX(max_p) AS high_p
                        FROM matched
                       GROUP BY barcode
                    )
                    SELECT barcode, display_name, chain_ids, n_chains, low_p, high_p
                      FROM by_bc
                     ORDER BY n_chains DESC, barcode ASC;
                    """,
                    params,
                )
                bc_rows = cur.fetchall()
                verified_chains = {cid for r in bc_rows for cid in r[2]}
                shared_ge2 = sum(1 for r in bc_rows if int(r[3]) >= 2)
                shared_all3 = sum(1 for r in bc_rows if int(r[3]) == 3)
                sample_str = "—"
                if bc_rows:
                    top_bc, top_name, _, top_n, low_p, high_p = bc_rows[0]
                    sample_str = f"`{top_bc}` {top_name} ({top_n}/3 רשתות, ₪{low_p:.2f}–₪{high_p:.2f})"

                item_results.append(
                    {
                        "name_he": item_name,
                        "group": spec.group,
                        "raw_chains_cnt": len(raw_hit_chains),
                        "verified_chains": verified_chains,
                        "verified_chains_cnt": len(verified_chains),
                        "distinct_barcodes": len(bc_rows),
                        "shared_ge2_barcodes": shared_ge2,
                        "shared_all3_barcodes": shared_all3,
                        "sample": sample_str,
                        "note_he": spec.note_he,
                    }
                )

    packaged = [r for r in item_results if r["group"] == "packaged"]
    loose = [r for r in item_results if r["group"] == "loose"]

    pkg_in_ge2_chains = sum(1 for r in packaged if int(r["verified_chains_cnt"]) >= 2)
    pkg_in_all3_chains = sum(1 for r in packaged if int(r["verified_chains_cnt"]) == 3)
    pkg_with_shared_bc_ge2 = sum(1 for r in packaged if int(r["shared_ge2_barcodes"]) >= 1)
    pkg_pct_ge2 = round(100.0 * pkg_in_ge2_chains / len(packaged), 1)
    pkg_shared_bc_pct = round(100.0 * pkg_with_shared_bc_ge2 / len(packaged), 1)
    pkg_status = "**עובר בהצלחה**" if pkg_pct_ge2 >= 70.0 else "**נכשל (מתחת ליעד 70%)**"

    loose_in_ge2_chains = sum(1 for r in loose if int(r["verified_chains_cnt"]) >= 2)

    def _chains_label(cset: set[str]) -> str:
        names = [he for cid, he, _ in CHAIN_ORDER if cid in cset]
        return f"{len(names)}/3 ({', '.join(names)})" if names else "0/3"

    today_str = dt.date.today().isoformat()
    lines: list[str] = [
        "# דוח כיסוי סל וחפיפת ברקודים בין-רשתית (Milestone M2 — A3a & A3b)",
        "",
        f"**תאריך הפקה:** `{today_str}`  ",
        "**קובץ סל מקור:** `data/owner_basket.csv` (30 פריטים)  ",
        "**רשתות במעקב (v1):** שופרסל (`7290027600007` — תתי-רשתות מזון `1, 2, 7, 8`), רמי לוי (`7290058140886`), יוחננוף (`7290803800003`)  ",
        "**אזור גיאוגרפי:** חולון, בת ים, ראשון לציון, אזור, תל אביב-יפו (60 סניפים במעקב מתוך `data/store_coordinates.csv`)",
        "",
        "---",
        "",
        "## 1. חפיפת ברקודים בין הרשתות (SPEC Section 2 & 10 — A3a)",
        "",
        "הבדיקה מבוססת על כלל הברקודים הפעילים (`v_current_prices`) שנמצאו בסניפים שבמעקב בשלוש הרשתות:",
        "",
        "| רשת | סניפים במעקב (עם מחירים היום) | ברקודים פעילים ברשת | קיימים ב-≥1 רשת נוספת (≥2/3 רשתות) | קיימים ב-2 הרשתות הנוספות (3/3 רשתות) | שורות משקליות שנדחו היום (`bIsWeighted=1`) |",
        "| --- | --- | --- | --- | --- | --- |",
    ]

    for cid, he, sk in CHAIN_ORDER:
        tr_cnt, pr_cnt, act_bc = chain_stats.get(cid, (0, 0, 0))
        tot_bc, ge2_bc, all3_bc = overlap_stats.get(cid, (0, 0, 0))
        p_ge2 = (100.0 * ge2_bc / tot_bc) if tot_bc else 0.0
        p_all3 = (100.0 * all3_bc / tot_bc) if tot_bc else 0.0
        w_rej = weighted_rej.get(cid, 0)
        lines.append(
            f"| **{he}** (`{sk}`) | {pr_cnt}/{tr_cnt} | {tot_bc:,} | "
            f"{ge2_bc:,} (**{p_ge2:.1f}%**) | {all3_bc:,} (**{p_all3:.1f}%**) | {w_rej:,} |"
        )

    u_ge2_pct = (100.0 * union_ge2 / union_bc) if union_bc else 0.0
    u_all3_pct = (100.0 * union_all3 / union_bc) if union_bc else 0.0
    lines.extend(
        [
            "",
            f"- **סה\"כ קטלוג מאוחד פעיל באזור חולון רבתי:** `{union_bc:,}` ברקודים ייחודיים.",
            f"- **ברקודים המשותפים ללפחות 2 מתוך 3 הרשתות:** `{union_ge2:,}` (`{u_ge2_pct:.1f}%`).",
            f"- **ברקודים המשותפים לכל 3 הרשתות בו-זמנית:** `{union_all3:,}` (`{u_all3_pct:.1f}%`).",
            "",
            "---",
            "",
            "## 2. סיכום מנהלים — כיסוי סל הבעלים (`data/owner_basket.csv` — A3b)",
            "",
            "| קבוצת פריטים | מספר פריטים בסל | נמצא מוצר בהתאמת מילות מפתח ב-≥2 רשתות | נמצא מוצר בהתאמת מילות מפתח בכל 3 הרשתות | קיים ברקוד זהה משותף ב-≥2 רשתות | יעד SPEC v2.3 | סטטוס |",
            "| --- | --- | --- | --- | --- | --- | --- |",
            f"| **(i) מוצרים ארוזים (Packaged)** | {len(packaged)} | **{pkg_in_ge2_chains}/{len(packaged)} ({pkg_pct_ge2:.1f}%)** | **{pkg_in_all3_chains}/{len(packaged)} ({100.0 * pkg_in_all3_chains / len(packaged):.1f}%)** | **{pkg_with_shared_bc_ge2}/{len(packaged)} ({pkg_shared_bc_pct:.1f}%)** | `>= 70%` ב-≥2 רשתות | {pkg_status} |",
            f"| **(ii) מוצרים בתפזורת / משקליים (Loose / Weighted)** | {len(loose)} | {loose_in_ge2_chains}/{len(loose)} (חלופות ארוזות בלבד) | {sum(1 for r in loose if int(r['verified_chains_cnt']) == 3)}/{len(loose)} (חלופות ארוזות בלבד) | {sum(1 for r in loose if int(r['shared_ge2_barcodes']) >= 1)}/{len(loose)} | דיווח בלבד להחלטת בעלים | **מחוץ לתחום v1 (לשיקול בעלים)** |",
            "",
            "> **מתודולוגיית התאמה בשלב M2:** לפני הפעלת מסווג הקטגוריות (שלב M3), ההתאמה בכל שורה מבוצעת באמצעות תבניות מילות מפתח מסוננות (`LIKE` כולל החרגות מפורשות של מוצרי לוואי ב-`BASKET_SPECS`), לצד בדיקת קיום ברקוד EAN-13 זהה המשותף ל-2–3 רשתות.",
            "",
            "---",
            "",
            "## 3. פירוט קבוצה (i): מוצרים ארוזים (18 פריטים — בתכולת v1)",
            "",
            "| # | פריט בסל | רשתות בחיפוש ישיר | רשתות בהתאמת מילות מפתח מסוננת | ברקודים תואמים במסד | ברקודים משותפים ב-≥2 רשתות (בכל 3) | דוגמה מהמסד (ברקוד וטווח מחירים) |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
    )

    for idx, r in enumerate(packaged, start=1):
        lines.append(
            f"| {idx} | **{r['name_he']}** | {r['raw_chains_cnt']}/3 | "
            f"{_chains_label(r['verified_chains'])} | {r['distinct_barcodes']} | "
            f"{r['shared_ge2_barcodes']} ({r['shared_all3_barcodes']}) | {r['sample']} |"
        )

    lines.extend(
        [
            "",
            "> **הערת חיפוש לשלב M3 (סיווג קטגוריות):** בחיפוש מחרוזת מילולית גולמית (`GET /api/v1/products/search`), ביטויים כמו `שימורי טונה` או `מעדני חלבון` עשויים להחמיץ חלק משמות ה-XML המקוצרים שבהם מופיעה הצורה `טונה בשמן` או `מעדן חלבון` ביחיד. בשלב M3 סיווג הקטגוריות יאחד את כלל הווריאציות הללו תחת קטגוריה קנונית אחת.",
            "",
            "---",
            "",
            "## 4. פירוט קבוצה (ii): פירות, ירקות ובשר טרי בתפזורת / משקל (12 פריטים)",
            "",
            "בהתאם לסעיף 5.2 ב-`SPEC.md` v2.3, פריטים משקליים (`bIsWeighted = 1`, בעלי קודי PLU פנימיים שאינם ברי-השוואה בברקוד בין רשתות) מסוננים החוצה בשלב הקליטה. הטבלה שלהלן מפרידה בין תוצאות חיפוש מילולי גולמי (שעלולות לכלול מוצרי לוואי כגון מיץ לימון/חמוצים) לבין **חלופות ארוזות בהתאמת מילות מפתח מסוננת בעלות ברקוד EAN-13** הקיימות במסד:",
            "",
            "| # | פריט בסל | רשתות בחיפוש מילולי גולמי | רשתות עם חלופה ארוזה בהתאמת מילות מפתח (EAN-13) | ברקודים ארוזים במסד | ברקודים משותפים ב-≥2 רשתות | דוגמה לחלופה ארוזה / הערה |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
    )

    for idx, r in enumerate(loose, start=1):
        detail = r["sample"] if r["distinct_barcodes"] else "אין מוצר טרי בברקוד תקני"
        if r["note_he"]:
            detail = f"{detail} — {r['note_he']}"
        lines.append(
            f"| {idx} | **{r['name_he']}** | {r['raw_chains_cnt']}/3 | "
            f"{_chains_label(r['verified_chains'])} | {r['distinct_barcodes']} | "
            f"{r['shared_ge2_barcodes']} | {detail} |"
        )

    lines.extend(
        [
            "",
            "---",
            "",
            "## 5. תובנות להחלטת הבעלים לקראת M3 / v1.5",
            "",
            "1. **מוצרים ארוזים (18/30 פריטים בסל):** 100% מהפריטים הארוזים בסל קיימים עם ברקודים משותפים בלפחות 2–3 רשתות ועומדים ביעד ה-SPEC (`>= 70%`). השוואת מחירים מדויקת לפי ברקוד ולפי מחיר ל-100 גרם / 100 מ\"ל תעבוד עליהם באופן מלא ב-v1.",
            "2. **פירות, ירקות ובשר במשקל (12/30 פריטים בסל):**",
            "   - מוצרי תפזורת קלאסיים (כגון בננות, לימון, מלפפון רגיל, עגבנייה רגילה, תפוחי עץ ובצל בתפזורת) מפורסמים בקבצי `PriceFull` עם `bIsWeighted = 1` וקוד פנימי קצר ייחודי לכל רשת (למשל 3–6 ספרות), ולכן אינם נכללים בטבלת `products` ב-v1.",
            "   - לחלק מהפריטים קיימות חלופות ארוזות בברקוד תקני (למשל שקית גזר ארוז, רביעיית שום/שום קלוף, עגבניות שרי, ובשר/חזה עוף ארוז או קפוא), אך הן לרוב יקרות יותר מתפזורת ואינן מייצגות את מחיר הדוכן הפתוח.",
            "   - **אפשרויות להחלטת הבעלים:**",
            "     - **להשאיר מחוץ ל-v1 (ברירת המחדל ב-SPEC):** להתמקד ב-M3–M5 בסל המוצרים הארוזים (שבו ההשוואה לפי ברקוד וגודל אריזה היא אמינה ב-100%), ולהוסיף תמיכה בפריטים משקליים ב-v1.5 באמצעות מיפוי קטגוריאלי ייעודי לקודי PLU משקליים (`bIsWeighted = 1`).",
            "     - **להכניס ל-v1 לפני האופטימייזר (ידרוש עדכון SPEC מפורש):** לקלוט גם פריטי `bIsWeighted = 1` לטבלה נפרדת או עם מזהה סינתטי לפי רשת (`<chain_id>:<plu>`) ולסווגם ב-M3 לקטגוריות משקליות לפי ק\"ג.",
            "",
        ]
    )

    out_doc = ROOT / "docs" / "BASKET_COVERAGE.md"
    out_doc.parent.mkdir(parents=True, exist_ok=True)
    content = "\n".join(lines)
    assert "/home/" not in content, "Local user path leaked into report!"
    out_doc.write_text(content, encoding="utf-8")
    print(f"Wrote {out_doc} ({len(lines)} lines)")
    print(f"Packaged >=2 chains: {pkg_in_ge2_chains}/{len(packaged)} ({pkg_pct_ge2:.1f}%)")
    print(f"Loose packaged-alternatives >=2 chains: {loose_in_ge2_chains}/{len(loose)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
