"""Milestone M3 product classification engine (SPEC v2.3 Sections 0, 5.4 & 6):

1. High-Precision Deterministic Pre-Classifier (`classify_deterministic_products`):
   - Zero-cost layer using normalized Hebrew/English head-noun/keyword rules, brand dictionary,
     explicit negative exclusions, unit-compatibility gating, and multi-rule ambiguity rejection.
   - Marks unambiguous matches `classification_status = 'DONE'`, `classification_source = 'DETERMINISTIC'`,
     `confidence_score = 1.00`, and updates `search_text`. Leaves ambiguous items `PENDING`.
   - Never overwrites `classification_source == 'MANUAL'`.

2. Generic OpenAI-Compatible LLM Classifier (`classify_pending_products`):
   - Configured strictly via `.env` (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_BATCH_SIZE`,
     `LLM_RPM_LIMIT`, `LLM_ENRICHMENT_VERSION`). Never hardcodes model names or API keys.
   - Prioritizes active products in `v_current_prices` (multi-chain barcodes first) before inactive items,
     with `active_only=True` by default for Free Tier quota efficiency.
   - Enforces closed category taxonomy (`categories` table) and closed 8-key explicit attribute schema.
   - Handles partial batch responses gracefully (commits valid items, leaves missing items `PENDING`),
     proactive RPM pacing, exponential backoff on `429`/`5xx`, and per-batch DB commits so hitting a daily
     Free Tier RPD cap exits cleanly and resumes where it left off.
"""
from __future__ import annotations

import json
import logging
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx
import psycopg
from pydantic import BaseModel, ValidationError

from app.config import Settings, get_settings
from app.etl.loader import seed_categories_from_csv
from app.etl.normalize import normalize_search_text, strip_promo_markers

logger = logging.getLogger(__name__)

# Callable signature: (system_prompt, user_prompt_json) -> raw_json_text
LLMProviderCallable = Callable[[str, str], str]

ALLOWED_ATTRIBUTE_KEYS: tuple[str, ...] = (
    "fat_percent",
    "sugar_free",
    "gluten_free",
    "lactose_free",
    "organic",
    "whole_grain",
    "flavor",
    "diet_type",
)
ALLOWED_ATTRIBUTE_KEY_SET: frozenset[str] = frozenset(ALLOWED_ATTRIBUTE_KEYS)

TRANSIENT_HTTP_STATUSES: frozenset[int] = frozenset({408, 429, 500, 502, 503, 504})


class RateLimitOrTransientLLMError(RuntimeError):
    """Raised when a batch exhausts retries on HTTP 429 / 5xx / network timeout so prior batches stay committed
    and remaining items stay PENDING for clean resumption."""


class ClassifiedItemPayload(BaseModel):
    barcode: str
    brand: str | None = None
    category_slug: str
    attributes: dict[str, Any] | None = None
    confidence_score: float


@dataclass(frozen=True)
class DeterministicCategoryRule:
    category_slug: str
    allowed_units: frozenset[str]
    positive_patterns: tuple[re.Pattern[str], ...]
    negative_patterns: tuple[re.Pattern[str], ...] = ()


def _rx(*patterns: str) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(p, re.IGNORECASE) for p in patterns)


# High-precision Israeli consumer brand dictionary: (normalized_alias_pattern, canonical_brand_he)
# Ordered longest-first so multi-word brands ("הד אנד שולדרס", "מי עדן") match before shorter tokens.
_BRAND_ENTRIES: tuple[tuple[str, str], ...] = (
    ("הד אנד שולדרס", "הד אנד שולדרס"),
    ("head shoulders", "הד אנד שולדרס"),
    ("משק צוריאל", "משק צוריאל"),
    ("טירת צבי", "טירת צבי"),
    ("יד מרדכי", "יד מרדכי"),
    ("עץ הזית", "עץ הזית"),
    ("סאן בנדטו", "סאן בנדטו"),
    ("קוקה קולה", "קוקה קולה"),
    ("coca cola", "קוקה קולה"),
    ("מי עדן", "מי עדן"),
    ("עין גדי", "עין גדי"),
    ("הר ברכה", "הר ברכה"),
    ("אל ארז", "אל ארז"),
    ("וילי פוד", "וילי פוד"),
    ("ריאו מרה", "ריאו מרה"),
    ("rio mare", "ריאו מרה"),
    ("עוף טוב", "עוף טוב"),
    ("מאמא עוף", "מאמא עוף"),
    ("פיוז טי", "פיוז טי"),
    ("fuze tea", "פיוז טי"),
    ("אורל בי", "אורל-בי"),
    ("oral b", "אורל-בי"),
    ("שמורת טבע", "שמורת טבע"),
    ("רמי לוי", "רמי לוי"),
    ("שופרסל", "שופרסל"),
    ("יוחננוף", "יוחננוף"),
    ("תפוציפס", "תפוצ'יפס"),
    ("סטארקיסט", "סטארקיסט"),
    ("starkist", "סטארקיסט"),
    ("פילטונה", "פילטונה"),
    ("זוגלובק", "זוגלובק"),
    ("סנפרוסט", "סנפרוסט"),
    ("יטבתה", "יטבתה"),
    ("שטראוס", "שטראוס"),
    ("אקטיביה", "אקטיביה"),
    ("דנונה", "דנונה"),
    ("מילקי", "מילקי"),
    ("תנובה", "תנובה"),
    ("נפוליאון", "נפוליאון"),
    ("פילדלפיה", "פילדלפיה"),
    ("דוידוביץ", "דוידוביץ"),
    ("ויסוצקי", "ויסוצקי"),
    ("ליפטון", "ליפטון"),
    ("נסקפה", "נסקפה"),
    ("nescafe", "נסקפה"),
    ("לנדוור", "לנדוור"),
    ("גייקובס", "ג'ייקובס"),
    ("jacobs", "ג'ייקובס"),
    ("נביעות", "נביעות"),
    ("שוופס", "שוופס"),
    ("schweppes", "שוופס"),
    ("ספרייט", "ספרייט"),
    ("פאנטה", "פאנטה"),
    ("פריגת", "פריגת"),
    ("ספרינג", "ספרינג"),
    ("תפוזינה", "תפוזינה"),
    ("אלפרו", "אלפרו"),
    ("alpro", "אלפרו"),
    ("קרלסברג", "קרלסברג"),
    ("טובורג", "טובורג"),
    ("היינקן", "היינקן"),
    ("גולדסטאר", "גולדסטאר"),
    ("פרינגלס", "פרינגלס"),
    ("דוריטוס", "דוריטוס"),
    ("במבה", "אסם"),
    ("ביסלי", "אסם"),
    ("פרפקטו", "אסם"),
    ("ברילה", "ברילה"),
    ("barilla", "ברילה"),
    ("היינץ", "היינץ"),
    ("heinz", "היינץ"),
    ("הלמנס", "הלמנס"),
    ("קנור", "קנור"),
    ("בארכה", "בארכה"),
    ("אנגל", "אנג'ל"),
    ("ברמן", "ברמן"),
    ("לחמי", "לחמי"),
    ("מטרנה", "מטרנה"),
    ("סימילאק", "סימילאק"),
    ("נוטרילון", "נוטרילון"),
    ("האגיס", "האגיס"),
    ("huggies", "האגיס"),
    ("פמפרס", "פמפרס"),
    ("pampers", "פמפרס"),
    ("טיטולים", "טיטולים"),
    ("פיירי", "פיירי"),
    ("fairy", "פיירי"),
    ("אריאל", "אריאל"),
    ("פרסיל", "פרסיל"),
    ("ניקול", "ניקול"),
    ("ליסטרין", "ליסטרין"),
    ("listerine", "ליסטרין"),
    ("קולגייט", "קולגייט"),
    ("colgate", "קולגייט"),
    ("אלמקס", "אלמקס"),
    ("ניוואה", "ניוואה"),
    ("nivea", "ניוואה"),
    ("פנטן", "פנטן"),
    ("פינוק", "פינוק"),
    ("מילקה", "מילקה"),
    ("אוראו", "אוראו"),
    ("קינדר", "קינדר"),
    ("יחיעם", "יחיעם"),
    ("טבעול", "טבעול"),
    ("סוגת", "סוגת"),
    ("עלית", "עלית"),
    ("תלמה", "תלמה"),
    ("אחלה", "אחלה"),
    ("צבר", "צבר"),
    ("שמיר", "שמיר"),
    ("מולר", "מולר"),
    ("אסם", "אסם"),
    ("טרה", "טרה"),
    ("סנו", "סנו"),
    ("פפסי", "פפסי"),
    ("דאב", "דאב"),
    ("dove", "דאב"),
    ("גד", "גד"),
)

_COMPILED_BRAND_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(rf"(?:^|\s){re.escape(alias)}(?:\s|$)"), canonical)
    for alias, canonical in _BRAND_ENTRIES
)

