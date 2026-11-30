#!/usr/bin/env python3
"""Geocode tracked v1 stores using OpenStreetMap Nominatim (ODbL).

- Chains: RAMI_LEVY, YOHANANOF, SHUFERSAL (grocery sub-chains 1, 2, 7, 8 only).
- Localities: Holon (6600), Bat Yam (6200), Rishon LeZion (8300), Azor (565), Tel Aviv-Yafo (5000).
- Identifies project in User-Agent per OSM Nominatim usage policy.
- Strictly enforces <= 1 request/sec (>= 1.15s delay between HTTP calls).
- Caches all responses in raw/_osm_cache/nominatim_cache.json.
- Writes data/store_coordinates.csv (capped at 60 nearest to Holon centroid)
  with columns: chain_id,sub_chain_id,store_code,lat,lng,source,match_quality
- Writes raw/_osm_cache/m2_stores_audit.json with full audit details (including
  M1 Holon coordinate comparison and needs_manual_check list).
"""
from __future__ import annotations

import csv
import json
import math
import re
import sys
import time
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.etl.downloader import IlSupermarketDownloader
from app.etl.normalize import CHAINS_REGISTRY, parse_filename_published_at
from app.etl.parser import StoreRecord, load_cbs_localities, parse_stores_xml

RAW_DIR = ROOT / "raw"
SAMPLES_DIR = ROOT / "samples"
DATA_DIR = ROOT / "data"
CACHE_DIR = SAMPLES_DIR / "_osm_cache"
CACHE_FILE = CACHE_DIR / "nominatim_cache.json"
AUDIT_FILE = CACHE_DIR / "m2_stores_audit.json"

HOLON_CENTROID = (32.0158, 34.7874)
MAX_STORES = 60

TARGET_CBS = {
    "6600": "חולון",
    "6200": "בת ים",
    "8300": "ראשון לציון",
    "565": "אזור",
    "5000": "תל אביב-יפו",
}
SHUFERSAL_ALLOWED_SUBCHAINS = {"1", "2", "7", "8"}

USER_AGENT = (
    "supermarket-compare-il/0.2 "
    "(https://github.com/smoFF1; ODbL portfolio store geocoder)"
)

# Previous M1 coordinates recorded before M2 re-verification
M1_PREVIOUS_COORDS = {
    ("7290058140886", "1", "50"): (32.02520, 34.79780, "web search estimate (mivnecenters / waze summary) labeled osm"),
    ("7290058140886", "1", "718"): (32.02247, 34.77826, "web search estimate (easy.co.il WGS84 summary) labeled osm"),
}


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def infer_yohananof_locality(st: StoreRecord) -> str | None:
    """Yohananof sets <City>0</City> on all stores; infer only for the 5 target localities."""
    txt = f"{st.name} {st.address_raw or ''}"
    if "חולון" in txt:
        return "חולון"
    if "בת ים" in txt or "בת-ים" in txt:
        return "בת ים"
    if any(k in txt for k in ("ראשלצ", 'ראשל"צ', "ראשון לציון", "קניון הבאר")):
        return "ראשון לציון"
    if any(k in txt for k in ("תל אביב", 'ת"א', "יד אליהו", "יפו")):
        return "תל אביב-יפו"
    return None


