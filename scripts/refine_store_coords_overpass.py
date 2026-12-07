#!/usr/bin/env python3
"""One-off ODbL-compliant Overpass API refinement for `needs_manual_check` stores.

1. Queries Overpass API once for all nodes/ways/relations with `shop=supermarket`
   (plus `shop=convenience` for Shufersal Express) inside bbox (31.94,34.72,32.14,34.86).
2. Matches each of the 21 `needs_manual_check` rows in `data/store_coordinates.csv`
   against unclaimed chain POIs within 600m (or explicit OSM `addr:street`/mall match
   within 2,000m when Nominatim previously fell back to the far end of a long street).
3. Updates unambiguous matches in `data/store_coordinates.csv` with `source=osm_overpass`
   and `match_quality=precise`, prints a clean summary table of upgraded vs remaining
   `needs_manual_check` stores, and optionally re-syncs the live PostgreSQL `stores` table.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.db import get_psycopg_conn
from app.etl.loader import sync_store_coordinates
from app.etl.normalize import normalize_store_code

BBOX = (31.94, 34.72, 32.14, 34.86)  # south, west, north, east
HOLON_CENTROID = (32.0158, 34.7874)
CSV_PATH = ROOT / "data" / "store_coordinates.csv"
CACHE_PATH = ROOT / "samples" / "_osm_cache" / "overpass_supermarkets_bbox.json"
USER_AGENT = "supermarket-compare/0.2.2 (+https://github.com/smoFF1/supermarket-compare)"

CHAIN_LABELS = {
    "7290058140886": "רמי לוי",
    "7290027600007": "שופרסל",
    "7290803800003": "יוחננוף",
}

CITY_NOISE_WORDS = (
    "תל אביב-יפו",
    "תל אביב יפו",
    "תל אביב",
    'ת"א',
    "ראשון לציון",
    'ראשל"צ',
    "ראשלצ",
    "בת ים",
    "בת-ים",
    "חולון",
    "אזור",
)


@dataclass
class OsmPoi:
    osm_id: str
    lat: float
    lng: float
    shop: str
    display_name: str
    addr_street: str
    addr_housenumber: str
    branch: str
    tags: dict[str, str]


def haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6_371_008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def fetch_overpass_pois(refresh: bool = False) -> list[OsmPoi]:
    """Query Overpass API once for all supermarket/convenience POIs in the target bbox."""
    raw_data: dict[str, Any] | None = None
    if CACHE_PATH.is_file() and not refresh:
        raw_data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    else:
        query = (
            f"[out:json][timeout:25][bbox:{BBOX[0]},{BBOX[1]},{BBOX[2]},{BBOX[3]}];"
            f'(nwr["shop"="supermarket"];nwr["shop"="convenience"];);'
            f"out center tags;"
        )
        endpoints = [
            "https://overpass-api.de/api/interpreter",
            "https://overpass.private.coffee/api/interpreter",
            "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
        ]
        last_err: Exception | None = None
        with httpx.Client(
            transport=httpx.HTTPTransport(local_address="0.0.0.0"),
            headers={"User-Agent": USER_AGENT},
            timeout=httpx.Timeout(25.0, connect=5.0),
        ) as client:
            for url in endpoints:
                try:
                    resp = client.post(url, data={"data": query})
                    resp.raise_for_status()
                    raw_data = resp.json()
                    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
                    CACHE_PATH.write_text(
                        json.dumps(raw_data, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                    break
                except Exception as exc:  # noqa: BLE001
                    last_err = exc
        if raw_data is None:
            raise RuntimeError(f"Overpass API query failed across all endpoints: {last_err}")

    pois: list[OsmPoi] = []
    for el in raw_data.get("elements", []):
        tags: dict[str, str] = {str(k): str(v) for k, v in (el.get("tags") or {}).items()}
        lat = el.get("lat") if "lat" in el else (el.get("center") or {}).get("lat")
        lon = el.get("lon") if "lon" in el else (el.get("center") or {}).get("lon")
        if lat is None or lon is None:
            continue
        disp = (
            tags.get("name:he")
            or tags.get("name")
            or tags.get("brand:he")
            or tags.get("brand")
            or tags.get("name:en")
            or ""
        ).strip()
        pois.append(
            OsmPoi(
                osm_id=f"{el['type']}/{el['id']}",
                lat=float(lat),
                lng=float(lon),
                shop=tags.get("shop", ""),
                display_name=disp,
                addr_street=tags.get("addr:street", "").strip(),
                addr_housenumber=tags.get("addr:housenumber", "").strip(),
                branch=tags.get("branch", "").strip(),
                tags=tags,
            )
        )
    return pois


def matches_chain_brand(poi: OsmPoi, chain_id: str, sub_chain_id: str) -> bool:
    """Return True if the OSM POI shop type and name/brand tags match the target chain."""
    # Allow shop=convenience only for Shufersal Express (sub_chain_id == '7')
    if poi.shop == "convenience":
        if not (chain_id == "7290027600007" and sub_chain_id == "7"):
            return False
    elif poi.shop != "supermarket":
        return False

    blob = " ".join(
        poi.tags.get(k, "")
        for k in (
            "name",
            "name:he",
            "name:en",
            "brand",
            "brand:he",
            "brand:en",
            "operator",
            "operator:he",
            "operator:en",
            "official_name",
            "alt_name",
        )
    ).lower()

    if chain_id == "7290058140886":
        return any(tok in blob for tok in ("רמי לוי", "rami levy", "rami levi", "ramilevy", "שיווק השקמה"))
    if chain_id == "7290027600007":
        return any(tok in blob for tok in ("שופרסל", "shufersal", "supersol", "יוניברס", "universe"))
    if chain_id == "7290803800003":
        return any(tok in blob for tok in ("יוחננוף", "יחננוף", "יוחננוך", "yohananof", "yochananof"))
    return False


def _norm_he_phrase(text: str | None) -> str:
    if not text:
        return ""
    s = text.strip()
    if s.lower() == "unknown":
        return ""
    for cw in CITY_NOISE_WORDS:
        s = s.replace(cw, " ")
    s = s.replace("רח'", " ").replace("רחוב ", " ").replace("שד'", " ").replace("שדרות ", " ")
    s = re.sub(r"\d+", " ", s)
    s = re.sub(r"[\"'׳״\-–_,./()]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def extract_street_or_mall_hint(address_raw: str | None, store_name: str) -> str:
    """Extract normalized street/mall phrase from `address_raw` (or `store_name` when unknown)."""
    addr_clean = _norm_he_phrase(address_raw)
    if len(addr_clean) >= 3:
        return addr_clean
    name_clean = _norm_he_phrase(store_name)
    for fmt_word in ("שופרסל", "דיל", "שלי", "אקספרס", "יוניברס", "רמי לוי", "יוחננוף"):
        name_clean = name_clean.replace(fmt_word, " ")
    name_clean = re.sub(r"\s+", " ", name_clean).strip()
    return name_clean if len(name_clean) >= 3 else ""


def load_store_metadata() -> dict[tuple[str, str, str], dict[str, str]]:
    """Fetch store names/addresses from PostgreSQL `stores` table."""
    meta: dict[tuple[str, str, str], dict[str, str]] = {}
    with get_psycopg_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT chain_id, sub_chain_id, store_code,
                       COALESCE(sub_chain_name, ''),
                       COALESCE(name, ''),
                       COALESCE(address_raw, ''),
                       COALESCE(city, '')
                  FROM stores
                 WHERE is_tracked = TRUE;
                """
            )
            for cid, sub_id, scode, sub_name, name, addr, city in cur.fetchall():
                key = (str(cid), normalize_store_code(str(sub_id)), normalize_store_code(str(scode)))
                meta[key] = {
                    "sub_chain_name": str(sub_name),
                    "name": str(name),
                    "address_raw": str(addr),
                    "city": str(city),
                }
                # Fallback key by (chain_id, store_code) for sub_chain_id mismatches
                meta.setdefault((str(cid), "*", normalize_store_code(str(scode))), meta[key])
    return meta


