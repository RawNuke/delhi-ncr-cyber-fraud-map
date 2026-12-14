# Author: RawNuke
# Copyright (c) 2026 RawNuke. All rights reserved.
#
# This script asks what kind of street surrounds each placed incident, using
# the Google Places API (New) through the project's own Google client, which
# counts every call against the project's call limit and keeps every answer
# in the shared cache.
#
# Three groups of places are compared:
#   operation  places where fraud operations were raided or based
#   victim     places where victims lived
#   baseline   random built-up points in the same urban districts, drawn in
#              the same proportions as the incidents, so the comparison shows
#              what an ordinary street in those districts looks like
#
# For every point the script records, for each kind of place (metro station,
# bank or ATM, office or coworking space, mobile phone shop, police station,
# hotel), how far away the nearest one is and how far away the tenth-nearest
# one is. The second distance measures how dense that kind of place is around
# the point. It also records the price level of the nearest restaurants as a
# measure of how well-off the neighbourhood is. It then compares the groups with medians and a
# permutation test, which shuffles the group labels many times to see how often
# a gap as large as the real one appears by chance.
#
# Only incidents placed at locality level or finer, inside the five urban
# areas (Delhi, Gautam Buddh Nagar, Ghaziabad, Gurugram, Faridabad), are used,
# because a district centre or a village says nothing about its street.

import json
import math
import os
import random
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent
sys.path.insert(0, str(PROJECT / "server"))

from budget import Budget  # noqa: E402
from google_api import GoogleClient, GoogleApiError, PLACES_URL  # noqa: E402

DATA = ROOT / "data"
OUT = DATA / "place_profile.json"

URBAN = {"Central Delhi", "East Delhi", "New Delhi", "North Delhi", "North East Delhi", "North West Delhi",
         "Shahdara", "South Delhi", "South East Delhi", "South West Delhi", "West Delhi",
         "Gautam Buddh Nagar", "Ghaziabad", "Gurugram", "Faridabad"}

# name: (place types, search radius in metres, plain label)
FEATURES = {
    "cash": (["atm", "bank"], 1000, "Banks and ATMs"),
    "metro": (["subway_station"], 3000, "Metro stations"),
    "offices": (["corporate_office", "coworking_space"], 1000, "Offices and coworking spaces"),
    "phones": (["cell_phone_store"], 1000, "Mobile phone shops"),
    "police": (["police"], 3000, "Police stations"),
    "hotels": (["hotel"], 1000, "Hotels"),
}

# Restaurant price level is the affluence measure: the median Google price
# level (1 = inexpensive to 4 = very expensive) of the 20 restaurants nearest
# to the point. Asking for priceLevel moves the call to the Nearby Search
# Enterprise price line, which has 1,000 free calls a month.
PRICE_RADIUS = 1500
PRICE_FIELDS = "places.id,places.location,places.priceLevel"
PRICE_LEVELS = {"PRICE_LEVEL_FREE": 0, "PRICE_LEVEL_INEXPENSIVE": 1, "PRICE_LEVEL_MODERATE": 2,
                "PRICE_LEVEL_EXPENSIVE": 3, "PRICE_LEVEL_VERY_EXPENSIVE": 4}
K = 10  # the density measure is the distance to the tenth-nearest place

SEED = 20261214
N_BASELINE = 140


def hav_m(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(h))


def point_in_poly(x, y, poly):
    def inside(ring):
        res, j = False, len(ring) - 1
        for i in range(len(ring)):
            xi, yi = ring[i]
            xj, yj = ring[j]
            if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi + 1e-15) + xi:
                res = not res
            j = i
        return res
    return inside(poly[0]) and not any(inside(h) for h in poly[1:])


def random_point_in(feature, rng):
    polys = feature["geometry"]["coordinates"]
    xs = [p[0] for poly in polys for p in poly[0]]
    ys = [p[1] for poly in polys for p in poly[0]]
    for _ in range(5000):
        x, y = rng.uniform(min(xs), max(xs)), rng.uniform(min(ys), max(ys))
        if any(point_in_poly(x, y, poly) for poly in polys):
            return y, x
    return None