def clean_hebrew_street(raw_addr: str | None, store_name: str, city_he: str) -> tuple[str | None, bool]:
    """Normalize Israeli XML street strings for Nominatim.

    Returns (cleaned_street_or_none, has_house_number).
    """
    if not raw_addr:
        return None, False
    s = raw_addr.strip()
    if not s or s.lower() == "unknown" or s == city_he:
        return None, False

    # Strip common mall / floor / corner noise while preserving street + house number
    s = s.replace("גולדהמאיר", "גולדה מאיר")
    s = s.replace("זבוטינסקי", "ז'בוטינסקי")
    s = s.replace("דיזינגוף", "דיזנגוף")
    s = s.replace("ארלוזרוב", "ארלוזורוב")
    s = s.replace("ירושליים", "ירושלים")
    s = s.replace("יהודה מכבי", "יהודה המכבי")
    s = s.replace("אחי מאיר", "אבא אחימאיר")
    if city_he == "תל אביב-יפו":
        s = re.sub(r"^הדרור\b", "דרור", s)
    s = s.replace("רח'", "").replace("רחוב ", "")
    s = re.sub(r"([א-ת])(\d)", r"\1 \2", s)
    s = re.sub(r",.*$", "", s)
    s = re.sub(r"\bק\.?\s*שר.*$", "", s)
    s = re.sub(r"\bמתחם.*$", "", s)
    s = re.sub(r"\bפינת.*$", "", s)
    s = re.sub(r"\s+", " ", s).strip()

    # Handle reversed "124 אבן גבירול" -> "אבן גבירול 124"
    m_rev = re.match(r"^(\d+[א-ת]?)\s+(.+)$", s)
    if m_rev:
        s = f"{m_rev.group(2).strip()} {m_rev.group(1)}"

    # Special case: "חולון הפלד 270" or city prefix in address
    if s.startswith(city_he + " "):
        s = s[len(city_he) :].strip()

    has_num = bool(re.search(r"\b\d+\b", s))
    return (s if s else None), has_num