# Importers/distributors that should NOT be copied directly as consumer brand when no brand matched in name
_PURE_IMPORTER_SUBSTRINGS: tuple[str, ...] = (
    "דיפלומט",
    "שסטוביץ",
    "ליימן שליסל",
    "יוניליוור",
    "החברה המרכזית",
    "פרוקטר",
    "קימברלי",
    "מפיצים",
    "יבוא",
    "שיווק",
    "סחר",
)

DETERMINISTIC_CATEGORY_RULES: tuple[DeterministicCategoryRule, ...] = (
    DeterministicCategoryRule(
        category_slug="dairy_milk",
        allowed_units=frozenset({"ml"}),
        positive_patterns=_rx(
            r"^חלב(?:\s|$)",
            r"(?:^|\s)חלב\s+(?:טרי|עמיד|מפוסטר|דל\s+לקטוז|נטול\s+לקטוז|ללא\s+לקטוז|מועשר|תנובה|טרה|יטבתה)(?:\s|$)",
        ),
        negative_patterns=_rx(
            r"שוקולד",
            r"קוקוס",
            r"סויה",
            r"שקדים|שקד",
            r"שיבולת",
            r"אורז",
            r"אגוז|לוז",
            r"עיזים|עזים|כבשים",
            r"רויון|אשל|לבן|יוגורט|קפיר",
            r"סבון|שמפו|מרכך|תחליב|קרם|מגבוני|רחצה",
            r"עוגיות|עוגת|עוגה|ופל|חטיף|קרקר|ביסקוויט",
            r"מרוכז|אבקת",
            r"מעדן|גלידה|שלגון|שוקו|בטעם|וניל|בננה|קפה|קרמל",
        ),
    ),
    DeterministicCategoryRule(
        category_slug="dairy_cottage",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(r"(?:^|\s)קוטג(?:\s|$)"),
        negative_patterns=_rx(r"עוגת|עוגה|פשטיד|בורקס|חטיף|קרקר"),
    ),
    DeterministicCategoryRule(
        category_slug="dairy_white_cheese",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"(?:^|\s)גבינה\s+לבנה(?:\s|$)",
            r"(?:^|\s)גבינת\s+סקי(?:\s|$)",
        ),
        negative_patterns=_rx(r"שמנת|בולגרית|צפתית|צהובה|פטה|עוגת|עוגה|בורקס|קרקר|חטיף|טבעוני"),
    ),
    DeterministicCategoryRule(
        category_slug="dairy_cream_salty_cheese",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"(?:^|\s)גבינת\s+שמנת(?:\s|$)",
            r"(?:^|\s)גבינה\s+(?:בולגרית|צפתית)(?:\s|$)",
            r"(?:^|\s)(?:בולגרית|צפתית)\s+(?:גד|פיראוס|תנובה|משק\s+צוריאל|\d+\s*%)",
            r"(?:^|\s)לאבנה(?:\s|$)",
        ),
        negative_patterns=_rx(r"עוגת|עוגה|בורקס|פיצה|פסטה|רוטב|חטיף|קרקר|ביסלי|מאפה|טבעוני"),
    ),
    DeterministicCategoryRule(
        category_slug="dairy_yellow_cheese",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"(?:^|\s)גבינה\s+צהובה(?:\s|$)",
            r"(?:^|\s)גבינת\s+(?:עמק|גלבוע|גאודה|מוצרלה|פרמזן|קשקבל|אדם)(?:\s|$)",
        ),
        negative_patterns=_rx(r"פיצה|בורקס|פסטה|רוטב|מאפה|חטיף|קרקר|טוסט|טבעוני|שמנת|לבנה"),
    ),
    DeterministicCategoryRule(
        category_slug="dairy_protein_pudding",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"(?:^|\s)(?:מעדן|יוגורט)\s+.*(?:חלבון|פרו|pro)(?:\s|$)",
            r"(?:^|\s)(?:דנונה\s+פרו|יופלה\s+גו|go\s+יוגורט|מולר\s+פרו)(?:\s|$)",
        ),
        negative_patterns=_rx(r"חטיף|אבקת|גלידה|שלגון|שוקולד|דגני|גרנולה"),
    ),
    DeterministicCategoryRule(
        category_slug="dairy_yogurt_desserts",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^(?:יוגורט|אשל|גיל|מילקי|באדי|גמדים|אקטיביה|דנונה)(?:\s|$)",
            r"(?:^|\s)מעדן\s+חלב(?:\s|$)",
        ),
        negative_patterns=_rx(
            r"חלבון|פרו|pro|go",
            r"סויה|קוקוס|שקדים|טבעוני",
            r"חטיף|שוקולד|גלידה|שלגון|עוגיות|קרקר|רוטב|משקה",
        ),
    ),
    DeterministicCategoryRule(
        category_slug="dairy_butter_cream",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^חמאה(?:\s|$)",
            r"(?:^|\s)חמאה\s+(?:תנובה|טרה|לופק|מלוחה|ללא\s+מלח|הולנדית|צרפתית)(?:\s|$)",
            r"^(?:מרגרינה|מזולה|מחמאה)(?:\s|$)",
        ),
        negative_patterns=_rx(
            r"בוטנים|שקדים|קשיו|אגוז|שיאה|גוף|קקאו",
            r"עוגיות|עוגה|קרקר|פופקורן|בורקס|קרואסון|מלאווח|גחנון|בצק|חטיף",
        ),
    ),
    DeterministicCategoryRule(
        category_slug="eggs",
        allowed_units=frozenset({"unit"}),
        positive_patterns=_rx(
            r"^ביצים(?:\s|$)",
            r"(?:^|\s)(?:ביצים\s+טריות|ביצי\s+חופש|ביצים\s+אורגניות|תבנית\s+ביצים)(?:\s|$)",
        ),
        negative_patterns=_rx(r"שוקולד|קינדר|אטריות|סלט|מיונז|ליקר|גומי|סוכריות"),
    ),
    DeterministicCategoryRule(
        category_slug="canned_tuna_fish",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^טונה(?:\s|$)",
            r"(?:^|\s)(?:שימורי\s+טונה|נתחי\s+טונה|טונה\s+בשמן|טונה\s+במים|סטארקיסט\s+טונה|פילטונה|ריאו\s+מרה\s+טונה)(?:\s|$)",
            r"^(?:סרדינים|אנשובי)(?:\s|$)",
        ),
        negative_patterns=_rx(r"סלט\s+טונה|פיצה|סנדוויץ|כריך|מאפה|חתול|לחתול|כלב"),
    ),
    DeterministicCategoryRule(
        category_slug="canned_tomatoes_paste",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"(?:^|\s)רסק\s+עגבניות(?:\s|$)",
            r"^(?:עגבניות\s+מרוסקות|עגבניות\s+מקולפות|עגבניות\s+חתוכות)(?:\s|$)",
        ),
        negative_patterns=_rx(r"קטשופ|מרק|שעועית|טונה|דג|חטיף|פסטה|פיצה"),
    ),
    DeterministicCategoryRule(
        category_slug="canned_vegetables_pickles",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^(?:מלפפונים\s+במלח|מלפפונים\s+בחומץ|מלפפון\s+חמוץ|זיתים\s+ירוקים|זיתים\s+שחורים|זיתי\s+קלמטה|תירס\s+מתוק)(?:\s|$)",
        ),
        negative_patterns=_rx(r"קפוא|סנפרוסט|שמן\s+זית|ממרח|סלט|קרקר|חטיף"),
    ),
    DeterministicCategoryRule(
        category_slug="bakery_bread",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^(?:לחם|חלה|פיתות|פיתה|לחמניות|לחמניה)(?:\s|$)",
        ),
        negative_patterns=_rx(r"פירורי|קרקר|פריכיות|עוגת|עוגה|קפוא|סכין|קופסת|חטיף|שום\s+קפוא"),
    ),
    DeterministicCategoryRule(
        category_slug="grains_rice",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^אורז\s+(?:בסמטי|יסמין|פרסי|עגול|מלא|לבן|לסושי|ריזוטו|ארבוריו|ארוך)(?:\s|$)",
            r"(?:^|\s)סוגת\s+אורז(?:\s|$)",
        ),
        negative_patterns=_rx(
            r"פריכיות|חטיף|משקה|חלב|אטריות|דפי|נייר|פצפוצי|דייסת|עוגיות|קמח|קרקר|מוכן|מרק"
        ),
    ),
    DeterministicCategoryRule(
        category_slug="grains_pasta_noodles",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^(?:פסטה|ספגטי|מקרוני|פנה|פוזילי|פרפלה|פטוציני|לזניה|פתיתים|קוסקוס)(?:\s|$)",
            r"(?:^|\s)(?:ברילה|פרפקטו)\s+(?:פסטה|ספגטי|פנה|פוזילי)(?:\s|$)",
        ),
        negative_patterns=_rx(r"רוטב|תיבול|תבלין|סלט|מנה\s+חמה|מרק|קפוא|גבינ|סיר|מסננת"),
    ),
    DeterministicCategoryRule(
        category_slug="grains_oats",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^(?:שיבולת\s+שועל|קוואקר)(?:\s|$)",
            r"(?:^|\s)קוואקר\s+שיבולת\s+שועל(?:\s|$)",
        ),
        negative_patterns=_rx(r"משקה|חלב|עוגיות|חטיף|לחם|שמפו|סבון|קרם|גרנולה|דגני"),
    ),
    DeterministicCategoryRule(
        category_slug="breakfast_cereals",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^(?:קורנפלקס|דגני\s+בוקר|גרנולה|ברנפלקס|ציריוס|כריות\s+תלמה|קוקומן)(?:\s|$)",
        ),
        negative_patterns=_rx(r"חטיף|שוקולד\s+חלב|יוגורט|מעדן|גלידה"),
    ),
    DeterministicCategoryRule(
        category_slug="baking_flour",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^קמח\s+(?:חיטה|לבן|מלא|כוסמין|תופח|שמרים|מצה|תירס|שקדים|ללא\s+גלוטן)(?:\s|$)",
            r"^סולת(?:\s|$)",
        ),
        negative_patterns=_rx(r"עוגיות|עוגה|לחם|פיתה|פסטה|קרקר|בצק|שניצל|פירורי|חטיף"),
    ),
    DeterministicCategoryRule(
        category_slug="baking_sugar",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^(?:סוכר\s+לבן|סוכר\s+חום|סוכר\s+דמררה|סוכר\s+קנים|אבקת\s+סוכר|סוכרזית)(?:\s|$)",
            r"^סוכר\s+סוגת(?:\s|$)",
        ),
        negative_patterns=_rx(r"ללא\s+סוכר|סוכריות|גומי|שוקולד|משקה|תה|קפה|סבון|פילינג|עוגיות"),
    ),
    DeterministicCategoryRule(
        category_slug="oils_olive",
        allowed_units=frozenset({"ml"}),
        positive_patterns=_rx(
            r"^שמן\s+זית(?:\s|$)",
            r"(?:^|\s)שמן\s+זית\s+כתית(?:\s|$)",
        ),
        negative_patterns=_rx(
            r"סבון|שמפו|מרכך|קרם|מסכה|שיער|גוף",
            r"טונה|סרדינים|אנשובי|קרקר|זיתים|ממרח|חטיף|לחם",
        ),
    ),
    DeterministicCategoryRule(
        category_slug="oils_cooking",
        allowed_units=frozenset({"ml"}),
        positive_patterns=_rx(
            r"^שמן\s+(?:קנולה|חמניות|תירס|סויה|שומשום|אבוקדו|זרעי\s+ענבים)(?:\s|$)",
        ),
        negative_patterns=_rx(r"סבון|שמפו|מרכך|קרם|תינוק|גוף|טונה|סרדינים|חטיף"),
    ),
    DeterministicCategoryRule(
        category_slug="spreads_tahini",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"(?:^|\s)טחינה\s+גולמית(?:\s|$)",
            r"^טחינה\s+(?:בארכה|אל\s+ארז|הר\s+ברכה|הנסיך)(?:\s|$)",
        ),
        negative_patterns=_rx(r"סלט\s+טחינה|טחינה\s+מוכנה|חלווה|חלבה|עוגיות|חטיף|גלידה"),
    ),
    DeterministicCategoryRule(
        category_slug="spreads_hummus",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^חומוס\s+(?:אחלה|צבר|שמיר|אבו\s+גוש|עם\s+טחינה|חריף|מסבחה|גרגירים)(?:\s|$)",
            r"^סלט\s+חומוס(?:\s|$)",
        ),
        negative_patterns=_rx(r"יבש|שימורי|קמח|חטיף|קפוא|סנפרוסט"),
    ),
    DeterministicCategoryRule(
        category_slug="salt",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^מלח\s+(?:שולחן|גס|ים|הימלאיה|דק|בישול|אטלנטי)(?:\s|$)",
        ),
        negative_patterns=_rx(
            r"מדיח|למדיח|אמבט|סבון|מלפפון|במלח|דג|גבינ|חמאה|פיצוחים|שקדים|קרקר|בייגלה|חטיף"
        ),
    ),
    DeterministicCategoryRule(
        category_slug="spices_seasonings",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^(?:פלפל\s+שחור|פפריקה\s+מתוקה|פפריקה\s+חריפה|כמון\s+טחון|כורכום\s+טחון|קינמון\s+טחון|אבקת\s+שום|גבישי\s+שום)(?:\s|$)",
        ),
        negative_patterns=_rx(r"גבינ|נקניק|פסטרמה|חטיף|קרקר|רוטב|סלט|חמוצים"),
    ),
    DeterministicCategoryRule(
        category_slug="coffee",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^(?:קפה\s+טורקי|קפה\s+שחור|קפה\s+נמס|קפה\s+מגורען|קפה\s+אספרסו|פולי\s+קפה|קפסולות\s+קפה|נס\s+קפה|נסקפה)(?:\s|$)",
        ),
        negative_patterns=_rx(
            r"משקה|חלב|גלידה|שלגון|מעדן|שוקולד|עוגיות|עוגה|חטיף|סוכריות|כוסות|פילטר|מכונת|מסיר"
        ),
    ),
    DeterministicCategoryRule(
        category_slug="tea_infusions",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^(?:תה\s+ירוק|תה\s+שחור|תה\s+קמומיל|תה\s+נענע|תה\s+ארל\s+גריי|תה\s+ויסוצקי|ויסוצקי\s+תה)(?:\s|$)",
        ),
        negative_patterns=_rx(r"משקה|פיוז|אייס|בקבוק|סבון|שמפו|עץ\s+התה|עוגיות"),
    ),
    DeterministicCategoryRule(
        category_slug="beverages_water_soda",
        allowed_units=frozenset({"ml"}),
        positive_patterns=_rx(
            r"^(?:מים\s+מינרליים|מי\s+מעיינות|סודה\s+שוופס|סודה\s+קינלי|מי\s+סודה)(?:\s|$)",
            r"^(?:נביעות|מי\s+עדן|עין\s+גדי|סאן\s+בנדטו)\s+מים(?:\s|$)",
        ),
        negative_patterns=_rx(r"מים\s+בטעם|מי\s+פה|מי\s+ורדים|מי\s+קוקוס|סודה\s+לשתיה|קאוסטית|מגבונים"),
    ),
    DeterministicCategoryRule(
        category_slug="beverages_soft_juices",
        allowed_units=frozenset({"ml"}),
        positive_patterns=_rx(
            r"^(?:קוקה\s+קולה|פפסי|ספרייט|פאנטה|פיוז\s+טי|תפוזינה)(?:\s|$)",
            r"^(?:מיץ\s+תפוזים|מיץ\s+תפוחים|מיץ\s+ענבים|מיץ\s+אשכוליות|מיץ\s+רימונים|נקטר\s+)(?:\s|$)?",
        ),
        negative_patterns=_rx(r"סודה|מים\s+מינרליים|בירה|יין|וודקה|סוכריות|גומי|שלגון|גלידה"),
    ),
    DeterministicCategoryRule(
        category_slug="beverages_milk_alternatives",
        allowed_units=frozenset({"ml"}),
        positive_patterns=_rx(
            r"(?:^|\s)משקה\s+(?:סויה|שקדים|שיבולת\s+שועל|אורז)(?:\s|$)",
            r"^אלפרו\s+משקה(?:\s|$)",
        ),
        negative_patterns=_rx(r"סבון|שמפו|קרם|יוגורט|מעדן|גלידה"),
    ),
    DeterministicCategoryRule(
        category_slug="beverages_alcohol",
        allowed_units=frozenset({"ml"}),
        positive_patterns=_rx(
            r"^(?:יין\s+אדום|יין\s+לבן|יין\s+רוזה|וודקה|וויסקי)(?:\s|$)",
            r"^בירה\s+(?:קרלסברג|טובורג|היינקן|גולדסטאר|קורונה|סטלה|מכבי|גינס)(?:\s|$)",
        ),
        negative_patterns=_rx(r"שחורה|מאלט|חומץ|שמרי|רוטב|שוקולד|חטיף"),
    ),
    DeterministicCategoryRule(
        category_slug="baby_diapers_wipes",
        allowed_units=frozenset({"unit"}),
        positive_patterns=_rx(
            r"(?:^|\s)(?:חיתולי|חיתולים|טיטולים)\s+(?:האגיס|פמפרס|טיטולים|בייביסיטר)(?:\s|$)",
            r"^(?:האגיס|פמפרס)\s+חיתול",
            r"(?:^|\s)מגבונים\s+לחים\s+לתינוק(?:\s|$)",
        ),
        negative_patterns=_rx(r"מבוגרים|כלבים|רצפה|אסלה|ניקוי|מטבח"),
    ),
    DeterministicCategoryRule(
        category_slug="cleaning_household",
        allowed_units=frozenset({"ml"}),
        positive_patterns=_rx(
            r"^(?:נוזל\s+כלים|סבון\s+כלים|גל\s+כביסה|מרכך\s+כביסה|נוזל\s+רצפות|אקונומיקה|מסיר\s+שומנים)(?:\s|$)",
            r"^פיירי\s+נוזל",
        ),
        negative_patterns=_rx(r"שמפו|תחליב\s+רחצה|סבון\s+ידיים|לגוף|לפנים|שיער|מי\s+פה"),
    ),
    DeterministicCategoryRule(
        category_slug="paper_disposables",
        allowed_units=frozenset({"unit"}),
        positive_patterns=_rx(
            r"^(?:נייר\s+טואלט|מגבות\s+נייר|מפיות\s+נייר|שקיות\s+אשפה)(?:\s|$)",
        ),
        negative_patterns=_rx(r"מגבונים\s+לחים|סבון|נוזל"),
    ),
    DeterministicCategoryRule(
        category_slug="personal_care_hygiene",
        allowed_units=frozenset({"ml"}),
        positive_patterns=_rx(
            r"^(?:שמפו|מרכך\s+שיער|תחליב\s+רחצה|גל\s+רחצה|מי\s+פה|דאודורנט|דאו\s+ספריי|דאו\s+רול)(?:\s|$)",
            r"(?:^|\s)ליסטרין(?:\s|$)",
        ),
        negative_patterns=_rx(r"כלים|כביסה|רצפות|שטיחים|רכב|כלבים|חתולים"),
    ),
    DeterministicCategoryRule(
        category_slug="bakery_crackers_cookies",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^(?:עוגיות|עוגת|עוגה|וופלים|וופל|ופלים|קרקרים|קרקר|פריכיות|ביסקוויט)(?:\s|$)",
        ),
        negative_patterns=_rx(r"גלידה|שלגון|מעדן|יוגורט|דגני\s+בוקר|תערובת\s+להכנת|קפואה|קפוא"),
    ),
    DeterministicCategoryRule(
        category_slug="snacks_chocolate_candy",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^(?:שוקולד\s+חלב|שוקולד\s+מריר|שוקולד\s+לבן|טבלת\s+שוקולד|סוכריות|מסטיק)(?:\s|$)",
            r"^שוקולד\s+(?:פרה|מילקה|קינדר|לינדט|קליק)(?:\s|$)",
        ),
        negative_patterns=_rx(
            r"למריחה|ממרח|עוגיות|עוגת|עוגה|קרקר|פריכיות|דגני|גרנולה|גלידה|שלגון|מעדן|יוגורט|משקה|אפייה|צימקאו",
            r"(?:^|\s)(?:שוקו|וופל|וופלים|ופל|ופלים)(?:\s|$)",
        ),
    ),
    DeterministicCategoryRule(
        category_slug="snacks_salty_nuts",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^(?:במבה|ביסלי|תפוציפס|דוריטוס|פרינגלס|בייגלה|פופקורן)(?:\s|$)",
            r"^חטיף\s+(?:במבה|ביסלי|תפוציפס|דוריטוס|בוטנים|תירס|צ\s*יפס)(?:\s|$)",
        ),
        negative_patterns=_rx(r"שוקולד|ממרח|למריחה|גלידה|עוגיות"),
    ),
    DeterministicCategoryRule(
        category_slug="spreads_sweet",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^(?:דבש\s+טהור|קונפיטורה|ריבת\s+|חמאת\s+בוטנים|ממרח\s+שוקולד|ממרח\s+השחר|נוטלה)(?:\s|$)?",
        ),
        negative_patterns=_rx(r"עוגיות|עוגה|חטיף|גלידה|שלגון|במבה|דגני|יוגורט|סבון|שמפו"),
    ),
    DeterministicCategoryRule(
        category_slug="sauces_condiments",
        allowed_units=frozenset({"g", "ml"}),
        positive_patterns=_rx(
            r"^(?:קטשופ|מיונז|חרדל|רוטב\s+סויה|רוטב\s+צ\s*ילי|רוטב\s+טריאקי|רוטב\s+ברביקיו|רוטב\s+אלף\s+האיים|רוטב\s+ויניגרט|רוטב\s+פסטה|רוטב\s+עגבניות|חומץ\s+טבעי|חומץ\s+תפוחים|חומץ\s+בלסמי)(?:\s|$)",
        ),
        negative_patterns=_rx(r"חטיף|ביסלי|תפוציפס|טונה|סרדינים|שעועית|ניקוי"),
    ),
    DeterministicCategoryRule(
        category_slug="meat_frozen_processed",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^(?:נקניקיות|פסטרמה|סלמי|קבב|המבורגר\s+בקר|בשר\s+טחון)(?:\s|$)",
        ),
        negative_patterns=_rx(r"טבעול|צמחי|טבעוני|סויה|כלב|חתול|לחמניות"),
    ),
    DeterministicCategoryRule(
        category_slug="poultry_packed",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^(?:חזה\s+עוף|שניצל\s+עוף|פילה\s+עוף|כרעיים\s+עוף|שוקיים\s+עוף|כנפיים\s+עוף)(?:\s|$)",
        ),
        negative_patterns=_rx(r"טבעול|צמחי|טבעוני|תירס|סויה|כלב|חתול|תיבול|תבלין|מרק"),
    ),
    DeterministicCategoryRule(
        category_slug="baby_formula_food",
        allowed_units=frozenset({"g"}),
        positive_patterns=_rx(
            r"^(?:מטרנה|סימילאק|נוטרילון)(?:\s|$)",
        ),
        negative_patterns=_rx(r"מגבונים|חיתולים|בקבוק|מוצץ|סבון|שמפו"),
    ),
    DeterministicCategoryRule(
        category_slug="frozen_ice_cream",
        allowed_units=frozenset({"ml"}),
        positive_patterns=_rx(
            r"^(?:גלידה|גלידת|שלגון|קרחון)(?:\s|$)",
        ),
        negative_patterns=_rx(r"גביעי\s+גלידה|סירופ|עוגיות|חטיף"),
    ),
)

