# Author: RawNuke
# Copyright (c) 2026 RawNuke. All rights reserved.
#
# This script turns the researched incident files in data/raw into the one data
# file the map page reads. It merges the files, drops repeated reports of the
# same event, finds a map position for every incident, groups nearby incidents
# into clusters and counts incidents per district. The result is written to
# data/map-data.js as a single JavaScript object called FRAUD_DATA, which lets
# the page open straight from the folder without a web server.
#
# Positions come first from the Google Geocoding API when the project's Maps
# key is present in the GOOGLE_MAPS_API_KEY environment variable, and otherwise
# from OpenStreetMap's Nominatim search service at one request a second. Every
# answer is cached in data/ so later runs make no new requests for places
# already looked up. The key itself is never written to any file.

import json
import math
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RAW = Path(sys.argv[sys.argv.index("--raw") + 1]) if "--raw" in sys.argv else ROOT / "data" / "raw"
CACHE_FILE = ROOT / "data" / "geocode_cache.json"
GCACHE_FILE = ROOT / "data" / "geocode_cache_google.json"
DISTRICTS_FILE = ROOT / "data" / "districts.geojson"
FINDINGS_FILE = ROOT / "data" / "findings.json"
OUT_JS = ROOT / "data" / "map-data.js"
OUT_JSON = ROOT / "data" / "incidents.json"

# The box that counts as Delhi NCR plus the Mewat and Bharatpur belt.
BOX = (76.0, 26.8, 78.3, 29.4)  # west, south, east, north

CATEGORY_LABELS = {
    "fake_call_centre": "Fake call centre",
    "digital_arrest": "Digital arrest",
    "investment_trading": "Investment or trading scam",
    "job_task": "Job or task scam",
    "sextortion": "Sextortion",
    "kyc_otp_bank": "KYC, OTP or bank impersonation",
    "loan_app": "Loan app",
    "mule_accounts": "Mule bank accounts",
    "sim_card_supply": "SIM card supply",
    "customer_care_impersonation": "Fake customer care",
    "courier_parcel": "Courier or parcel scam",
    "online_shopping": "Online shopping fraud",
    "impersonation_other": "Other impersonation",
    "other": "Other",
}


def load_raw():
    records = []
    for path in sorted(RAW.glob("*.json")):
        if path.name == "official_stats.json":
            continue
        try:
            data = json.loads(path.read_text())
        except json.JSONDecodeError as exc:
            print(f"Skipping {path.name}: {exc}", file=sys.stderr)
            continue
        for r in data:
            r["_file"] = path.stem
            records.append(r)
    return records


def norm_url(u):
    u = (u or "").strip().lower()
    u = re.sub(r"^https?://(www\.|m\.)?", "", u)
    u = u.split("?")[0].split("#")[0].rstrip("/")
    u = u.replace("/amp/", "/").removesuffix("/amp").removesuffix(".amp")
    return u


def norm_text(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def dedupe(records):
    """Merge records that share a source address, or that share the same
    month, category and main locality word."""
    kept = []
    by_url = {}
    by_key = {}
    for r in records:
        urls = {norm_url(r.get("source_url"))} | {norm_url(u) for u in r.get("other_urls") or []}
        urls.discard("")
        match = None
        for u in urls:
            if u in by_url:
                match = by_url[u]
                break
        loc_word = norm_text(r.get("locality")).split(" ")[:2]
        key = (str(r.get("date", ""))[:7], r.get("category"), r.get("role"), " ".join(loc_word))
        if match is None and key in by_key and loc_word != [""]:
            match = by_key[key]
        if match is not None:
            extra = [r.get("source_url")] + list(r.get("other_urls") or [])
            known = {norm_url(match.get("source_url"))} | {norm_url(u) for u in match.get("other_urls", [])}
            for u in extra:
                if u and norm_url(u) not in known:
                    match.setdefault("other_urls", []).append(u)
                    known.add(norm_url(u))
            for f in ("amount_inr", "arrests", "victims_count", "lat", "lon"):
                if match.get(f) in (None, "") and r.get(f) not in (None, ""):
                    match[f] = r[f]
            continue
        kept.append(r)
        for u in urls:
            by_url[u] = r
        by_key[key] = r
    return kept


# ---------- Geography helpers ----------

def load_districts():
    gj = json.loads(DISTRICTS_FILE.read_text())
    out = []
    for f in gj["features"]:
        polys = f["geometry"]["coordinates"]
        xs = [p[0] for poly in polys for ring in poly for p in ring]
        ys = [p[1] for poly in polys for ring in poly for p in ring]
        # Centre of the largest outer ring, by the shoelace area formula.
        best, best_area = None, -1
        for poly in polys:
            ring = poly[0]
            a = cx = cy = 0.0
            for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
                c = x1 * y2 - x2 * y1
                a += c
                cx += (x1 + x2) * c
                cy += (y1 + y2) * c
            if abs(a) > best_area and a != 0:
                best_area = abs(a)
                best = (cx / (3 * a), cy / (3 * a))
        out.append({"name": f["properties"]["name"], "delhi": f["properties"]["delhi"],
                    "polys": polys, "centre": best or ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)})
    return gj, out