def diagnose_unmatched(
    lat: float,
    lng: float,
    chain_id: str,
    sub_id: str,
    all_pois: list[OsmPoi],
    claimed_osm_ids: set[str],
) -> str:
    """Return a concise human-readable explanation for why a store remained `needs_manual_check`."""
    chain_cands = [
        (haversine_m(lat, lng, p.lat, p.lng), p)
        for p in all_pois
        if matches_chain_brand(p, chain_id, sub_id)
    ]
    chain_cands.sort(key=lambda x: x[0])
    within_600 = [(d, p) for d, p in chain_cands if d <= 600.0]
    if within_600:
        d0, p0 = within_600[0]
        if p0.osm_id in claimed_osm_ids:
            return f"Closest chain POI ({p0.osm_id} '{p0.display_name}' @ {d0:.0f}m) already belongs to a precise store"
        if len(within_600) > 1:
            return f"Multiple ({len(within_600)}) chain POIs within 600m — ambiguous"
        return (
            f"Untagged POI ({p0.osm_id} '{p0.display_name}' @ {d0:.0f}m) sits near competing "
            f"needs_manual_check store — kept for manual check"
        )

    # Check if there is an unnamed or differently-branded supermarket very close (<60m)
    very_close = [
        (haversine_m(lat, lng, p.lat, p.lng), p)
        for p in all_pois
        if haversine_m(lat, lng, p.lat, p.lng) <= 60.0
    ]
    very_close.sort(key=lambda x: x[0])
    if very_close:
        d_vc, p_vc = very_close[0]
        if not p_vc.display_name:
            return f"Unnamed OSM {p_vc.shop} ({p_vc.osm_id}) at {d_vc:.0f}m (missing brand/name tag in OSM)"
        return f"OSM POI at {d_vc:.0f}m is tagged '{p_vc.display_name}' ({p_vc.osm_id}) — possible rebrand, verify manually"

    if chain_cands:
        d_near, p_near = chain_cands[0]
        return f"No chain POI within 600m (nearest '{p_near.display_name}' is {d_near:.0f}m away)"
    return "No chain POI found in bbox"