_FAT_PCT_CATEGORIES: frozenset[str] = frozenset(
    {
        "dairy_milk",
        "dairy_cottage",
        "dairy_white_cheese",
        "dairy_cream_salty_cheese",
        "dairy_yellow_cheese",
        "dairy_protein_pudding",
        "dairy_yogurt_desserts",
        "dairy_butter_cream",
    }
)
_FAT_PCT_RE = re.compile(r"(?<!\d)(\d{1,2}(?:\.\d+)?)\s*%")
_FLAVOR_STOPWORDS = r"(?:ללא|בלי|נטול|דל|מועשר|עשיר|עם|בקרטון|בבקבוק|מארז|גרם|גר|קג|מל|ליטר|יח|יחידות)"
_FLAVOR_RE = re.compile(rf"בטעם\s+([א-ת]+(?:\s+(?!{_FLAVOR_STOPWORDS}(?:\s|$))[א-ת]+)?)")


def extract_deterministic_brand(display_name: str | None, manufacturer: str | None = None) -> str | None:
    """Extract canonical brand deterministically from `display_name` or unambiguous `manufacturer`."""
    norm_name = normalize_search_text(display_name)
    if norm_name:
        for pat, canonical in _COMPILED_BRAND_PATTERNS:
            if pat.search(norm_name):
                return canonical

    norm_mfg = normalize_search_text(manufacturer)
    if norm_mfg and not any(imp in norm_mfg for imp in _PURE_IMPORTER_SUBSTRINGS):
        for pat, canonical in _COMPILED_BRAND_PATTERNS:
            if pat.search(norm_mfg):
                return canonical
    return None


