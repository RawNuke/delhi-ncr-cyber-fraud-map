# Author: RawNuke
# Copyright (c) 2026 RawNuke. All rights reserved.
#
# This script tests whether fake call centres sit among real ones. For every
# point already profiled by analyse_places.py (incident sites and the random
# built-up baseline), it asks the Google Places Text Search for "call center"
# inside a square about one kilometre across, centred on the point. It keeps
# the listings whose name or type marks them as a call centre, BPO or customer
# support business, and counts them.
#
# Calls go through the project's Google client, so each one is counted
# against the project's call limit and every answer is cached.

import json
import math
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent
sys.path.insert(0, str(PROJECT / "server"))

from budget import Budget  # noqa: E402
from google_api import GoogleClient, GoogleApiError  # noqa: E402

TEXT_URL = "https://places.googleapis.com/v1/places:searchText"
FIELDS = "places.id,places.displayName,places.primaryType,places.types,places.location"
HALF_M = 500  # the square reaches 500 metres from the point in each direction
WORDS = ("call cent", "call center", "callcent", "bpo", "contact cent", "customer support", "customer care",
         "customer service", "outsourc", "telecall", "back office", "kpo", "voice process", "tech support",
         "telemarket", "inbound", "outbound")


def hav_m(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(h))


def box(lat, lon):
    dlat = HALF_M / 111320
    dlon = HALF_M / (111320 * math.cos(math.radians(lat)))
    return {"low": {"latitude": lat - dlat, "longitude": lon - dlon},
            "high": {"latitude": lat + dlat, "longitude": lon + dlon}}


def search(client, lat, lon):
    body = {"textQuery": "call center", "pageSize": 20, "locationRestriction": {"rectangle": box(lat, lon)}}
    res = client._call("places", "POST", TEXT_URL, body, FIELDS, True, bill="textSearchPro")
    found = []
    for p in res.get("places", []) or []:
        name = ((p.get("displayName") or {}).get("text") or "").lower()
        types = " ".join(p.get("types") or []).lower()
        loc = p.get("location") or {}
        match = any(w in name for w in WORDS) or "call_center" in types
        d = hav_m(lat, lon, loc["latitude"], loc["longitude"]) if "latitude" in loc else None
        found.append({"name": (p.get("displayName") or {}).get("text") or "", "match": match,
                      "dist_m": round(d) if d is not None else None})
    matches = [f for f in found if f["match"]]
    near = sorted(f["dist_m"] for f in matches if f["dist_m"] is not None)
    return {"returned": len(found), "call_centres": len(matches),
            "nearest_m": near[0] if near else None,
            "names": [f["name"] for f in matches][:8]}


def main():
    key = os.environ.get("GOOGLE_MAPS_API_KEY", "").strip()
    if not key:
        sys.exit("GOOGLE_MAPS_API_KEY is not set.")
    budget = Budget(PROJECT / "data" / "live" / "budget.json", cap=4500)
    client = GoogleClient(key, PROJECT / "data" / "live" / "cache", budget)
    pp = json.loads((ROOT / "data" / "place_profile.json").read_text())
    pts = [(g, p) for g in ("operation", "victim", "baseline") for p in pp["points"][g]]
    print(f"{len(pts)} points; calls used before: {budget.snapshot()['used']}", flush=True)
    with ThreadPoolExecutor(max_workers=8) as pool:
        try:
            res = list(pool.map(lambda gp: search(client, gp[1]["lat"], gp[1]["lon"]), pts))
        except GoogleApiError as exc:
            sys.exit(f"Stopped: {exc.message}")
    out = {g: [] for g in ("operation", "victim", "baseline")}
    for (g, p), r in zip(pts, res):
        out[g].append({"id": p["id"], "category": p.get("category"), **r})
    (ROOT / "data" / "camouflage.json").write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print(f"Wrote camouflage.json; calls used after: {budget.snapshot()['used']}", flush=True)


if __name__ == "__main__":
    main()