def point_in_ring(x, y, ring):
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi + 1e-15) + xi:
            inside = not inside
        j = i
    return inside


def district_of(lon, lat, districts):
    for d in districts:
        for poly in d["polys"]:
            if point_in_ring(lon, lat, poly[0]) and not any(point_in_ring(lon, lat, h) for h in poly[1:]):
                return d["name"]
    return None


DISTRICT_ALIASES = {
    "gurgaon": "Gurugram", "gurugram": "Gurugram", "faridabad": "Faridabad", "nuh": "Nuh", "mewat": "Nuh",
    "palwal": "Palwal", "sonipat": "Sonipat", "sonepat": "Sonipat", "jhajjar": "Jhajjar", "rewari": "Rewari",
    "alwar": "Alwar", "bharatpur": "Bharatpur", "deeg": "Bharatpur", "mathura": "Mathura",
    "ghaziabad": "Ghaziabad", "gautam buddh nagar": "Gautam Buddh Nagar", "gautam buddha nagar": "Gautam Buddh Nagar",
    "noida": "Gautam Buddh Nagar", "greater noida": "Gautam Buddh Nagar", "hapur": "Hapur", "meerut": "Meerut",
    "baghpat": "Baghpat", "bulandshahr": "Bulandshahr", "rohtak": "Rohtak",
    "shahdara": "Shahdara", "new delhi": "New Delhi", "central": "Central Delhi", "east": "East Delhi",
    "west": "West Delhi", "north": "North Delhi", "south": "South Delhi", "north east": "North East Delhi",
    "north west": "North West Delhi", "south east": "South East Delhi", "south west": "South West Delhi",
    "outer": "North West Delhi", "outer north": "North West Delhi", "rohini": "North West Delhi",
    "dwarka": "South West Delhi",
}


def guess_district(r, districts_by_name):
    for field in ("district", "city"):
        v = norm_text(r.get(field)).replace(" district", "").replace(" delhi", "").strip()
        v = re.sub(r"^(delhi )", "", v)
        if v in DISTRICT_ALIASES:
            return districts_by_name.get(DISTRICT_ALIASES[v])
    return None


# ---------- Geocoding ----------

def load_cache():
    if CACHE_FILE.exists():
        return json.loads(CACHE_FILE.read_text())
    return {}


_last_call = [0.0]


def nominatim(q, cache):
    if q in cache:
        return cache[q]
    wait = 1.1 - (time.time() - _last_call[0])
    if wait > 0:
        time.sleep(wait)
    params = urllib.parse.urlencode({
        "q": q, "format": "jsonv2", "limit": 1, "countrycodes": "in",
        "viewbox": f"{BOX[0]},{BOX[3]},{BOX[2]},{BOX[1]}", "bounded": 1,
    })
    req = urllib.request.Request(f"https://nominatim.openstreetmap.org/search?{params}",
                                 headers={"User-Agent": "ncr-incident-map-research/1.0"})
    result = None
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            hits = json.loads(resp.read().decode())
        if hits:
            h = hits[0]
            result = {"lat": float(h["lat"]), "lon": float(h["lon"]), "name": h.get("display_name", ""),
                      "type": h.get("addresstype") or h.get("type")}
    except Exception as exc:  # network trouble: leave uncached so a later run retries
        print(f"  geocode error for {q!r}: {exc}", file=sys.stderr)
        _last_call[0] = time.time()
        return None
    _last_call[0] = time.time()
    cache[q] = result
    CACHE_FILE.write_text(json.dumps(cache, indent=1, ensure_ascii=False))
    return result