def extract_explicit_attributes(
    display_name: str | None,
    category_slug: str | None = None,
) -> dict[str, Any]:
    """Deterministically extract closed-schema attributes ONLY when explicitly stated in `display_name`."""
    if not display_name:
        return {}
    clean = strip_promo_markers(display_name)
    norm = normalize_search_text(clean)
    attrs: dict[str, Any] = {}

    if category_slug in _FAT_PCT_CATEGORIES or "שומן" in norm:
        m_fat = _FAT_PCT_RE.search(clean)
        if m_fat:
            val = float(m_fat.group(1))
            if 0.0 <= val <= 45.0:
                attrs["fat_percent"] = int(val) if val.is_integer() else round(val, 1)

    if any(p in norm for p in ("ללא סוכר", "בלי סוכר", "ללא תוספת סוכר", "sugar free", "zero sugar")):
        attrs["sugar_free"] = True
    if any(p in norm for p in ("ללא גלוטן", "נטול גלוטן", "gluten free")):
        attrs["gluten_free"] = True
    if any(p in norm for p in ("ללא לקטוז", "נטול לקטוז", "דל לקטוז", "lactose free")):
        attrs["lactose_free"] = True
    if re.search(r"(?:^|\s)(?:אורגני|אורגנית|אורגניים|אורגניות|organic)(?:\s|$)", norm):
        attrs["organic"] = True
    if any(p in norm for p in ("קמח מלא", "דגנים מלאים", "חיטה מלאה", "אורז מלא", "כוסמין מלא", "100% מלא")):
        attrs["whole_grain"] = True

    m_flv = _FLAVOR_RE.search(norm)
    if m_flv:
        flv = m_flv.group(1).strip()
        if flv and len(flv) <= 30:
            attrs["flavor"] = flv

    if re.search(r"(?:^|\s)(?:טבעוני|טבעונית|vegan)(?:\s|$)", norm):
        attrs["diet_type"] = "vegan"
    elif re.search(r"(?:^|\s)(?:דיאט|diet)(?:\s|$)", norm):
        attrs["diet_type"] = "diet"
    elif re.search(r"(?:^|\s)(?:לייט|light)(?:\s|$)", norm):
        attrs["diet_type"] = "light"
    elif re.search(r"(?:^|\s)(?:זירו|zero)(?:\s|$)", norm):
        attrs["diet_type"] = "zero"

    return attrs