def main() -> int:
    parser = argparse.ArgumentParser(description="Refine needs_manual_check store coords via Overpass API")
    parser.add_argument("--refresh", action="store_true", help="Force fresh Overpass API HTTP query")
    parser.add_argument("--dry-run", action="store_true", help="Print tables without writing CSV or syncing DB")
    parser.add_argument("--sync-db", action="store_true", help="Re-sync updated store_coordinates.csv to PostgreSQL")
    args = parser.parse_args()

    pois = fetch_overpass_pois(refresh=args.refresh)
    store_meta = load_store_metadata()

    with CSV_PATH.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        rows = list(reader)

    # Identify OSM POIs already belonging to an existing `precise` store of the same chain (within 80m)
    claimed_by_precise: dict[str, set[str]] = {}
    for r in rows:
        if r["match_quality"].strip() != "precise":
            continue
        cid = r["chain_id"].strip()
        sub_id = normalize_store_code(r["sub_chain_id"])
        rlat, rlng = float(r["lat"]), float(r["lng"])
        for p in pois:
            if matches_chain_brand(p, cid, sub_id) and haversine_m(rlat, rlng, p.lat, p.lng) <= 80.0:
                claimed_by_precise.setdefault(cid, set()).add(p.osm_id)

    manual_rows = [r for r in rows if r["match_quality"].strip() == "needs_manual_check"]

    # Precompute how many `needs_manual_check` stores of the same chain lie within 700m of each untagged POI
    poi_manual_competitors: dict[tuple[str, str], int] = {}
    for r in manual_rows:
        cid = r["chain_id"].strip()
        sub_id = normalize_store_code(r["sub_chain_id"])
        rlat, rlng = float(r["lat"]), float(r["lng"])
        for p in pois:
            if not matches_chain_brand(p, cid, sub_id):
                continue
            if p.osm_id in claimed_by_precise.get(cid, set()):
                continue
            if haversine_m(rlat, rlng, p.lat, p.lng) <= 700.0:
                poi_manual_competitors[(cid, p.osm_id)] = poi_manual_competitors.get((cid, p.osm_id), 0) + 1

    upgraded_summary: list[dict[str, Any]] = []
    remaining_summary: list[dict[str, Any]] = []
    newly_claimed: dict[str, set[str]] = {}

    for r in rows:
        if r["match_quality"].strip() != "needs_manual_check":
            continue

        cid = r["chain_id"].strip()
        sub_id = normalize_store_code(r["sub_chain_id"])
        scode = normalize_store_code(r["store_code"])
        old_lat, old_lng = float(r["lat"]), float(r["lng"])

        meta = store_meta.get((cid, sub_id, scode)) or store_meta.get((cid, "*", scode)) or {
            "sub_chain_name": "",
            "name": f"Store {scode}",
            "address_raw": "",
            "city": "",
        }
        already_claimed = claimed_by_precise.get(cid, set()) | newly_claimed.get(cid, set())

        unclaimed_cands = [
            (haversine_m(old_lat, old_lng, p.lat, p.lng), p)
            for p in pois
            if matches_chain_brand(p, cid, sub_id) and p.osm_id not in already_claimed
        ]
        unclaimed_cands.sort(key=lambda x: x[0])

        within_600 = [(d, p) for d, p in unclaimed_cands if d <= 600.0]
        chosen: tuple[float, OsmPoi, str] | None = None

        if len(within_600) == 1:
            d_m, cand_poi = within_600[0]
            has_explicit_addr_tag = bool(cand_poi.addr_street or cand_poi.branch)
            competing_stores = poi_manual_competitors.get((cid, cand_poi.osm_id), 0)
            if has_explicit_addr_tag or competing_stores <= 1:
                chosen = (d_m, cand_poi, "<=600m unique POI")
        elif len(within_600) == 0:
            # Fallback specified in prompt: match street/mall name on OSM POI within 2,000m
            hint = extract_street_or_mall_hint(meta["address_raw"], meta["name"])
            if hint:
                street_matches = []
                for d_m, p in unclaimed_cands:
                    if d_m > 2000.0:
                        continue
                    poi_street = _norm_he_phrase(f"{p.addr_street} {p.branch}")
                    if poi_street and (hint in poi_street or poi_street in hint):
                        street_matches.append((d_m, p))
                if len(street_matches) == 1:
                    d_m, cand_poi = street_matches[0]
                    chosen = (d_m, cand_poi, f"street match ('{cand_poi.addr_street}')")

        if chosen is not None:
            shift_m, poi, match_mode = chosen
            newly_claimed.setdefault(cid, set()).add(poi.osm_id)
            old_holon_m = haversine_m(HOLON_CENTROID[0], HOLON_CENTROID[1], old_lat, old_lng)
            new_holon_m = haversine_m(HOLON_CENTROID[0], HOLON_CENTROID[1], poi.lat, poi.lng)

            r["lat"] = f"{poi.lat:.6f}"
            r["lng"] = f"{poi.lng:.6f}"
            r["source"] = "osm_overpass"
            r["match_quality"] = "precise"

            poi_addr = f"{poi.addr_street} {poi.addr_housenumber}".strip()
            osm_label = f"{poi.display_name}" + (f" ({poi_addr})" if poi_addr else "") + f" [{poi.osm_id}]"
            upgraded_summary.append(
                {
                    "chain": CHAIN_LABELS.get(cid, cid),
                    "sub_id": sub_id,
                    "store_code": scode,
                    "store_name": meta["name"],
                    "address_raw": meta["address_raw"],
                    "city": meta["city"],
                    "old_coords": f"({old_lat:.6f}, {old_lng:.6f})",
                    "new_coords": f"({poi.lat:.6f}, {poi.lng:.6f})",
                    "shift_m": shift_m,
                    "old_holon_m": old_holon_m,
                    "new_holon_m": new_holon_m,
                    "osm_label": osm_label,
                    "match_mode": match_mode,
                }
            )
        else:
            reason = diagnose_unmatched(
                old_lat,
                old_lng,
                cid,
                sub_id,
                pois,
                claimed_by_precise.get(cid, set()) | newly_claimed.get(cid, set()),
            )
            remaining_summary.append(
                {
                    "chain": CHAIN_LABELS.get(cid, cid),
                    "sub_id": sub_id,
                    "store_code": scode,
                    "store_name": meta["name"],
                    "address_raw": meta["address_raw"],
                    "city": meta["city"],
                    "coords": f"({old_lat:.6f}, {old_lng:.6f})",
                    "reason": reason,
                }
            )

    print(f"Overpass POIs fetched in bbox {BBOX}: {len(pois)}")
    print(
        f"Refinement summary: {len(upgraded_summary)}/{len(manual_rows)} upgraded to `precise` (`osm_overpass`), "
        f"{len(remaining_summary)}/{len(manual_rows)} remain `needs_manual_check` "
        f"(total precise now: {sum(1 for r in rows if r['match_quality'] == 'precise')}/{len(rows)}).\n"
    )

    print("=== UPGRADED TO `precise` (`source=osm_overpass`) ===")
    print(
        "| Chain | Code | Store Name (XML Address) | Old -> New Coords | Shift (m) | Holon Dist Old -> New (m) | Matched OSM POI & Mode |"
    )
    print("| --- | --- | --- | --- | ---: | ---: | --- |")
    for u in upgraded_summary:
        addr_part = f" ({u['address_raw']})" if u["address_raw"] and u["address_raw"] != "unknown" else ""
        print(
            f"| {u['chain']} | `{u['sub_id']}:{u['store_code']}` | {u['store_name']}{addr_part} | "
            f"`{u['old_coords']}` -> `{u['new_coords']}` | {u['shift_m']:.1f}m | "
            f"{u['old_holon_m']:.0f}m -> {u['new_holon_m']:.0f}m | {u['osm_label']} ({u['match_mode']}) |"
        )

    print("\n=== REMAINING `needs_manual_check` ===")
    print("| Chain | Code | Store Name | XML Address | City | Current Coords | Reason |")
    print("| --- | --- | --- | --- | --- | --- | --- |")
    for rem in remaining_summary:
        print(
            f"| {rem['chain']} | `{rem['sub_id']}:{rem['store_code']}` | {rem['store_name']} | "
            f"{rem['address_raw'] or '—'} | {rem['city'] or '—'} | `{rem['coords']}` | {rem['reason']} |"
        )

    if not args.dry_run:
        fieldnames = ["chain_id", "sub_chain_id", "store_code", "lat", "lng", "source", "match_quality"]
        with CSV_PATH.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        print(f"\nUpdated {CSV_PATH} ({len(upgraded_summary)} rows upgraded).")

        if args.sync_db:
            with get_psycopg_conn() as conn:
                synced = sync_store_coordinates(conn, CSV_PATH, strict_all_rows=True)
            print(f"Re-synced {synced} tracked stores to live PostgreSQL database.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