GOOGLE_KEY = __import__("os").environ.get("GOOGLE_MAPS_API_KEY", "").strip()
GOOGLE_FINE = {"premise", "subpremise", "street_address", "route", "establishment", "point_of_interest",
               "neighborhood", "sublocality", "sublocality_level_1", "sublocality_level_2",
               "sublocality_level_3", "colloquial_area", "postal_code", "intersection", "plus_code"}
_gcache = json.loads(GCACHE_FILE.read_text()) if GCACHE_FILE.exists() else {}


def google(q):
    """One Google Geocoding API lookup, limited to India and biased to the NCR box.
    Returns a result shaped like the Nominatim one, with type "fine" or "coarse"."""
    # A saved answer is used even when no key is set, so a rebuild without
    # the key puts every dot where the last keyed run put it.
    if q in _gcache:
        return _gcache[q]
    if not GOOGLE_KEY:
        return None
    params = urllib.parse.urlencode({
        "address": q, "region": "in", "components": "country:IN",
        "bounds": f"{BOX[1]},{BOX[0]}|{BOX[3]},{BOX[2]}", "key": GOOGLE_KEY,
    })
    try:
        with urllib.request.urlopen(f"https://maps.googleapis.com/maps/api/geocode/json?{params}", timeout=30) as resp:
            body = json.loads(resp.read().decode())
    except Exception as exc:
        print(f"  google geocode error for {q!r}: {type(exc).__name__}", file=sys.stderr)
        return None
    status = body.get("status")
    if status not in ("OK", "ZERO_RESULTS"):
        print(f"  google geocode status {status} for {q!r}: {body.get('error_message', '')[:120]}", file=sys.stderr)
        return None
    result = None
    if body.get("results"):
        h = body["results"][0]
        types = set(h.get("types", []))
        fine = bool(types & GOOGLE_FINE) or h["geometry"].get("location_type") in ("ROOFTOP", "RANGE_INTERPOLATED")
        loc = h["geometry"]["location"]
        result = {"lat": loc["lat"], "lon": loc["lng"], "name": h.get("formatted_address", ""),
                  "type": "fine" if fine and not h.get("partial_match") else
                          ("fine_partial" if fine else "coarse"),
                  "gtypes": sorted(types)}
    _gcache[q] = result
    GCACHE_FILE.write_text(json.dumps(_gcache, indent=1, ensure_ascii=False))
    return result


def in_box(lat, lon):
    return BOX[0] <= lon <= BOX[2] and BOX[1] <= lat <= BOX[3]


COARSE_TYPES = {"city", "town", "municipality", "county", "state_district", "district", "state",
                "region", "administrative", "city_district"}


def candidate_queries(r):
    """Search phrases from most to least specific. Each locality part is tried
    with the city, then on its own inside the NCR box."""
    loc = (r.get("locality") or "").strip()
    city = (r.get("city") or "").strip()
    parts = [p.strip() for p in re.split(r"[,;/()]", loc) if p.strip()]
    parts = [re.sub(r"^(near|opposite|behind|in|at)\s+", "", p, flags=re.I) for p in parts]
    parts = [p for p in parts if norm_text(p) not in ("delhi", "new delhi", "india", "ncr", norm_text(city), "haryana",
                                                       "uttar pradesh", "rajasthan")]
    qs = []
    if parts:
        qs.append(", ".join(parts + ([city] if city else [])))
    for p in parts:
        if city:
            qs.append(f"{p}, {city}")
        qs.append(p)
    if city:
        qs.append(city)
    seen, out = set(), []
    for q in qs:
        if q.lower() not in seen:
            seen.add(q.lower())
            out.append(q)
    return out