def restaurant_prices(client, lat, lon):
    body = {"includedTypes": ["restaurant"], "maxResultCount": 20, "rankPreference": "DISTANCE",
            "locationRestriction": {"circle": {"center": {"latitude": lat, "longitude": lon}, "radius": PRICE_RADIUS}}}
    res = client._call("places", "POST", PLACES_URL, body, PRICE_FIELDS, True)
    levels = sorted(PRICE_LEVELS[p["priceLevel"]] for p in res.get("places", []) or [] if p.get("priceLevel") in PRICE_LEVELS)
    if not levels:
        return {"median_price": None, "priced": 0, "share_expensive": None}
    m = len(levels) // 2
    med = levels[m] if len(levels) % 2 else (levels[m - 1] + levels[m]) / 2
    return {"median_price": med, "priced": len(levels),
            "share_expensive": round(sum(1 for v in levels if v >= 3) / len(levels), 3),
            "mean_price": round(sum(levels) / len(levels), 3)}


def profile(client, lat, lon):
    out = {}
    for name, (types, radius, _) in FEATURES.items():
        places = client.nearby(lon, lat, radius, types, max_results=20)
        dists = sorted(hav_m(lat, lon, p["lat"], p["lng"]) for p in places)
        out[name] = {
            "nearest_m": round(dists[0]) if dists else None,
            "d10_m": round(dists[K - 1]) if len(dists) >= K else None,
            "count": len(dists),
        }
        if name == "cash" and not dists:
            # No bank or ATM within a kilometre: not a built-up street.
            out["_empty"] = True
            return out
    out["prices"] = restaurant_prices(client, lat, lon)
    return out


def perm_test(a, b, n=5000, rng=None):
    """Two-sided permutation test on the difference of medians."""
    rng = rng or random.Random(SEED)
    a = [x for x in a if x is not None]
    b = [x for x in b if x is not None]
    if len(a) < 5 or len(b) < 5:
        return None
    def med(v):
        s = sorted(v)
        m = len(s) // 2
        return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2
    obs = abs(med(a) - med(b))
    pool = a + b
    hits = 0
    for _ in range(n):
        rng.shuffle(pool)
        if abs(med(pool[:len(a)]) - med(pool[len(a):])) >= obs:
            hits += 1
    return round((hits + 1) / (n + 1), 4)


def _vals(pts, name, metric, cap):
    v = []
    for p in pts:
        f = p["profile"].get(name)
        if f is None:
            continue
        x = f.get(metric)
        v.append(cap if x is None else x)
    return v


def _median(v):
    s = sorted(x for x in v if x is not None)
    if not s:
        return None
    m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2


def summarise(groups):
    """For each kind of place: the median distance to the nearest one and to the
    tenth-nearest one (missing values count as the search radius), per group,
    with permutation-test p-values for each pair of groups."""
    rng = random.Random(SEED)
    table = []
    pairs = (("operation", "baseline"), ("victim", "baseline"), ("operation", "victim"))
    for name, (_, radius, label) in FEATURES.items():
        row = {"feature": name, "label": label, "radius_m": radius}
        for g, pts in groups.items():
            row[g] = {"n": len(_vals(pts, name, "nearest_m", radius)),
                      "median_nearest_m": _median(_vals(pts, name, "nearest_m", radius)),
                      "median_d10_m": _median(_vals(pts, name, "d10_m", radius))}
        for a, b in pairs:
            for metric in ("nearest_m", "d10_m"):
                row[f"p_{metric}_{a}_vs_{b}"] = perm_test(_vals(groups[a], name, metric, radius),
                                                         _vals(groups[b], name, metric, radius), rng=rng)
        table.append(row)
    # Affluence row from restaurant prices.
    row = {"feature": "prices", "label": "Restaurant price level nearby (1 to 4)", "radius_m": PRICE_RADIUS}
    for g, pts in groups.items():
        mp = [p["profile"]["prices"]["mean_price"] for p in pts if p["profile"].get("prices", {}).get("priced", 0) >= 3]
        se = [p["profile"]["prices"]["share_expensive"] for p in pts if p["profile"].get("prices", {}).get("priced", 0) >= 3]
        row[g] = {"n": len(mp), "median_mean_price": _median(mp),
                  "mean_mean_price": round(sum(mp) / len(mp), 3) if mp else None,
                  "mean_share_expensive": round(sum(se) / len(se), 3) if se else None}
    for a, b in pairs:
        va = [p["profile"]["prices"]["mean_price"] for p in groups[a] if p["profile"].get("prices", {}).get("priced", 0) >= 3]
        vb = [p["profile"]["prices"]["mean_price"] for p in groups[b] if p["profile"].get("prices", {}).get("priced", 0) >= 3]
        row[f"p_price_{a}_vs_{b}"] = perm_test(va, vb, rng=rng)
    table.append(row)
    return table


