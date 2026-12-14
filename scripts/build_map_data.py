"""
Build js/mapdata.js for the website's "Map" tab.

    python3 scripts/build_map_data.py

Reads   data_download_log.xlsx          (Season, Competition, Arena, Location)
        data/map_extra_events.csv       events missing from the log, or with a blank location
                                        (one row per event; a row here wins over the log)
        data/map_venues.csv             one row per Location with its latitude / longitude
Writes  js/mapdata.js
        data/map_venues.csv             new locations are added here

Coordinates are looked up ONCE and saved in data/map_venues.csv, so the site never
needs the internet. To fix a dot that's in the wrong place, edit lat/lon in that CSV
and re-run this script. New locations are looked up automatically if the optional
geonamescache package is installed (pip install geonamescache, works offline);
otherwise the script tells you which rows to fill in by hand.
Requires openpyxl  (pip install openpyxl)
"""
from __future__ import annotations

import csv
import json
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_data_log import read_download_log, season_label  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
VENUES_CSV = ROOT / "data" / "map_venues.csv"
EXTRA_CSV = ROOT / "data" / "map_extra_events.csv"
OUT = ROOT / "js" / "mapdata.js"

# Country codes in the log (ISU/IOC style) -> ISO 2-letter, for the coordinate lookup
IOC_TO_ISO2 = {
    "AUT": "AT", "BLR": "BY", "CAN": "CA", "CHN": "CN", "CRO": "HR", "CZE": "CZ", "ESP": "ES",
    "EST": "EE", "FIN": "FI", "FRA": "FR", "GBR": "GB", "GER": "DE", "HUN": "HU", "ITA": "IT",
    "JPN": "JP", "KOR": "KR", "LTU": "LT", "LAT": "LV", "NED": "NL", "POL": "PL", "RUS": "RU",
    "SLO": "SI", "SUI": "CH", "SVK": "SK", "SWE": "SE", "TPE": "TW", "USA": "US", "AUS": "AU",
    "BUL": "BG", "DEN": "DK", "NOR": "NO", "ROU": "RO", "UKR": "UA", "KAZ": "KZ", "GEO": "GE",
    "ARM": "AM", "AZE": "AZ", "ISR": "IL", "TUR": "TR", "SRB": "RS", "BEL": "BE", "IRL": "IE",
}
# geonames codes for Canadian provinces (US states use their usual 2-letter codes)
CA_PROVINCES = {"AB": "01", "BC": "02", "MB": "03", "NB": "04", "NL": "05", "NS": "07", "ON": "08",
                "PE": "09", "QC": "10", "SK": "11"}
# Spellings in the log that the lookup wouldn't recognise
CITY_ALIASES = {"Kauras": "Kaunas", "Lethbrige": "Lethbridge", "Torino": "Turin", "Taipei City": "Taipei",
                "Saitama City": "Saitama", "Miyagi": "Sendai", "Quebec City": "Quebec"}


def split_location(loc: str) -> tuple[str, str, str]:
    """'Portland, OR / USA' -> ('Portland', 'OR', 'USA');  'Aichi, Nagoya / JPN' -> ('Aichi', 'Nagoya', 'JPN')."""
    place, _, country = loc.rpartition("/")
    place = re.sub(r"(?<=[a-z])\s+([A-Z]{2})\s*$", r", \1", place.strip())   # "London ON" -> "London, ON"
    parts = [p.strip() for p in place.split(",") if p.strip()]
    return parts[0] if parts else place.strip(), (parts[1] if len(parts) > 1 else ""), country.strip()


def city_label(loc: str) -> str:
    city, region, _ = split_location(loc)
    return f"{city}, {region}" if region and len(region) > 2 else city   # "Aichi, Nagoya" keeps both; "Portland, OR" -> "Portland"


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8-sig") as f:
        return [{k.strip().lower(): (v or "").strip() for k, v in r.items() if k} for r in csv.DictReader(f)]