def geocode(r, cache, districts_by_name):
    if isinstance(r.get("lat"), (int, float)) and isinstance(r.get("lon"), (int, float)) and in_box(r["lat"], r["lon"]):
        return r["lat"], r["lon"], "reported", None
    target = guess_district(r, districts_by_name)
    coarse_hit = None
    qs = candidate_queries(r)
    # Google answers first (when a key is present), then Nominatim for the same phrases.
    attempts = [(i, q, "g") for i, q in enumerate(qs) if GOOGLE_KEY or q in _gcache] + [(i, q, "n") for i, q in enumerate(qs)]
    for i, q, src in attempts:
        hit = google(q) if src == "g" else nominatim(q, cache)
        if hit and hit.get("type") == "fine_partial":
            # Google matched only part of the phrase; trust it only for single-part phrases.
            hit = dict(hit, type="fine" if "," not in q else "coarse")
        if not hit or not in_box(hit["lat"], hit["lon"]):
            continue
        # A hit far from the district the article names is a wrong match.
        if target is not None:
            dx = (hit["lon"] - target["centre"][0]) * 98
            dy = (hit["lat"] - target["centre"][1]) * 111
            if math.hypot(dx, dy) > 40:
                continue
        if (hit.get("type") or "") in COARSE_TYPES or hit.get("type") == "coarse":
            coarse_hit = coarse_hit or (hit, q)
            continue
        return hit["lat"], hit["lon"], ("locality" if i == 0 else "area"), f"{src}:{q}"
    if coarse_hit:
        return coarse_hit[0]["lat"], coarse_hit[0]["lon"], "town", coarse_hit[1]
    if target is not None:
        return target["centre"][1], target["centre"][0], "district", None
    return None, None, "none", None


# ---------- Clustering ----------

def hav_km(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(h))


def dbscan(points, eps_km, min_pts):
    """Plain DBSCAN: a point with at least min_pts neighbours inside eps_km
    starts a cluster, and the cluster grows through every such point it reaches."""
    n = len(points)
    labels = [None] * n
    neigh = [[j for j in range(n) if hav_km(points[i], points[j]) <= eps_km] for i in range(n)]
    cid = 0
    for i in range(n):
        if labels[i] is not None:
            continue
        if len(neigh[i]) < min_pts:
            labels[i] = -1
            continue
        labels[i] = cid
        queue = [j for j in neigh[i] if j != i]
        while queue:
            j = queue.pop()
            if labels[j] == -1:
                labels[j] = cid
            if labels[j] is not None:
                continue
            labels[j] = cid
            if len(neigh[j]) >= min_pts:
                queue.extend(neigh[j])
        cid += 1
    return labels


def describe_clusters(items, labels, prefix):
    groups = {}
    for it, lab in zip(items, labels):
        if lab is None or lab < 0:
            continue
        groups.setdefault(lab, []).append(it)
    out = []
    for lab, members in groups.items():
        lat = sum(m["lat"] for m in members) / len(members)
        lon = sum(m["lon"] for m in members) / len(members)
        radius = max(hav_km((lat, lon), (m["lat"], m["lon"])) for m in members)
        cats, locs, dists, years = {}, {}, {}, {}
        for m in members:
            cats[m["category"]] = cats.get(m["category"], 0) + 1
            key = (m.get("locality") or "").split(",")[0].strip()
            locs[key] = locs.get(key, 0) + 1
            dists[m["district_map"] or "Unknown"] = dists.get(m["district_map"] or "Unknown", 0) + 1
            y = str(m.get("date", ""))[:4]
            years[y] = years.get(y, 0) + 1
        amounts = [m["amount_inr"] for m in members if isinstance(m.get("amount_inr"), (int, float))]
        arrests = [m["arrests"] for m in members if isinstance(m.get("arrests"), int)]
        out.append({
            "id": f"{prefix}{lab + 1}",
            "lat": round(lat, 5), "lon": round(lon, 5),
            "radius_km": round(max(radius, 0.4), 2),
            "count": len(members),
            "operation": sum(1 for m in members if m["role"] == "operation"),
            "victim": sum(1 for m in members if m["role"] == "victim"),
            "categories": dict(sorted(cats.items(), key=lambda kv: -kv[1])),
            "top_localities": [k for k, _ in sorted(locs.items(), key=lambda kv: -kv[1])[:5] if k],
            "districts": dict(sorted(dists.items(), key=lambda kv: -kv[1])),
            "years": dict(sorted(years.items())),
            "amount_inr_total": sum(amounts) if amounts else None,
            "arrests_total": sum(arrests) if arrests else None,
            "members": [m["id"] for m in members],
        })
    out.sort(key=lambda c: -c["count"])
    for i, c in enumerate(out):
        c["rank"] = i + 1
    return out