def main():
    key = os.environ.get("GOOGLE_MAPS_API_KEY", "").strip()
    if not key:
        sys.exit("GOOGLE_MAPS_API_KEY is not set.")
    budget = Budget(PROJECT / "data" / "live" / "budget.json", cap=int(os.environ.get("CALL_CAP", "4500")))
    client = GoogleClient(key, PROJECT / "data" / "live" / "cache", budget)

    incidents = json.loads((DATA / "incidents.json").read_text())
    pts = [i for i in incidents if i["precision"] in ("reported", "locality", "area") and i.get("district_map") in URBAN]
    print(f"{len(pts)} incidents qualify; calls used before: {budget.snapshot().get('used')}")

    districts = json.loads((DATA / "districts.geojson").read_text())
    by_name = {f["properties"]["name"]: f for f in districts["features"]}
    rng = random.Random(SEED)
    weights = {}
    for p in pts:
        weights[p["district_map"]] = weights.get(p["district_map"], 0) + 1
    names = list(weights)
    wts = [weights[n] for n in names]

    groups = {"operation": [], "victim": [], "baseline": []}
    # Several requests run at once; the shared client still keeps to at most
    # five calls a second and counts each one against the call limit.
    pool = ThreadPoolExecutor(max_workers=8)
    try:
        profs = list(pool.map(lambda p: profile(client, p["lat"], p["lon"]), pts))
    except GoogleApiError as exc:
        sys.exit(f"Stopped: {exc.message}")
    for p, prof in zip(pts, profs):
        prof.pop("_empty", None)
        groups[p["role"]].append({"id": p["id"], "lat": p["lat"], "lon": p["lon"], "district": p["district_map"],
                                  "category": p["category"], "profile": prof})
    print(f"Incidents done; calls used {budget.snapshot().get('used')}", flush=True)

    # Random draws are made up front in a fixed order, so the baseline is the
    # same on every run, and the first N built-up points in that order are kept.
    draws = []
    while len(draws) < N_BASELINE * 2:
        d = rng.choices(names, weights=wts)[0]
        rp = random_point_in(by_name[d], rng)
        if rp:
            draws.append((d, rp))
    tries = 0
    for start in range(0, len(draws), 40):
        if len(groups["baseline"]) >= N_BASELINE:
            break
        chunk = draws[start:start + 40]
        try:
            res = list(pool.map(lambda dr: profile(client, dr[1][0], dr[1][1]), chunk))
        except GoogleApiError as exc:
            print(f"Stopped baseline early: {exc.message}")
            break
        for (d, rp), prof in zip(chunk, res):
            tries += 1
            if prof.get("_empty") or len(groups["baseline"]) >= N_BASELINE:
                continue
            groups["baseline"].append({"id": f"b{len(groups['baseline']) + 1}", "lat": round(rp[0], 5),
                                       "lon": round(rp[1], 5), "district": d, "profile": prof})
    pool.shutdown()
    print(f"Baseline: {len(groups['baseline'])} built-up points from {tries} random draws", flush=True)

    # Profile by category, for the operation types that have enough cases.
    by_cat = {}
    for g in ("operation", "victim"):
        for p in groups[g]:
            by_cat.setdefault(f"{g}:{p['category']}", []).append(p)
    cat_table = []
    for key_, members in by_cat.items():
        if len(members) < 6:
            continue
        row = {"group": key_, "n": len(members)}
        for name, (_, radius, _) in FEATURES.items():
            row[name + "_median_nearest_m"] = _median(_vals(members, name, "nearest_m", radius))
            row[name + "_median_d10_m"] = _median(_vals(members, name, "d10_m", radius))
        mp = [m["profile"]["prices"]["mean_price"] for m in members if m["profile"].get("prices", {}).get("priced", 0) >= 3]
        row["mean_price"] = round(sum(mp) / len(mp), 3) if mp else None
        cat_table.append(row)

    out = {
        "features": {k: {"types": v[0], "radius_m": v[1], "label": v[2]} for k, v in FEATURES.items()},
        "counts": {g: len(v) for g, v in groups.items()},
        "baseline_draws": tries,
        "summary": summarise(groups),
        "by_category": sorted(cat_table, key=lambda r: -r["n"]),
        "points": groups,
        "calls_used_total": budget.snapshot().get("used"),
    }
    OUT.write_text(json.dumps(out, indent=1))
    print(f"Wrote {OUT.name}; calls used after: {budget.snapshot().get('used')}")
    for row in out["summary"]:
        print(json.dumps(row))


if __name__ == "__main__":
    main()