def geocode(loc: str):
    """Best guess at (lat, lon) using the offline geonamescache package, or None."""
    try:
        import geonamescache
    except ImportError:
        return None
    gc = geonamescache.GeonamesCache(min_city_population=500)
    city, region, ioc = split_location(loc)
    iso2 = IOC_TO_ISO2.get(ioc)
    names = [CITY_ALIASES.get(n, n) for n in (region, city) if n and len(n) > 2] or [city]
    for name in names:
        hits = [c for c in gc.search_cities(name, case_sensitive=False, contains_search=False)
                if not iso2 or c["countrycode"] == iso2]
        hits = [c for c in hits if c["name"].lower() == name.lower()] or hits   # exact name first
        if region and len(region) == 2:                      # US state / Canadian province code
            code = CA_PROVINCES.get(region, region) if iso2 == "CA" else region
            hits = [c for c in hits if c.get("admin1code") == code]   # no match: leave it for a hand fix
        if hits:
            best = max(hits, key=lambda c: c.get("population", 0))
            return round(best["latitude"], 4), round(best["longitude"], 4)
    return None


def main():
    log = [e for e in read_download_log() if e["status"].lower() == "complete"]
    events = {(e["season"], e["competition"]): {k: e[k] for k in ("season", "competition", "arena", "location")} for e in log}
    for r in read_csv(EXTRA_CSV):
        if r.get("season") and r.get("competition"):
            season = season_label(r["season"]) if "Season" in r["season"] else r["season"].replace("-", "–")
            events[(season, r["competition"])] = {"season": season, "competition": r["competition"],
                                                  "arena": r.get("arena", ""), "location": r.get("location", "")}

    venues = {r["location"]: r for r in read_csv(VENUES_CSV) if r.get("location")}
    added, todo = [], []
    for e in events.values():
        loc = e["location"]
        if not loc:
            continue
        v = venues.setdefault(loc, {"location": loc, "lat": "", "lon": "", "note": ""})
        if not (v.get("lat") and v.get("lon")):
            hit = geocode(loc)
            if hit:
                v["lat"], v["lon"], v["note"] = str(hit[0]), str(hit[1]), "auto-filled, please check"
                added.append(loc)
            else:
                todo.append(loc)

    VENUES_CSV.parent.mkdir(parents=True, exist_ok=True)
    with VENUES_CSV.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["location", "lat", "lon", "note"], extrasaction="ignore")
        w.writeheader()
        for loc in sorted(venues):
            w.writerow(venues[loc])

    out_venues = []
    for loc, v in sorted(venues.items()):
        try:
            lat, lon = float(v["lat"]), float(v["lon"])
        except (TypeError, ValueError):
            continue
        city, _, ioc = split_location(loc)
        out_venues.append({"location": loc, "city": city_label(loc), "country": ioc, "lat": lat, "lon": lon})
    no_location = sorted(f"{s} {c}" for (s, c), e in events.items() if not e["location"])

    data = {"generated": date.today().isoformat(), "venues": out_venues,
            "events": sorted(events.values(), key=lambda e: (e["season"], e["competition"])), "noLocation": no_location}
    header = ("// AUTO-GENERATED by scripts/build_map_data.py — edit data_download_log.xlsx, "
              "data/map_venues.csv or data/map_extra_events.csv, not this file.\n")
    OUT.write_text(header + "window.AXEL_MAPDATA = " + json.dumps(data, separators=(",", ":"), ensure_ascii=False) + ";\n",
                   encoding="utf-8")
    print(f"✓ {len(events)} events at {len(out_venues)} locations → js/mapdata.js")
    for loc in added:
        print(f"  • looked up coordinates for {loc!r}: check them in data/map_venues.csv")
    for loc in todo:
        print(f"  ⚠ no coordinates for {loc!r}: add lat/lon in data/map_venues.csv and re-run")
    for name in no_location:
        print(f"  ⚠ {name} has no location: add it to data_download_log.xlsx or data/map_extra_events.csv")


if __name__ == "__main__":
    main()