AREA_OF = {d: "Delhi" for d in ("Central Delhi", "East Delhi", "New Delhi", "North Delhi", "North East Delhi",
                                 "North West Delhi", "Shahdara", "South Delhi", "South East Delhi",
                                 "South West Delhi", "West Delhi")}
AREA_OF.update({"Gautam Buddh Nagar": "Noida and Greater Noida", "Ghaziabad": "Ghaziabad", "Gurugram": "Gurugram",
                "Faridabad": "Faridabad"})
for _d in ("Nuh", "Palwal", "Mathura", "Alwar", "Bharatpur", "Rewari", "Jhajjar", "Sonipat", "Hapur", "Meerut",
           "Baghpat", "Bulandshahr", "Rohtak"):
    AREA_OF[_d] = "Rural belt"
FOREIGN_CASE = re.compile(r"\b(US|U\.S\.|USA|UK|U\.K\.|NRIs?)\b")
FOREIGN_WORDS = re.compile(r"\b(american|americans|british|britain|canada|canadian|canadians|australia|australian|"
                           r"australians|foreign (?:nationals|citizens|customers|victims)|overseas|europe|european|"
                           r"abroad|united states|united kingdom)\b", re.I)


def aimed_abroad(i):
    # Only the "targets" field is read, since summaries also mention foreign
    # platforms or accused people. A "fake UK" platform or persona is a lure
    # aimed at people in India, so it does not count.
    text = re.sub(r"fake (UK|US|foreign)\b", "", i.get("targets") or "", flags=re.I)
    return bool(FOREIGN_CASE.search(text) or FOREIGN_WORDS.search(text))