def match_deterministic_category(
    display_name: str | None,
    normalized_unit: str | None,
    valid_category_slugs: set[str] | None = None,
) -> str | None:
    """Return a single unambiguous canonical `category_slug` or `None` (leaving item `PENDING` for LLM)."""
    if not display_name or not normalized_unit:
        return None
    norm = normalize_search_text(display_name)
    if not norm:
        return None

    matched_slugs: list[str] = []
    for rule in DETERMINISTIC_CATEGORY_RULES:
        if valid_category_slugs is not None and rule.category_slug not in valid_category_slugs:
            continue
        if normalized_unit not in rule.allowed_units:
            continue
        if any(neg.search(norm) for neg in rule.negative_patterns):
            continue
        if any(pos.search(norm) for pos in rule.positive_patterns):
            matched_slugs.append(rule.category_slug)

    unique_slugs = set(matched_slugs)
    if len(unique_slugs) == 1:
        return next(iter(unique_slugs))
    return None


def load_db_categories_map(conn: psycopg.Connection, settings: Settings | None = None) -> dict[str, tuple[str, str]]:
    """Return `{slug: (name_he, default_unit)}` from `categories`, seeding from CSV if empty."""
    cfg = settings or get_settings()
    with conn.cursor() as cur:
        cur.execute("SELECT slug, name_he, default_unit FROM categories ORDER BY slug ASC;")
        rows = cur.fetchall()
    if not rows:
        csv_path = cfg.data_dir / "categories.csv"
        if csv_path.is_file():
            seed_categories_from_csv(conn, csv_path)
            with conn.cursor() as cur:
                cur.execute("SELECT slug, name_he, default_unit FROM categories ORDER BY slug ASC;")
                rows = cur.fetchall()
    return {str(slug): (str(name_he), str(def_unit)) for slug, name_he, def_unit in rows}


def classify_deterministic_products(
    conn: psycopg.Connection,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Run conservative zero-cost deterministic pre-classifier over `PENDING` products (never overwriting `MANUAL`)."""
    cfg = settings or get_settings()
    categories_map = load_db_categories_map(conn, cfg)
    valid_slugs = set(categories_map.keys()) - {"other"}
    target_ver = int(cfg.llm_enrichment_version)

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT barcode, display_name, manufacturer, normalized_unit
              FROM products
             WHERE classification_source <> 'MANUAL'
               AND (
                 classification_status = 'PENDING'
                 OR (classification_source = 'DETERMINISTIC' AND enrichment_version < %s)
               )
             ORDER BY barcode ASC;
            """,
            (target_ver,),
        )
        candidates = cur.fetchall()

    updates: list[tuple[Any, ...]] = []
    by_category: dict[str, int] = {}
    for bc, dn, mfg, unit in candidates:
        slug = match_deterministic_category(dn, unit, valid_category_slugs=valid_slugs)
        if slug is None:
            continue
        brand = extract_deterministic_brand(dn, mfg)
        attrs = extract_explicit_attributes(dn, category_slug=slug)
        cat_he, _ = categories_map[slug]
        new_search_text = normalize_search_text(dn, mfg, brand, cat_he)
        updates.append(
            (
                str(bc),
                brand,
                slug,
                json.dumps(attrs, ensure_ascii=False),
                new_search_text,
                target_ver,
            )
        )
        by_category[slug] = by_category.get(slug, 0) + 1

    with conn.cursor() as cur:
        if updates:
            cur.execute(
                """
                CREATE TEMP TABLE tmp_det_cls (
                  barcode VARCHAR(20) NOT NULL,
                  brand VARCHAR(100),
                  category_slug VARCHAR(80) NOT NULL,
                  attributes_json TEXT NOT NULL,
                  search_text TEXT NOT NULL,
                  enrichment_version INT NOT NULL
                ) ON COMMIT DROP;
                """
            )
            with cur.copy(
                """
                COPY tmp_det_cls (barcode, brand, category_slug, attributes_json, search_text, enrichment_version)
                FROM STDIN
                """
            ) as copy:
                for row in updates:
                    copy.write_row(row)

            cur.execute(
                """
                UPDATE products p
                   SET brand = COALESCE(t.brand, p.brand),
                       category_slug = t.category_slug,
                       attributes = t.attributes_json::jsonb,
                       classification_status = 'DONE',
                       classification_source = 'DETERMINISTIC',
                       confidence_score = 1.00,
                       review_reason = NULL,
                       enrichment_version = t.enrichment_version,
                       search_text = t.search_text,
                       updated_at = NOW()
                  FROM tmp_det_cls t
                 WHERE p.barcode = t.barcode
                   AND p.classification_source <> 'MANUAL';
                """
            )

        cur.execute(
            """
            WITH active_bcs AS (
              SELECT DISTINCT v.barcode
                FROM v_current_prices v
                JOIN stores s ON s.id = v.store_id
                JOIN chains c ON c.chain_id = s.chain_id
               WHERE s.is_tracked = TRUE AND c.is_active = TRUE
            )
            SELECT COUNT(*) AS total_products,
                   COUNT(*) FILTER (WHERE a.barcode IS NOT NULL) AS active_products,
                   COUNT(*) FILTER (WHERE p.classification_source = 'DETERMINISTIC') AS det_total,
                   COUNT(*) FILTER (WHERE p.classification_source = 'DETERMINISTIC' AND a.barcode IS NOT NULL) AS det_active,
                   COUNT(*) FILTER (WHERE p.classification_status = 'PENDING') AS pending_total,
                   COUNT(*) FILTER (WHERE p.classification_status = 'PENDING' AND a.barcode IS NOT NULL) AS pending_active,
                   COUNT(*) FILTER (WHERE p.classification_status = 'PENDING' AND a.barcode IS NULL) AS pending_inactive
              FROM products p
              LEFT JOIN active_bcs a ON a.barcode = p.barcode;
            """
        )
        (
            tot_p,
            act_p,
            det_tot,
            det_act,
            pend_tot,
            pend_act,
            pend_inact,
        ) = cur.fetchone()
    conn.commit()

    tot = int(tot_p or 0)
    act = int(act_p or 0)
    return {
        "candidates_scanned": len(candidates),
        "newly_classified": len(updates),
        "total_products": tot,
        "active_products": act,
        "deterministic_total_count": int(det_tot or 0),
        "deterministic_total_pct": round(100.0 * int(det_tot or 0) / tot, 2) if tot else 0.0,
        "deterministic_active_count": int(det_act or 0),
        "deterministic_active_pct": round(100.0 * int(det_act or 0) / act, 2) if act else 0.0,
        "pending_total_count": int(pend_tot or 0),
        "pending_active_count": int(pend_act or 0),
        "pending_inactive_count": int(pend_inact or 0),
        "by_category": dict(sorted(by_category.items(), key=lambda kv: (-kv[1], kv[0]))),
    }


def check_llm_credentials(settings: Settings | None = None) -> tuple[bool, list[str]]:
    """Return `(is_configured, missing_env_var_names)` without exposing secret values."""
    cfg = settings or get_settings()
    missing: list[str] = []
    if not cfg.llm_base_url.strip():
        missing.append("LLM_BASE_URL")
    if not cfg.llm_model.strip():
        missing.append("LLM_MODEL")
    if not cfg.llm_api_key.strip():
        missing.append("LLM_API_KEY")
    return len(missing) == 0, missing


def build_classifier_json_schema(category_slugs: list[str]) -> dict[str, Any]:
    """OpenAI-compatible Structured Outputs JSON Schema for `response_format`."""
    return {
        "name": "product_classification_batch",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "barcode": {"type": "string"},
                            "brand": {"type": ["string", "null"]},
                            "category_slug": {"type": "string", "enum": sorted(category_slugs)},
                            "attributes": {
                                "type": "object",
                                "properties": {
                                    "fat_percent": {"type": ["number", "null"]},
                                    "sugar_free": {"type": ["boolean", "null"]},
                                    "gluten_free": {"type": ["boolean", "null"]},
                                    "lactose_free": {"type": ["boolean", "null"]},
                                    "organic": {"type": ["boolean", "null"]},
                                    "whole_grain": {"type": ["boolean", "null"]},
                                    "flavor": {"type": ["string", "null"]},
                                    "diet_type": {"type": ["string", "null"]},
                                },
                                "required": list(ALLOWED_ATTRIBUTE_KEYS),
                                "additionalProperties": False,
                            },
                            "confidence_score": {"type": "number"},
                        },
                        "required": [
                            "barcode",
                            "brand",
                            "category_slug",
                            "attributes",
                            "confidence_score",
                        ],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["items"],
            "additionalProperties": False,
        },
    }