class NominatimGeocoder:
    def __init__(self, cache_path: Path) -> None:
        self.cache_path = cache_path
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        if self.cache_path.exists():
            self.cache: dict[str, Any] = json.loads(self.cache_path.read_text(encoding="utf-8"))
        else:
            self.cache = {}
        self._last_req_ts = 0.0
        self.client = httpx.Client(
            headers={"User-Agent": USER_AGENT, "Accept-Language": "he,en"},
            timeout=20.0,
        )

    def _save_cache(self) -> None:
        self.cache_path.write_text(
            json.dumps(self.cache, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def query(self, params: dict[str, str]) -> list[dict[str, Any]]:
        key = json.dumps(params, sort_keys=True, ensure_ascii=False)
        if key in self.cache:
            return self.cache[key]

        elapsed = time.monotonic() - self._last_req_ts
        if elapsed < 1.15:
            time.sleep(1.15 - elapsed)

        resp = self.client.get(
            "https://nominatim.openstreetmap.org/search",
            params={**params, "format": "jsonv2", "addressdetails": "1", "countrycodes": "il", "limit": "5"},
        )
        self._last_req_ts = time.monotonic()
        resp.raise_for_status()
        data = resp.json()
        self.cache[key] = data
        self._save_cache()
        return data

    def geocode_store(
        self, chain_name_he: str, st: StoreRecord, locality_he: str
    ) -> dict[str, Any]:
        street_clean, has_num = clean_hebrew_street(st.address_raw, st.name, locality_he)
        queries_tried: list[tuple[str, dict[str, str]]] = []

        if street_clean:
            queries_tried.append(
                ("structured_street", {"street": street_clean, "city": locality_he})
            )
            queries_tried.append(
                ("freeform_street", {"q": f"{street_clean}, {locality_he}, ישראל"})
            )
            # Without house number if street+number isn't mapped in OSM
            street_no_num = re.sub(r"\s*\d+[א-ת]?\b", "", street_clean).strip()
            if street_no_num and street_no_num != street_clean:
                queries_tried.append(
                    ("street_only", {"street": street_no_num, "city": locality_he})
                )

        # Try store name + locality (e.g. "קניון הבאר, ראשון לציון", "נחלת יצחק, תל אביב-יפו")
        name_clean = (
            st.name.replace('ת"א', "תל אביב")
            .replace('ראשל"צ', "ראשון לציון")
            .replace("ראשלצ", "ראשון לציון")
            .replace("-", " ")
        )
        name_clean = re.sub(r"\b(שלי|דיל|אקספרס|יוניברס|שופרסל)\b", "", name_clean).strip()
        if name_clean and name_clean != locality_he:
            queries_tried.append(
                ("poi_or_area_name", {"q": f"{chain_name_he} {name_clean}, {locality_he}"})
            )
            queries_tried.append(
                ("area_name", {"q": f"{name_clean}, {locality_he}"})
            )

        # Final fallback: locality centroid from OSM
        queries_tried.append(("locality_fallback", {"q": f"{locality_he}, ישראל"}))

        locality_tokens = {
            "חולון": ("חולון", "holon"),
            "בת ים": ("בת ים", "בת-ים", "bat yam"),
            "ראשון לציון": ("ראשון לציון", "ראשון-לציון", "rishon"),
            "אזור": ("אזור", "azor"),
            "תל אביב-יפו": ("תל אביב", "יפו", "tel aviv"),
        }.get(locality_he, (locality_he,))

        def _eval_hit(stage: str, h: dict[str, Any]) -> dict[str, Any] | None:
            lat = round(float(h["lat"]), 6)
            lng = round(float(h["lon"]), 6)
            if haversine_km(HOLON_CENTROID[0], HOLON_CENTROID[1], lat, lng) > 20.0:
                return None
            disp = h.get("display_name", "")
            disp_low = disp.lower()
            if stage != "locality_fallback" and not any(tok in disp_low for tok in locality_tokens):
                return None

            cat = h.get("category", "")
            typ = h.get("type", "")
            addr_det = h.get("address") or {}
            is_precise = False
            if stage in ("structured_street", "freeform_street") and street_clean and has_num:
                if "house_number" in addr_det or cat in ("building", "shop", "amenity", "office") or typ in (
                    "house",
                    "building",
                    "supermarket",
                    "retail",
                    "commercial",
                    "yes",
                    "apartments",
                ):
                    is_precise = True
            return {
                "lat": lat,
                "lng": lng,
                "source": "osm",
                "match_quality": "precise" if is_precise else "needs_manual_check",
                "osm_stage": stage,
                "osm_category": cat,
                "osm_type": typ,
                "osm_display_name": disp,
                "has_house_number_in_osm": "house_number" in addr_det,
            }

        fallback_candidate: dict[str, Any] | None = None
        for stage, params in queries_tried:
            hits = self.query(params)
            if not hits:
                continue
            evaluated = [res for h in hits if (res := _eval_hit(stage, h)) is not None]
            if not evaluated:
                continue
            precise_hits = [r for r in evaluated if r["match_quality"] == "precise"]
            if precise_hits:
                return precise_hits[0]
            if fallback_candidate is None:
                fallback_candidate = evaluated[0]
            # If we already tried both street stages and got a valid street-level fallback, stop early
            if fallback_candidate is not None and stage in ("freeform_street", "street_only", "area_name", "locality_fallback"):
                return fallback_candidate

        if fallback_candidate is not None:
            return fallback_candidate

        raise RuntimeError(f"OSM failed even on locality fallback for {st}")


def latest_stores_xml(scraper_key: str) -> Path:
    files: list[Path] = []
    for base in (RAW_DIR / scraper_key, SAMPLES_DIR / scraper_key, CACHE_DIR / scraper_key):
        if base.is_dir():
            files.extend(p for p in base.glob("Stores*") if p.is_file())
    if not files:
        dl = IlSupermarketDownloader(CACHE_DIR)
        dl.download_stores(scraper_key)
        files = sorted((CACHE_DIR / scraper_key).glob("Stores*"))
    min_dt = parse_filename_published_at("19700101")
    return max(files, key=lambda p: (parse_filename_published_at(p.name) or min_dt, p.name))


def main() -> int:
    cbs_map = load_cbs_localities(DATA_DIR / "cbs_localities.csv")
    geocoder = NominatimGeocoder(CACHE_FILE)

    candidates: list[dict[str, Any]] = []
    for scraper_key in ("RAMI_LEVY", "YOHANANOF", "SHUFERSAL"):
        meta = CHAINS_REGISTRY[scraper_key]
        chain_id = str(meta["chain_id"])
        chain_he = str(meta["name_he"])
        sfile = latest_stores_xml(scraper_key)
        records = parse_stores_xml(sfile, cbs_map=cbs_map, fallback_chain_id=chain_id)

        for st in records:
            if scraper_key == "SHUFERSAL" and st.sub_chain_id not in SHUFERSAL_ALLOWED_SUBCHAINS:
                continue

            locality: str | None = None
            if st.city_code_raw and st.city_code_raw.isdigit():
                c_norm = st.city_code_raw.lstrip("0") or "0"
                locality = TARGET_CBS.get(c_norm)
            if locality is None and scraper_key == "YOHANANOF":
                locality = infer_yohananof_locality(st)

            if locality is None:
                continue

            geo = geocoder.geocode_store(chain_he, st, locality)
            dist_km = round(
                haversine_km(HOLON_CENTROID[0], HOLON_CENTROID[1], geo["lat"], geo["lng"]), 2
            )
            candidates.append(
                {
                    "scraper_key": scraper_key,
                    "chain_id": chain_id,
                    "chain_name_he": chain_he,
                    "sub_chain_id": st.sub_chain_id,
                    "store_code": st.store_code,
                    "name": st.name,
                    "address_raw": st.address_raw,
                    "locality": locality,
                    "cbs_code_raw": st.city_code_raw,
                    "distance_to_holon_km": dist_km,
                    **geo,
                }
            )
            print(
                f"[{len(candidates):02d}] {scraper_key} #{st.store_code} ({st.name}, {locality}) -> "
                f"{geo['lat']},{geo['lng']} [{geo['match_quality']} via {geo['osm_stage']}]",
                flush=True,
            )

    # Sort by distance to Holon centroid and cap at 60
    candidates.sort(key=lambda x: (x["distance_to_holon_km"], x["chain_id"], int(x["store_code"])))
    selected = candidates[:MAX_STORES]

    # Compare M1 Holon coordinates against live OSM Nominatim
    m1_reverification = []
    for item in selected:
        k = (item["chain_id"], item["sub_chain_id"], item["store_code"])
        if k in M1_PREVIOUS_COORDS:
            old_lat, old_lng, old_src = M1_PREVIOUS_COORDS[k]
            delta_m = round(haversine_km(old_lat, old_lng, item["lat"], item["lng"]) * 1000.0, 1)
            m1_reverification.append(
                {
                    "store_code": item["store_code"],
                    "name": item["name"],
                    "address_raw": item["address_raw"],
                    "m1_lat": old_lat,
                    "m1_lng": old_lng,
                    "m1_original_source": old_src,
                    "m2_osm_lat": item["lat"],
                    "m2_osm_lng": item["lng"],
                    "delta_meters": delta_m,
                    "match_quality": item["match_quality"],
                    "osm_display_name": item["osm_display_name"],
                }
            )

    out_csv = DATA_DIR / "store_coordinates.csv"
    with out_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(
            ["chain_id", "sub_chain_id", "store_code", "lat", "lng", "source", "match_quality"]
        )
        for s in selected:
            writer.writerow(
                [
                    s["chain_id"],
                    s["sub_chain_id"],
                    s["store_code"],
                    f"{s['lat']:.6f}",
                    f"{s['lng']:.6f}",
                    s["source"],
                    s["match_quality"],
                ]
            )

    audit = {
        "total_candidates_in_localities": len(candidates),
        "selected_capped_count": len(selected),
        "precise_count": sum(1 for s in selected if s["match_quality"] == "precise"),
        "needs_manual_check_count": sum(
            1 for s in selected if s["match_quality"] == "needs_manual_check"
        ),
        "m1_holon_reverification": m1_reverification,
        "selected_stores": selected,
        "needs_manual_check_stores": [
            s for s in selected if s["match_quality"] == "needs_manual_check"
        ],
    }
    AUDIT_FILE.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"\nDone: {len(selected)}/{len(candidates)} stores written to {out_csv} "
        f"(precise={audit['precise_count']}, needs_manual_check={audit['needs_manual_check_count']})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