def area_tables(incidents):
    """Counts by area and year, the share of operations aimed at people abroad,
    and loss figures for victims, by area."""
    areas = ["Delhi", "Noida and Greater Noida", "Ghaziabad", "Gurugram", "Faridabad", "Rural belt"]
    years = sorted({i["year"] for i in incidents if i["year"]})
    by_area_year = {a: {y: {"operation": 0, "victim": 0} for y in years} for a in areas}
    ops_foreign = {a: {"operations": 0, "foreign_targets": 0} for a in areas}
    losses = {a: [] for a in areas}
    cats = {a: {} for a in areas}
    for i in incidents:
        a = AREA_OF.get(i["district_map"])
        if a is None:
            continue
        i["area"] = a
        if i["year"] in years:
            by_area_year[a][i["year"]][i["role"]] += 1
        if i["role"] == "operation":
            ops_foreign[a]["operations"] += 1
            if aimed_abroad(i):
                ops_foreign[a]["foreign_targets"] += 1
            cats[a][i["category"]] = cats[a].get(i["category"], 0) + 1
        elif i["amount_inr"]:
            losses[a].append(i["amount_inr"])
    loss_tab = {}
    for a, v in losses.items():
        v = sorted(v)
        loss_tab[a] = {"n": len(v), "median_inr": v[len(v) // 2] if v else None, "total_inr": sum(v) if v else 0}
    return {"areas": areas, "years": years, "by_area_year": by_area_year, "ops_foreign": ops_foreign,
            "victim_losses": loss_tab,
            "ops_categories": {a: dict(sorted(c.items(), key=lambda kv: -kv[1])) for a, c in cats.items()}}


def slim_profile():
    """The page needs the comparison tables and the baseline positions, not
    every raw answer, so only those parts of place_profile.json are kept."""
    path = ROOT / "data" / "place_profile.json"
    if not path.exists():
        return None
    pp = json.loads(path.read_text())
    return {"counts": pp["counts"], "features": pp["features"], "summary": pp["summary"],
            "by_category": pp["by_category"], "baseline_draws": pp.get("baseline_draws"),
            "baseline_points": [{"lat": b["lat"], "lon": b["lon"]} for b in pp["points"]["baseline"]]}


def metro_lines():
    """Metro stations by line, from Wikidata, for the map's metro layer."""
    path = ROOT / "data" / "metro_lines.json"
    if not path.exists():
        return None
    m = json.loads(path.read_text())
    return {"source": m.get("source"), "lines": {name: {"colour": ln["colour"], "stations": [
        {"name": n.replace(" metro station", "").replace(" RRTS station", ""), "lat": c[0], "lon": c[1]}
        for n, c in zip(ln["names"], ln["stations"])]} for name, ln in m["lines"].items()}}


def deep_results():
    """Results of deep_analysis.py (the chain, the two equations and the
    link lines), if that script has been run."""
    path = ROOT / "data" / "deep_results.json"
    return json.loads(path.read_text()) if path.exists() else None


def main():
    gj, districts = load_districts()
    by_name = {d["name"]: d for d in districts}
    raw = load_raw()
    print(f"Loaded {len(raw)} raw records")
    # Official "place of origin" designations name a whole district, so they are
    # kept apart from incidents and drawn as shaded districts instead of dots.
    designations = []
    rest = []
    for r in raw:
        loc = (r.get("locality") or "").strip().lower()
        if r.get("category") == "other" and loc.endswith(" district") and "mha" in (r.get("headline") or "").lower():
            designations.append({"district": r.get("locality").replace(" district", "").strip(),
                                 "headline": r.get("headline"), "date": str(r.get("date") or ""),
                                 "summary": r.get("summary"), "source_name": r.get("source_name"),
                                 "source_url": r.get("source_url")})
        else:
            rest.append(r)
    raw = rest
    print(f"{len(designations)} district designations set apart")
    recs = dedupe(raw)
    print(f"{len(recs)} after merging repeats")
    cache = load_cache()

    incidents = []
    seen_pos = {}
    for idx, r in enumerate(recs):
        lat, lon, precision, query = geocode(r, cache, by_name)
        if lat is None:
            print(f"  no position: {r.get('locality')!r} / {r.get('district')!r}", file=sys.stderr)
            continue
        # Incidents placed on the same spot are fanned out on a small circle,
        # about 120 metres across, so each dot stays visible and clickable.
        key = (round(lat, 4), round(lon, 4))
        k = seen_pos.get(key, 0)
        seen_pos[key] = k + 1
        if k:
            ang = k * 2.4
            rad = 0.0009 * math.sqrt(k)
            lat += rad * math.sin(ang)
            lon += rad * math.cos(ang) * 1.14
        cat = r.get("category") if r.get("category") in CATEGORY_LABELS else "other"
        role = r.get("role") if r.get("role") in ("operation", "victim") else "victim"
        inc = {
            "id": f"i{idx + 1}",
            "date": str(r.get("date") or ""),
            "year": str(r.get("date") or "")[:4],
            "headline": r.get("headline") or "",
            "category": cat,
            "category_label": CATEGORY_LABELS[cat],
            "role": role,
            "locality": r.get("locality") or "",
            "district_reported": r.get("district") or "",
            "city": r.get("city") or "",
            "state": r.get("state") or "",
            "lat": round(lat, 5), "lon": round(lon, 5),
            "precision": precision,
            "amount_inr": r.get("amount_inr") if isinstance(r.get("amount_inr"), (int, float)) else None,
            "arrests": r.get("arrests") if isinstance(r.get("arrests"), int) else None,
            "victims_count": r.get("victims_count") if isinstance(r.get("victims_count"), int) else None,
            "targets": r.get("targets") or "",
            "summary": r.get("summary") or "",
            "source_name": r.get("source_name") or "",
            "source_url": r.get("source_url") or "",
            "other_urls": r.get("other_urls") or [],
            "research_slice": r["_file"],
        }
        inc["district_map"] = district_of(inc["lon"], inc["lat"], districts)
        incidents.append(inc)

    print(f"{len(incidents)} incidents placed; precision:",
          {p: sum(1 for i in incidents if i["precision"] == p) for p in ("reported", "locality", "area", "town", "district")})

    # District-level positions say nothing about street-level clustering, so
    # the cluster search uses only incidents placed at locality level or finer.
    fine = [i for i in incidents if i["precision"] in ("reported", "locality", "area")]
    clusters = {}
    for name, subset, eps, mp, prefix in (
        ("all", fine, 2.5, 4, "A"),
        ("operation", [i for i in fine if i["role"] == "operation"], 2.5, 3, "O"),
        ("victim", [i for i in fine if i["role"] == "victim"], 3.0, 3, "V"),
    ):
        pts = [(i["lat"], i["lon"]) for i in subset]
        labels = dbscan(pts, eps, mp) if pts else []
        clusters[name] = describe_clusters(subset, labels, prefix)
        clusters[name + "_params"] = {"eps_km": eps, "min_points": mp, "points_used": len(subset)}
        if name == "all":
            for i, lab in zip(subset, labels):
                i["cluster"] = f"A{lab + 1}" if lab is not None and lab >= 0 else None

    # Outside the cities the dots are villages and towns kilometres apart, so a
    # wider search radius is used to find the rural belts of fraud operations.
    rural_ops = [i for i in incidents if i["role"] == "operation" and i["precision"] != "district"
                 and AREA_OF.get(i["district_map"]) == "Rural belt"]
    pts = [(i["lat"], i["lon"]) for i in rural_ops]
    labels = dbscan(pts, 15.0, 3) if pts else []
    clusters["rural"] = describe_clusters(rural_ops, labels, "R")
    clusters["rural_params"] = {"eps_km": 15.0, "min_points": 3, "points_used": len(rural_ops)}

    by_district = {}
    for i in incidents:
        d = i["district_map"] or "Outside mapped districts"
        e = by_district.setdefault(d, {"district": d, "total": 0, "operation": 0, "victim": 0, "amount_inr": 0})
        e["total"] += 1
        e[i["role"]] += 1
        if i["amount_inr"]:
            e["amount_inr"] += i["amount_inr"]
    stats = {
        "areas": area_tables(incidents),
        "total": len(incidents),
        "operation": sum(1 for i in incidents if i["role"] == "operation"),
        "victim": sum(1 for i in incidents if i["role"] == "victim"),
        "by_category": {},
        "by_year": {},
        "by_district": sorted(by_district.values(), key=lambda e: -e["total"]),
        "amount_inr_total": sum(i["amount_inr"] for i in incidents if i["amount_inr"]),
        # Victim records give the money a named person lost. Operation records
        # give the money police linked to a gang, often across many victims
        # nationwide, so the two totals are kept apart.
        "victim_loss_inr": sum(i["amount_inr"] for i in incidents if i["amount_inr"] and i["role"] == "victim"),
        "victim_loss_n": sum(1 for i in incidents if i["amount_inr"] and i["role"] == "victim"),
        "operation_linked_inr": sum(i["amount_inr"] for i in incidents if i["amount_inr"] and i["role"] == "operation"),
        "operation_linked_n": sum(1 for i in incidents if i["amount_inr"] and i["role"] == "operation"),
        "arrests_total": sum(i["arrests"] for i in incidents if i["arrests"]),
        "date_min": min((i["date"] for i in incidents if i["date"]), default=""),
        "date_max": max((i["date"] for i in incidents if i["date"]), default=""),
    }
    for i in incidents:
        stats["by_category"].setdefault(i["category"], {"label": i["category_label"], "operation": 0, "victim": 0})
        stats["by_category"][i["category"]][i["role"]] += 1
        stats["by_year"][i["year"]] = stats["by_year"].get(i["year"], 0) + 1
    stats["by_year"] = dict(sorted(stats["by_year"].items()))

    official = []
    of = RAW / "official_stats.json"
    if of.exists():
        try:
            official = json.loads(of.read_text())
        except json.JSONDecodeError:
            pass
    findings = json.loads(FINDINGS_FILE.read_text()) if FINDINGS_FILE.exists() else []

    payload = {
        "generated": time.strftime("%Y-%m-%d"),
        "category_labels": CATEGORY_LABELS,
        "incidents": incidents,
        "clusters": clusters,
        "stats": stats,
        "official": official,
        "findings": findings,
        "designations": designations,
        "place_profile": slim_profile(),
        "deep": deep_results(),
        "metro": metro_lines(),
        "districts": gj,
    }
    OUT_JSON.write_text(json.dumps(incidents, indent=1, ensure_ascii=False))
    OUT_JS.write_text("// Generated by build_data.py. Do not edit by hand.\nwindow.FRAUD_DATA = "
                      + json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + ";\n")
    print(f"Wrote {OUT_JS.name}: {OUT_JS.stat().st_size // 1024} KB")
    for name in ("all", "operation", "victim", "rural"):
        print(f"\nClusters ({name}):")
        for c in clusters[name]:
            print(f"  {c['id']}: {c['count']} incidents, r={c['radius_km']} km, {c['top_localities'][:3]}, "
                  f"op={c['operation']} vic={c['victim']}, {list(c['categories'].items())[:3]}")


if __name__ == "__main__":
    main()