def build_classifier_system_prompt(categories_map: dict[str, tuple[str, str]]) -> str:
    taxonomy_lines = "\n".join(
        f"- {slug}: {name_he} (default_unit={def_unit})"
        for slug, (name_he, def_unit) in sorted(categories_map.items())
    )
    allowed_keys_str = ", ".join(ALLOWED_ATTRIBUTE_KEYS)
    return (
        "You are an Israeli supermarket product taxonomy classifier.\n"
        "For every input product, return a JSON object with a single key \"items\" containing one object per input product:\n"
        "{\n"
        "  \"items\": [\n"
        "    {\n"
        "      \"barcode\": \"<exact input barcode>\",\n"
        "      \"brand\": \"<consumer brand in Hebrew/English or null if unclear>\",\n"
        "      \"category_slug\": \"<exact slug from the closed taxonomy below, or 'other'>\",\n"
        "      \"attributes\": {\n"
        "        \"fat_percent\": <number or null>,\n"
        "        \"sugar_free\": <boolean or null>,\n"
        "        \"gluten_free\": <boolean or null>,\n"
        "        \"lactose_free\": <boolean or null>,\n"
        "        \"organic\": <boolean or null>,\n"
        "        \"whole_grain\": <boolean or null>,\n"
        "        \"flavor\": <string or null>,\n"
        "        \"diet_type\": <string or null>\n"
        "      },\n"
        "      \"confidence_score\": <number between 0.00 and 1.00>\n"
        "    }\n"
        "  ]\n"
        "}\n\n"
        "STRICT RULES:\n"
        "1. `category_slug` MUST be chosen strictly from the closed taxonomy list below (use `other` only when no category fits or when excluded by the boundary rules below).\n"
        f"2. `attributes` MUST use ONLY these closed keys ({allowed_keys_str}) and MUST be populated ONLY when explicitly stated in `display_name` (e.g. '3%' dairy/cheese -> fat_percent=3, 'ללא סוכר' -> sugar_free=true, 'ללא גלוטן' -> gluten_free=true, 'בטעם וניל' -> flavor='וניל'); otherwise set to null. NEVER infer or hallucinate nutritional values.\n"
        "3. `brand`: prefer the recognizable CONSUMER PRODUCT BRAND (e.g., 'לורפק', 'XL', 'סניקרס', 'מרס', 'טסטרס צ\\'ויס', 'פיירי', 'הלמנס') over the parent manufacturer/importer ('ארלה', 'טמפו', 'אסם', 'יוניליוור', 'דיפלומט') when both are known.\n"
        "4. CATEGORY BOUNDARY RULES (CRITICAL FOR PRICE-PER-100 SUBSTITUTABILITY):\n"
        "   - `dairy_milk`: strictly plain unflavored cow's milk ONLY. Route flavored milk drinks ('שוקו', vanilla/coffee milk) and fermented milk drinks ('רויון', 'לבן', 'אשל', 'קפיר') to `dairy_yogurt_desserts` (route goat/sheep milk to `other`).\n"
        "   - `beverages_milk_alternatives`: strictly liquid plant-based milk alternatives measured in `ml` (e.g., soy/oat/almond/coconut milk drinks). Route dry cocoa/chocolate drink powders ('שוקולית', cocoa powder) to `other`.\n"
        "   - `frozen_ice_cream`: strictly frozen ice cream and popsicles ('גלידה', 'שלגון'). Route shelf-stable treats like 'קרמבו' to `snacks_chocolate_candy`.\n"
        "   - `grains_pasta_noodles` and `spices_seasonings`: strictly dry raw pasta/noodles/grains and raw spices/seasonings. Route instant cup soups ('מרק נמס', 'מרק בכוס'), instant cup noodles/meals ('מנה חמה'), and soup croutons ('שקדי מרק') to `other`.\n"
        "   - `baking_flour`: strictly flours and semolina ('קמח', 'סולת'). Route instant pudding powders ('אינסטנט פודינג'), jelly powders, baking mixes, and baking powder/yeast/extracts to `other`.\n"
        "5. NEVER guess or output unstated weights or volumes.\n"
        "6. Output raw valid JSON only, with no Markdown fences.\n\n"
        f"CLOSED TAXONOMY ({len(categories_map)} categories):\n{taxonomy_lines}\n"
    )


def fetch_pending_products_for_classification(
    conn: psycopg.Connection,
    enrichment_version: int,
    active_only: bool = True,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Fetch eligible `PENDING` products prioritizing active multi-chain barcodes in `v_current_prices`."""
    active_filter = "AND COALESCE(a.active_chains, 0) > 0" if active_only else ""
    sql = f"""
        WITH active_stats AS (
          SELECT v.barcode,
                 COUNT(DISTINCT s.chain_id) AS active_chains,
                 COUNT(DISTINCT v.store_id) AS active_stores
            FROM v_current_prices v
            JOIN stores s ON s.id = v.store_id
            JOIN chains c ON c.chain_id = s.chain_id
           WHERE s.is_tracked = TRUE
             AND c.is_active = TRUE
           GROUP BY v.barcode
        )
        SELECT p.barcode,
               p.display_name,
               p.manufacturer,
               p.normalized_amount,
               p.normalized_unit,
               p.pack_count,
               COALESCE(a.active_chains, 0) AS active_chains
          FROM products p
          LEFT JOIN active_stats a ON a.barcode = p.barcode
         WHERE p.classification_source <> 'MANUAL'
           AND (
             p.classification_status = 'PENDING'
             OR (
               p.enrichment_version < %s
               AND p.classification_source = 'LLM'
               AND p.classification_status IN ('DONE', 'NEEDS_REVIEW')
             )
           )
           {active_filter}
         ORDER BY COALESCE(a.active_chains, 0) DESC,
                  COALESCE(a.active_stores, 0) DESC,
                  p.barcode ASC
    """
    params: list[object] = [enrichment_version]
    if limit is not None and limit > 0:
        sql += " LIMIT %s"
        params.append(limit)

    with conn.cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()

    return [
        {
            "barcode": str(bc),
            "display_name": str(dn),
            "manufacturer": str(mfg) if mfg else None,
            "normalized_amount": float(amt) if amt is not None else None,
            "normalized_unit": str(unit) if unit else None,
            "pack_count": int(pcnt or 1),
        }
        for bc, dn, mfg, amt, unit, pcnt, _ac in rows
    ]


def estimate_classification_cost(
    conn: psycopg.Connection,
    settings: Settings | None = None,
    active_only: bool = True,
    limit: int | None = None,
) -> dict[str, Any]:
    """Dry-run gate: report active vs inactive PENDING counts, batches, tokens, and estimated runtime at `LLM_RPM_LIMIT`."""
    cfg = settings or get_settings()
    creds_ok, missing_vars = check_llm_credentials(cfg)
    categories_map = load_db_categories_map(conn, cfg)
    sys_prompt = build_classifier_system_prompt(categories_map)

    with conn.cursor() as cur:
        cur.execute(
            """
            WITH active_bcs AS (
              SELECT DISTINCT v.barcode
                FROM v_current_prices v
                JOIN stores s ON s.id = v.store_id
                JOIN chains c ON c.chain_id = s.chain_id
               WHERE s.is_tracked = TRUE AND c.is_active = TRUE
            )
            SELECT COUNT(*) AS total_products,
                   COUNT(*) FILTER (WHERE a.barcode IS NOT NULL) AS active_products,
                   COUNT(*) FILTER (WHERE p.classification_source = 'DETERMINISTIC') AS det_count,
                   COUNT(*) FILTER (WHERE p.classification_source = 'LLM') AS llm_count,
                   COUNT(*) FILTER (WHERE p.classification_source = 'MANUAL') AS manual_count,
                   COUNT(*) FILTER (WHERE p.classification_status = 'PENDING' AND a.barcode IS NOT NULL) AS pending_active,
                   COUNT(*) FILTER (WHERE p.classification_status = 'PENDING' AND a.barcode IS NULL) AS pending_inactive
              FROM products p
              LEFT JOIN active_bcs a ON a.barcode = p.barcode;
            """
        )
        tot_p, act_p, det_cnt, llm_cnt, man_cnt, pend_act, pend_inact = cur.fetchone()

    pending = fetch_pending_products_for_classification(
        conn,
        cfg.llm_enrichment_version,
        active_only=active_only,
        limit=limit,
    )

    batch_size = max(1, int(cfg.llm_batch_size or 50))
    rpm_limit = max(1, int(cfg.llm_rpm_limit or 10))
    total_items = len(pending)
    num_batches = math.ceil(total_items / batch_size) if total_items > 0 else 0
    est_minutes = round(num_batches / rpm_limit, 2) if num_batches > 0 else 0.0

    sys_tokens_per_batch = max(1, round(len(sys_prompt) / 2.8))
    items_input_tokens = 0
    for i in range(0, total_items, batch_size):
        chunk = pending[i : i + batch_size]
        payload_txt = json.dumps({"products": chunk}, ensure_ascii=False)
        items_input_tokens += max(1, round(len(payload_txt) / 2.5))

    est_input_tokens = (num_batches * sys_tokens_per_batch) + items_input_tokens
    est_output_tokens = total_items * 65
    est_total_tokens = est_input_tokens + est_output_tokens

    return {
        "credentials_configured": creds_ok,
        "missing_env_vars": missing_vars,
        "configured_base_url": cfg.llm_base_url.strip() or None,
        "configured_model": cfg.llm_model.strip() or None,
        "reasoning_effort": cfg.llm_reasoning_effort.strip() or None,
        "enrichment_version": cfg.llm_enrichment_version,
        "active_only": active_only,
        "batch_size": batch_size,
        "rpm_limit": rpm_limit,
        "confidence_threshold": cfg.llm_confidence_threshold,
        "categories_count": len(categories_map),
        "catalog_summary": {
            "total_products": int(tot_p or 0),
            "active_products": int(act_p or 0),
            "deterministic_classified": int(det_cnt or 0),
            "llm_classified": int(llm_cnt or 0),
            "manual_classified": int(man_cnt or 0),
            "pending_active": int(pend_act or 0),
            "pending_inactive": int(pend_inact or 0),
        },
        "target_pending_count": total_items,
        "num_batches": num_batches,
        "estimated_runtime_minutes_at_rpm": est_minutes,
        "estimated_input_tokens": est_input_tokens,
        "estimated_output_tokens": est_output_tokens,
        "estimated_total_tokens": est_total_tokens,
    }


def _strip_json_fences(raw_text: str) -> str:
    txt = raw_text.strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt)
    return txt.strip()


def sanitize_explicit_attributes(attrs: dict[str, Any] | None) -> dict[str, Any]:
    """Keep strictly the 8 closed standardized attribute keys, omitting nulls and invalid/hallucinated keys."""
    if not isinstance(attrs, dict):
        return {}
    clean: dict[str, Any] = {}
    for k, v in attrs.items():
        key = str(k).strip()
        if key not in ALLOWED_ATTRIBUTE_KEY_SET or v is None:
            continue
        if key == "fat_percent":
            if isinstance(v, bool):
                continue
            try:
                num = float(v)
            except (TypeError, ValueError):
                continue
            if 0.0 <= num < 100.0:
                clean[key] = int(num) if num.is_integer() else round(num, 2)
        elif key in ("sugar_free", "gluten_free", "lactose_free", "organic", "whole_grain"):
            if isinstance(v, bool):
                clean[key] = v
        elif key in ("flavor", "diet_type"):
            if isinstance(v, str):
                s = v.strip()[:50]
                if s and s.lower() not in ("null", "none", "n/a"):
                    clean[key] = s
    return clean


def build_openai_compatible_caller(
    settings: Settings | None = None,
    category_slugs: list[str] | None = None,
    transport: httpx.BaseTransport | None = None,
    max_retries: int = 5,
    base_backoff_sec: float = 2.0,
    monotonic_fn: Callable[[], float] = time.monotonic,
    sleep_fn: Callable[[float], None] = time.sleep,
    telemetry_sink: list[dict[str, Any]] | None = None,
) -> LLMProviderCallable:
    """Create a generic OpenAI-compatible `/chat/completions` caller with proactive RPM pacing and 429/5xx backoff."""
    cfg = settings or get_settings()
    ok, missing = check_llm_credentials(cfg)
    if not ok:
        raise RuntimeError(f"LLM credentials not configured in .env; missing: {', '.join(missing)}")

    base_url = cfg.llm_base_url.strip().rstrip("/")
    url = f"{base_url}/chat/completions"
    api_key = cfg.llm_api_key.strip()
    model = cfg.llm_model.strip()
    reasoning_effort = cfg.llm_reasoning_effort.strip()
    rpm_limit = int(cfg.llm_rpm_limit or 0)
    min_interval_sec = (60.0 / rpm_limit) if rpm_limit > 0 else 0.0

    json_schema_obj = build_classifier_json_schema(category_slugs) if category_slugs else None
    last_call_ts: list[float | None] = [None]
    use_simple_json_mode: list[bool] = [json_schema_obj is None]
    omit_reasoning_effort: list[bool] = [not bool(reasoning_effort)]

    def _pace() -> None:
        if min_interval_sec <= 0:
            return
        now = monotonic_fn()
        if last_call_ts[0] is not None:
            elapsed = now - last_call_ts[0]
            if elapsed < min_interval_sec:
                sleep_fn(min_interval_sec - elapsed)
        last_call_ts[0] = monotonic_fn()

    def _call(system_prompt: str, user_prompt: str) -> str:
        client_kwargs: dict[str, Any] = {"timeout": httpx.Timeout(120.0, connect=15.0)}
        if transport is not None:
            client_kwargs["transport"] = transport

        last_err: Exception | None = None
        fallback_events: list[str] = []
        http_calls_for_batch = 0
        # Allow deeper retry tolerance on transient 5xx/network waves (~4 min) while keeping 429 RPD cap exit crisp
        eff_5xx_retries = max(max_retries, 12) if max_retries >= 5 else max_retries
        with httpx.Client(**client_kwargs) as client:
            attempt = 0
            while True:
                _pace()
                rf_mode = "json_object" if (use_simple_json_mode[0] or json_schema_obj is None) else "json_schema"
                eff_reasoning = reasoning_effort if (not omit_reasoning_effort[0] and reasoning_effort) else None
                payload: dict[str, Any] = {
                    "model": model,
                    "temperature": 0.0,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                }
                if rf_mode == "json_object":
                    payload["response_format"] = {"type": "json_object"}
                else:
                    payload["response_format"] = {
                        "type": "json_schema",
                        "json_schema": json_schema_obj,
                    }
                if eff_reasoning:
                    payload["reasoning_effort"] = eff_reasoning

                t0 = time.perf_counter()
                try:
                    http_calls_for_batch += 1
                    resp = client.post(
                        url,
                        headers={
                            "Authorization": f"Bearer {api_key}",
                            "Content-Type": "application/json",
                        },
                        json=payload,
                    )
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_err = exc
                    if attempt < eff_5xx_retries:
                        sleep_fn(min(base_backoff_sec * (2**min(attempt, 5)), 30.0))
                        attempt += 1
                        continue
                    raise RateLimitOrTransientLLMError(f"Transient network error after retries: {exc}") from exc
                latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

                # Graceful compatibility fallback if an endpoint doesn't support `reasoning_effort` or `json_schema`
                if resp.status_code == 400 and (not use_simple_json_mode[0] or not omit_reasoning_effort[0]):
                    err_txt = resp.text.lower()
                    if "reasoning" in err_txt and not omit_reasoning_effort[0]:
                        omit_reasoning_effort[0] = True
                        fallback_events.append(f"400_omitted_reasoning_effort:{resp.text[:200]}")
                        continue
                    if not use_simple_json_mode[0]:
                        use_simple_json_mode[0] = True
                        fallback_events.append(f"400_downgraded_to_json_object:{resp.text[:200]}")
                        continue

                if resp.status_code in TRANSIENT_HTTP_STATUSES:
                    limit_for_status = max_retries if resp.status_code == 429 else eff_5xx_retries
                    retry_after_hdr = resp.headers.get("Retry-After")
                    wait_sec = min(base_backoff_sec * (2**min(attempt, 5)), 30.0)
                    if retry_after_hdr:
                        try:
                            wait_sec = max(wait_sec, min(float(retry_after_hdr), 65.0))
                        except ValueError:
                            pass
                    if attempt < limit_for_status:
                        sleep_fn(wait_sec)
                        attempt += 1
                        continue
                    raise RateLimitOrTransientLLMError(
                        f"HTTP {resp.status_code} rate-limit/transient cap reached after {attempt + 1} attempts"
                    )

                resp.raise_for_status()
                body = resp.json()
                usage = body.get("usage") if isinstance(body, dict) else None
                comp_details = (usage.get("completion_tokens_details") or {}) if isinstance(usage, dict) else {}
                rec = {
                    "http_status": resp.status_code,
                    "http_calls": http_calls_for_batch,
                    "latency_ms": latency_ms,
                    "response_format_used": rf_mode,
                    "reasoning_effort_used": eff_reasoning,
                    "fallback_triggered": bool(fallback_events),
                    "fallback_events": fallback_events,
                    "prompt_tokens": usage.get("prompt_tokens") if isinstance(usage, dict) else None,
                    "completion_tokens": usage.get("completion_tokens") if isinstance(usage, dict) else None,
                    "reasoning_tokens": comp_details.get("reasoning_tokens") if isinstance(comp_details, dict) else None,
                    "total_tokens": usage.get("total_tokens") if isinstance(usage, dict) else None,
                }
                logger.info(
                    "LLM batch HTTP %d in %.1fms (format=%s, reasoning=%s, fallback=%s, in_tok=%s, out_tok=%s, think_tok=%s, tot_tok=%s)",
                    rec["http_status"],
                    rec["latency_ms"],
                    rec["response_format_used"],
                    rec["reasoning_effort_used"],
                    rec["fallback_triggered"],
                    rec["prompt_tokens"],
                    rec["completion_tokens"],
                    rec["reasoning_tokens"],
                    rec["total_tokens"],
                )
                if telemetry_sink is not None:
                    telemetry_sink.append(rec)
                return str(body["choices"][0]["message"]["content"])

        raise RateLimitOrTransientLLMError(f"LLM call exhausted retries: {last_err}")

    return _call


def classify_pending_products(
    conn: psycopg.Connection,
    settings: Settings | None = None,
    llm_caller: LLMProviderCallable | None = None,
    active_only: bool = True,
    limit: int | None = None,
    batch_size: int | None = None,
    run_deterministic_first: bool = False,
) -> dict[str, Any]:
    """Classify remaining `PENDING` products via OpenAI-compatible LLM in batches of 50 with per-batch commits."""
    cfg = settings or get_settings()
    det_stats = classify_deterministic_products(conn, cfg) if run_deterministic_first else None

    categories_map = load_db_categories_map(conn, cfg)
    eff_batch_size = max(1, int(batch_size or cfg.llm_batch_size or 50))
    target_ver = int(cfg.llm_enrichment_version)
    conf_thresh = Decimal(str(cfg.llm_confidence_threshold))

    pending = fetch_pending_products_for_classification(
        conn,
        target_ver,
        active_only=active_only,
        limit=limit,
    )
    stats: dict[str, Any] = {
        "eligible": len(pending),
        "active_only": active_only,
        "batches_processed": 0,
        "done": 0,
        "needs_review": 0,
        "failed": 0,
        "other_assigned": 0,
        "left_pending": 0,
        "stopped_early_rate_limit": False,
    }
    if det_stats is not None:
        stats["deterministic_pre_pass"] = det_stats
    if not pending:
        return stats

    telemetry_records: list[dict[str, Any]] = []
    caller = llm_caller or build_openai_compatible_caller(
        cfg,
        category_slugs=list(categories_map.keys()),
        telemetry_sink=telemetry_records,
    )
    sys_prompt = build_classifier_system_prompt(categories_map)

    for start in range(0, len(pending), eff_batch_size):
        batch = pending[start : start + eff_batch_size]
        user_payload = json.dumps({"products": batch}, ensure_ascii=False)

        try:
            raw_txt = caller(sys_prompt, user_payload)
        except RateLimitOrTransientLLMError as exc:
            remaining = len(pending) - start
            stats["left_pending"] += remaining
            stats["stopped_early_rate_limit"] = True
            logger.warning(
                "Stopping classification cleanly on rate-limit/transient cap (%s); %d items remain PENDING.",
                exc,
                remaining,
            )
            break

        stats["batches_processed"] += 1
        raw_items_by_bc: dict[str, dict[str, Any]] = {}
        unrecoverable_batch_schema_error = False

        try:
            parsed_json = json.loads(_strip_json_fences(raw_txt))
            items_list = parsed_json.get("items") if isinstance(parsed_json, dict) else parsed_json
            if not isinstance(items_list, list):
                raise ValueError("LLM JSON response missing 'items' list")
            for entry in items_list:
                if isinstance(entry, dict) and entry.get("barcode") is not None:
                    raw_items_by_bc[str(entry["barcode"]).strip()] = entry
        except Exception as exc:  # noqa: BLE001
            unrecoverable_batch_schema_error = True
            logger.warning("Unrecoverable JSON schema error in LLM batch (%d items): %s", len(batch), exc)

        with conn.cursor() as cur:
            if unrecoverable_batch_schema_error:
                for item_in in batch:
                    cur.execute(
                        """
                        UPDATE products
                           SET classification_status = 'FAILED',
                               classification_source = 'LLM',
                               review_reason = 'INVALID_SCHEMA',
                               enrichment_version = %s,
                               updated_at = NOW()
                         WHERE barcode = %s
                           AND classification_source <> 'MANUAL';
                        """,
                        (target_ver, item_in["barcode"]),
                    )
                    stats["failed"] += 1
                conn.commit()
                continue

            for item_in in batch:
                bc = item_in["barcode"]
                dn = item_in["display_name"]
                mfg = item_in["manufacturer"]
                raw_out = raw_items_by_bc.get(bc)

                # Partial batch response: leave omitted barcodes PENDING for retry!
                if raw_out is None:
                    stats["left_pending"] += 1
                    continue

                try:
                    validated = ClassifiedItemPayload.model_validate(raw_out)
                    slug = validated.category_slug.strip()
                    if slug not in categories_map:
                        raise ValueError(f"invalid_category_slug:{slug}")
                    if validated.attributes is not None and not isinstance(validated.attributes, dict):
                        raise ValueError("invalid_attributes_type")
                    conf_dec = Decimal(str(validated.confidence_score)).quantize(Decimal("0.01"))
                    if not (Decimal("0.00") <= conf_dec <= Decimal("1.00")):
                        raise ValueError(f"confidence_out_of_range:{conf_dec}")
                except (ValidationError, ValueError, InvalidOperation):
                    cur.execute(
                        """
                        UPDATE products
                           SET classification_status = 'FAILED',
                               classification_source = 'LLM',
                               review_reason = 'INVALID_SCHEMA',
                               enrichment_version = %s,
                               updated_at = NOW()
                         WHERE barcode = %s
                           AND classification_source <> 'MANUAL';
                        """,
                        (target_ver, bc),
                    )
                    stats["failed"] += 1
                    continue

                clean_brand = (validated.brand or "").strip()[:100] or None
                clean_attrs = sanitize_explicit_attributes(validated.attributes)
                cat_name_he, _ = categories_map[slug]
                new_search_text = normalize_search_text(dn, mfg, clean_brand, cat_name_he)

                if slug == "other":
                    stats["other_assigned"] += 1
                if conf_dec < conf_thresh:
                    status = "NEEDS_REVIEW"
                    reason_val: str | None = "LOW_CONFIDENCE"
                    stats["needs_review"] += 1
                else:
                    status = "DONE"
                    reason_val = None
                    stats["done"] += 1

                cur.execute(
                    """
                    UPDATE products
                       SET brand = %s,
                           category_slug = %s,
                           attributes = %s::jsonb,
                           confidence_score = %s,
                           classification_status = %s,
                           classification_source = 'LLM',
                           review_reason = %s,
                           enrichment_version = %s,
                           search_text = %s,
                           updated_at = NOW()
                     WHERE barcode = %s
                       AND classification_source <> 'MANUAL';
                    """,
                    (
                        clean_brand,
                        slug,
                        json.dumps(clean_attrs, ensure_ascii=False),
                        conf_dec,
                        status,
                        reason_val,
                        target_ver,
                        new_search_text,
                        bc,
                    ),
                )
        # Per-batch commit so progress is durable even if a subsequent batch hits a daily Free Tier RPD cap
        conn.commit()
        total_batches = math.ceil(len(pending) / eff_batch_size)
        if stats["batches_processed"] == 1 or stats["batches_processed"] % 10 == 0 or stats["batches_processed"] == total_batches:
            logger.info(
                "Classification progress: batch %d/%d committed (done=%d, needs_review=%d, failed=%d, other=%d, left_pending=%d)",
                stats["batches_processed"],
                total_batches,
                stats["done"],
                stats["needs_review"],
                stats["failed"],
                stats["other_assigned"],
                stats["left_pending"],
            )

    if telemetry_records:
        stats["telemetry"] = {
            "total_http_calls": sum(int(r.get("http_calls") or 1) for r in telemetry_records),
            "last_http_status": telemetry_records[-1]["http_status"],
            "total_latency_ms": round(sum(float(r.get("latency_ms") or 0.0) for r in telemetry_records), 1),
            "response_format_used": telemetry_records[-1]["response_format_used"],
            "reasoning_effort_used": telemetry_records[-1]["reasoning_effort_used"],
            "fallback_triggered": any(bool(r.get("fallback_triggered")) for r in telemetry_records),
            "fallback_events": [e for r in telemetry_records for e in (r.get("fallback_events") or [])],
            "prompt_tokens": sum(int(r["prompt_tokens"]) for r in telemetry_records if r.get("prompt_tokens") is not None),
            "completion_tokens": sum(int(r["completion_tokens"]) for r in telemetry_records if r.get("completion_tokens") is not None),
            "reasoning_tokens": sum(int(r["reasoning_tokens"]) for r in telemetry_records if r.get("reasoning_tokens") is not None),
            "total_tokens": sum(int(r["total_tokens"]) for r in telemetry_records if r.get("total_tokens") is not None),
        }
    return stats
