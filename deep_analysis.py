# Author: RawNuke
# Copyright (c) 2026 RawNuke. All rights reserved.
#
# This script runs the second round of analysis on the incident map. It
# treats a cyber fraud as a chain of parts (the caller's site, the SIM cards,
# the bank accounts, the cash withdrawal and the victim) and tests each part
# against the data already gathered:
#
#   1. a comparison of fraud sites, victims' homes and random points that
#      first groups the points by how built-up their street is
#   2. a "site equation": a logistic regression that scores how well the
#      surroundings of a point separate fraud operations from victims' homes
#   3. a colocation test of whether victims and operations are neighbours
#   4. distance from Connaught Place, and whether operations drift outward
#   5. the size of call-centre raids by the country of their targets
#   6. how unevenly losses are spread across victims
#   7. timing, including the share of digital arrest cases before and after
#      the Prime Minister's radio warning of 27 October 2024
#   8. how news coverage and official counts relate, and per-person rates
#      from official figures using Census 2011 populations
#   9. the call-centre camouflage test (from camouflage_places.py)
#  10. a "loss equation" for victims, using the coded report details
#  11. the links between places (where accused people, SIM cards, accounts
#      and money came from or went), geocoded for the map
#
# It needs only the Python standard library. Results go to
# data/deep_results.json, which build_data.py adds to the page data.

import json
import math
import os
import random
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
sys.path.insert(0, str(ROOT))
sys.argv = [sys.argv[0]]  # build_data reads sys.argv when imported
import build_data as bd  # noqa: E402

SEED = 20261214
CP = (28.6315, 77.2167)  # Connaught Place, the conventional centre of Delhi

# Census 2011 populations (Primary Census Abstract). Sources checked
# 2026-12-14: https://www.populationindia.com/districts/ (PCA SD table),
# https://www.census2011.co.in/census/state/districtlist/haryana.html and the
# Census Delhi data sheet https://censusindia.mha.gov.in/nada/index.php/catalog/11309
POP2011 = {
    "Delhi": 16787941, "Gurugram": 1514432, "Faridabad": 1809733, "Nuh": 1089263, "Palwal": 1042708,
    "Alwar": 3674179, "Bharatpur": 2548462, "Mathura": 2547184, "Gautam Buddh Nagar": 1648115,
    "Ghaziabad": 4681645,
}
POP_SOURCE = "https://www.populationindia.com/districts/"


# ---------------------------------------------------------------- helpers

def median(v):
    s = sorted(x for x in v if x is not None)
    if not s:
        return None
    m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2


def mean(v):
    v = [x for x in v if x is not None]
    return sum(v) / len(v) if v else None


def hav_km(a, b):
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(h))


def perm_p(a, b, stat=median, n=5000, rng=None):
    """Two-sided permutation p-value for a difference in a statistic."""
    rng = rng or random.Random(SEED)
    a = [x for x in a if x is not None]
    b = [x for x in b if x is not None]
    if len(a) < 3 or len(b) < 3:
        return None
    obs = abs(stat(a) - stat(b))
    pool = a + b
    hits = 0
    for _ in range(n):
        rng.shuffle(pool)
        if abs(stat(pool[:len(a)]) - stat(pool[len(a):])) >= obs - 1e-12:
            hits += 1
    return round((hits + 1) / (n + 1), 4)


def ranks(v):
    order = sorted(range(len(v)), key=lambda i: v[i])
    r = [0.0] * len(v)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return r


def pearson(x, y):
    n = len(x)
    mx, my = sum(x) / n, sum(y) / n
    sx = math.sqrt(sum((a - mx) ** 2 for a in x))
    sy = math.sqrt(sum((b - my) ** 2 for b in y))
    if sx == 0 or sy == 0:
        return 0.0
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / (sx * sy)


def spearman(x, y, n=5000):
    if len(x) < 5:
        return None, None
    rx, ry = ranks(x), ranks(y)
    rho = pearson(rx, ry)
    rng = random.Random(SEED)
    yy = ry[:]
    hits = 0
    for _ in range(n):
        rng.shuffle(yy)
        if abs(pearson(rx, yy)) >= abs(rho) - 1e-12:
            hits += 1
    return round(rho, 3), round((hits + 1) / (n + 1), 4)


def solve(A, b):
    """Gaussian elimination with partial pivoting."""
    n = len(A)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        M[c], M[p] = M[p], M[c]
        if abs(M[c][c]) < 1e-12:
            M[c][c] = 1e-12
        for r in range(c + 1, n):
            f = M[r][c] / M[c][c]
            if f:
                for k in range(c, n + 1):
                    M[r][k] -= f * M[c][k]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        x[r] = (M[r][n] - sum(M[r][k] * x[k] for k in range(r + 1, n))) / M[r][r]
    return x


def inverse_diag(A):
    n = len(A)
    out = []
    for i in range(n):
        e = [0.0] * n
        e[i] = 1.0
        out.append(solve(A, e)[i])
    return out


def logistic(X, y, lam=1.0, iters=40):
    p = len(X[0])
    beta = [0.0] * (p + 1)
    H = None
    for _ in range(iters):
        g = [0.0] * (p + 1)
        H = [[0.0] * (p + 1) for _ in range(p + 1)]
        for xi, yi in zip(X, y):
            xv = [1.0] + xi
            z = sum(b * x for b, x in zip(beta, xv))
            mu = 1 / (1 + math.exp(-max(min(z, 30), -30)))
            w = mu * (1 - mu)
            for a in range(p + 1):
                g[a] += (yi - mu) * xv[a]
                wa = w * xv[a]
                for b in range(a, p + 1):
                    H[a][b] += wa * xv[b]
        for a in range(p + 1):
            for b in range(a):
                H[a][b] = H[b][a]
        for a in range(1, p + 1):
            g[a] -= lam * beta[a]
            H[a][a] += lam
        step = solve(H, g)
        beta = [b + s for b, s in zip(beta, step)]
        if max(abs(s) for s in step) < 1e-9:
            break
    se = [math.sqrt(max(v, 0)) for v in inverse_diag(H)]
    return beta, se


def predict(beta, X):
    return [1 / (1 + math.exp(-max(min(beta[0] + sum(b * x for b, x in zip(beta[1:], xi)), 30), -30))) for xi in X]


def auc(scores, y):
    pos = [s for s, t in zip(scores, y) if t == 1]
    neg = [s for s, t in zip(scores, y) if t == 0]
    if not pos or not neg:
        return None
    r = ranks(pos + neg)
    rp = sum(r[:len(pos)])
    return (rp - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg))


def ols(X, y, lam=1e-6):
    p = len(X[0])
    A = [[0.0] * (p + 1) for _ in range(p + 1)]
    b = [0.0] * (p + 1)
    for xi, yi in zip(X, y):
        xv = [1.0] + xi
        for i in range(p + 1):
            b[i] += xv[i] * yi
            for j in range(p + 1):
                A[i][j] += xv[i] * xv[j]
    for i in range(1, p + 1):
        A[i][i] += lam
    beta = solve(A, b)
    fit = [beta[0] + sum(bb * x for bb, x in zip(beta[1:], xi)) for xi in X]
    res = [yy - f for yy, f in zip(y, fit)]
    n = len(y)
    sigma2 = sum(r * r for r in res) / max(n - p - 1, 1)
    se = [math.sqrt(max(v * sigma2, 0)) for v in inverse_diag(A)]
    my = sum(y) / n
    r2 = 1 - sum(r * r for r in res) / sum((yy - my) ** 2 for yy in y)
    return beta, se, r2


def p_from_z(z):
    return float(f"{math.erfc(abs(z) / math.sqrt(2)):.2g}")


def standardise(cols):
    out, scale = [], []
    for c in cols:
        m = sum(c) / len(c)
        s = math.sqrt(sum((x - m) ** 2 for x in c) / len(c)) or 1.0
        out.append([(x - m) / s for x in c])
        scale.append((m, s))
    return [list(r) for r in zip(*out)], scale


def log10c(x, cap):
    return math.log10(max(min(x if x is not None else cap, cap), 1) + 10)


# ---------------------------------------------------------------- data

INC = json.loads((DATA / "incidents.json").read_text())
BYID = {i["id"]: i for i in INC}
PP = json.loads((DATA / "place_profile.json").read_text())
OFFICIAL = json.loads((DATA / "raw" / "official_stats.json").read_text())
FEAT = {k: v["radius_m"] for k, v in PP["features"].items()}


def feat(p, name, metric):
    f = p["profile"].get(name) or {}
    v = f.get(metric)
    return FEAT[name] if v is None else v


def price(p):
    pr = p["profile"].get("prices") or {}
    return pr.get("mean_price") if pr.get("priced", 0) >= 3 else None


def official(area, year, metric_part):
    for r in OFFICIAL:
        if r["area"] == area and str(r["year"]) == str(year) and metric_part.lower() in r["metric"].lower():
            return r["value"], r["source_url"]
    return None, None


RESULTS = {}


# ---------------------------------------------------------------- 1. density-matched

def density_matched():
    groups = {g: PP["points"][g] for g in ("operation", "victim", "baseline")}
    pooled = [(g, p) for g, pts in groups.items() for p in pts]
    dens = sorted(log10c(feat(p, "cash", "d10_m"), 1000) for _, p in pooled)
    cuts = [dens[int(len(dens) * q / 5)] for q in range(1, 5)]

    def stratum(p):
        v = log10c(feat(p, "cash", "d10_m"), 1000)
        return sum(1 for c in cuts if v > c)

    metrics = [("offices", "d10_m", "Offices and coworking spaces, tenth-nearest"),
               ("phones", "nearest_m", "Mobile phone shops, nearest"),
               ("hotels", "nearest_m", "Hotels, nearest"),
               ("metro", "nearest_m", "Metro station, nearest"),
               ("police", "nearest_m", "Police station or post, nearest"),
               ("prices", None, "Restaurant price level")]
    out = []
    rng = random.Random(SEED)
    for name, metric, label in metrics:
        def val(p):
            if name == "prices":
                return price(p)
            return log10c(feat(p, name, metric), FEAT[name])
        row = {"feature": name, "label": label, "pairs": {}}
        for a, b in (("operation", "baseline"), ("victim", "baseline"), ("operation", "victim")):
            strata = {}
            for g in (a, b):
                for p in groups[g]:
                    v = val(p)
                    if v is not None:
                        strata.setdefault(stratum(p), []).append((g, v))

            def stat(st):
                num = den = 0.0
                for items in st.values():
                    va = [v for g, v in items if g == a]
                    vb = [v for g, v in items if g == b]
                    if va and vb:
                        w = len(va) * len(vb) / (len(va) + len(vb))
                        num += w * (sum(va) / len(va) - sum(vb) / len(vb))
                        den += w
                return num / den if den else 0.0
            obs = stat(strata)
            hits, n = 0, 3000
            for _ in range(n):
                sh = {}
                for k, items in strata.items():
                    labels = [g for g, _ in items]
                    rng.shuffle(labels)
                    sh[k] = [(g, v) for g, (_, v) in zip(labels, items)]
                if abs(stat(sh)) >= abs(obs) - 1e-12:
                    hits += 1
            entry = {"diff": round(obs, 4), "p": round((hits + 1) / (n + 1), 4)}
            if name != "prices":
                # A difference of d in log10(distance + 10) is close to a ratio of 10^d
                # in distance, so it is reported as "x times as far".
                entry["ratio"] = round(10 ** obs, 3)
            row["pairs"][f"{a}_vs_{b}"] = entry
        out.append(row)
    RESULTS["density_matched"] = {"strata": 5, "density_measure": "distance to the tenth-nearest bank or ATM",
                                  "rows": out}


# ---------------------------------------------------------------- 2. site equation

SITE_FEATURES = [
    ("offices_d10", "Distance to the tenth-nearest office or coworking space", lambda p: log10c(feat(p, "offices", "d10_m"), 1000)),
    ("phones_near", "Distance to the nearest mobile phone shop", lambda p: log10c(feat(p, "phones", "nearest_m"), 1000)),
    ("hotels_near", "Distance to the nearest hotel", lambda p: log10c(feat(p, "hotels", "nearest_m"), 1000)),
    ("cash_d10", "Distance to the tenth-nearest bank or ATM", lambda p: log10c(feat(p, "cash", "d10_m"), 1000)),
    ("metro_near", "Distance to the nearest metro station", lambda p: log10c(feat(p, "metro", "nearest_m"), 3000)),
    ("police_near", "Distance to the nearest police station or post", lambda p: log10c(feat(p, "police", "nearest_m"), 3000)),
    ("price", "Restaurant price level", None),
    ("centre_km", "Distance from Connaught Place", lambda p: math.log10(hav_km((p["lat"], p["lon"]), CP) + 1)),
]


def site_equation():
    pts = [(1, p) for p in PP["points"]["operation"]] + [(0, p) for p in PP["points"]["victim"]]
    allprice = [price(p) for _, p in pts if price(p) is not None]
    pm = sum(allprice) / len(allprice)
    cols = []
    for key, _, fn in SITE_FEATURES:
        if key == "price":
            cols.append([price(p) if price(p) is not None else pm for _, p in pts])
        else:
            cols.append([fn(p) for _, p in pts])
    X, scale = standardise(cols)
    y = [t for t, _ in pts]
    beta, se = logistic(X, y, lam=1.0)
    coefs = []
    for (key, label, _), b, s_, (_, sd) in zip(SITE_FEATURES, beta[1:], se[1:], scale):
        # Distances enter as logarithms, so the effect can be stated per
        # doubling of the distance; the price level is stated per point.
        per_unit = math.exp(b / sd) if key == "price" else math.exp(b * math.log10(2) / sd)
        coefs.append({"feature": key, "label": label, "coef_per_sd": round(b, 3), "odds_ratio_per_sd": round(math.exp(b), 3),
                      "odds_ratio_per_unit": round(per_unit, 3),
                      "unit": "per point of price level" if key == "price" else "per doubling of the distance",
                      "p": p_from_z(b / s_) if s_ else None})
    rng = random.Random(SEED)
    aucs = []
    idx = list(range(len(y)))
    for rep in range(10):
        rng.shuffle(idx)
        folds = [idx[k::10] for k in range(10)]
        scores = [0.0] * len(y)
        for f in folds:
            test = set(f)
            tr = [i for i in idx if i not in test]
            bt, _ = logistic([X[i] for i in tr], [y[i] for i in tr], lam=1.0, iters=25)
            for i, s in zip(f, predict(bt, [X[i] for i in f])):
                scores[i] = s
        aucs.append(auc(scores, y))
    RESULTS["site_equation"] = {
        "n_operation": sum(y), "n_victim": len(y) - sum(y), "coefficients": coefs,
        "intercept": round(beta[0], 3), "cv_auc_mean": round(sum(aucs) / len(aucs), 3),
        "cv_auc_min": round(min(aucs), 3), "cv_auc_max": round(max(aucs), 3),
        "note": "Positive coefficient: a higher value of the feature makes a point more likely to be a fraud "
                "operation than a victim's home. Distances are logged, so a negative coefficient on a distance "
                "means operations sit closer to that kind of place.",
    }


# ---------------------------------------------------------------- 3. colocation

def colocation():
    pts = [("operation", (p["lat"], p["lon"])) for p in PP["points"]["operation"]] + \
          [("victim", (p["lat"], p["lon"])) for p in PP["points"]["victim"]]
    n = len(pts)
    nn = []
    knn = []
    for i, (_, a) in enumerate(pts):
        d = sorted((hav_km(a, b), j) for j, (_, b) in enumerate(pts) if j != i)
        nn.append(d[0][1])
        knn.append([j for _, j in d[:5]])

    def clq(labels):
        out = {}
        cnt = {g: labels.count(g) for g in ("operation", "victim")}
        for A in ("operation", "victim"):
            for B in ("operation", "victim"):
                c = sum(1 for i in range(n) if labels[i] == A and labels[nn[i]] == B)
                expected = (cnt[B] - (1 if A == B else 0)) / (n - 1)
                out[f"{A}->{B}"] = (c / cnt[A]) / expected if expected else None
        same5 = mean([sum(1 for j in knn[i] if labels[j] == labels[i]) / 5 for i in range(n)])
        out["same_role_share_5nn"] = same5
        return out
    labels = [g for g, _ in pts]
    obs = clq(labels)
    rng = random.Random(SEED)
    sims = []
    sh = labels[:]
    for _ in range(2000):
        rng.shuffle(sh)
        sims.append(clq(sh))
    res = {}
    for k, v in obs.items():
        sv = [s[k] for s in sims]
        exp = sum(sv) / len(sv)
        if k.endswith("same_role_share_5nn") or k in ("operation->operation", "victim->victim"):
            p = (sum(1 for s in sv if s >= v - 1e-12) + 1) / (len(sv) + 1)
        else:
            p = (sum(1 for s in sv if s <= v + 1e-12) + 1) / (len(sv) + 1)
        res[k] = {"observed": round(v, 3), "expected_if_random": round(exp, 3), "p_one_sided": round(p, 4)}
    RESULTS["colocation"] = {"n": n, "measures": res,
                             "note": "Colocation quotient: 1 means a group's nearest neighbours are the other group as "
                                     "often as chance predicts; below 1 means less often."}


# ---------------------------------------------------------------- 4. centre and drift

def centre_and_drift():
    dist = {g: [hav_km((p["lat"], p["lon"]), CP) for p in PP["points"][g]] for g in ("operation", "victim", "baseline")}
    out = {g: round(median(v), 2) for g, v in dist.items()}
    out["p_operation_vs_victim"] = perm_p(dist["operation"], dist["victim"])
    out["p_operation_vs_baseline"] = perm_p(dist["operation"], dist["baseline"])
    out["p_victim_vs_baseline"] = perm_p(dist["victim"], dist["baseline"])
    ops = [BYID[p["id"]] for p in PP["points"]["operation"]]
    by_year = {}
    for o in ops:
        by_year.setdefault(o["year"], []).append(hav_km((o["lat"], o["lon"]), CP))
    out["operations_by_year"] = {y: {"n": len(v), "median_km": round(median(v), 2)} for y, v in sorted(by_year.items())}
    yrs = [int(o["year"]) for o in ops if o["year"].isdigit()]
    dd = [hav_km((o["lat"], o["lon"]), CP) for o in ops if o["year"].isdigit()]
    out["operations_year_rho"], out["operations_year_p"] = spearman(yrs, dd)
    # Share of call-centre raids by area and period.
    cc = [i for i in INC if i["category"] == "fake_call_centre" and i["role"] == "operation" and i.get("area")]
    per = {}
    for i in cc:
        period = "2021-2024" if i["year"] <= "2024" else "2025-2026"
        per.setdefault(period, {}).setdefault(i["area"], 0)
        per[period][i["area"]] += 1
    out["call_centre_raids_by_period"] = per
    RESULTS["centre_and_drift"] = out


# ---------------------------------------------------------------- 5. scale of raids

def raid_scale():
    cc = [i for i in INC if i["role"] == "operation" and i["category"] == "fake_call_centre" and i["arrests"]]
    abroad = [i["arrests"] for i in cc if bd.aimed_abroad(i)]
    home = [i["arrests"] for i in cc if not bd.aimed_abroad(i)]
    allops = [i for i in INC if i["role"] == "operation" and i["arrests"]]
    by_area = {}
    for i in allops:
        by_area.setdefault(i.get("area", "Other"), []).append(i["arrests"])
    RESULTS["raid_scale"] = {
        "call_centres_abroad": {"n": len(abroad), "median_arrests": median(abroad), "mean_arrests": round(mean(abroad), 1) if abroad else None},
        "call_centres_india": {"n": len(home), "median_arrests": median(home), "mean_arrests": round(mean(home), 1) if home else None},
        "p": perm_p([math.log(a + 1) for a in abroad], [math.log(a + 1) for a in home]),
        "all_operations_by_area": {a: {"n": len(v), "median_arrests": median(v)} for a, v in by_area.items()},
    }


# ---------------------------------------------------------------- 6. losses

def gini(v):
    v = sorted(v)
    n = len(v)
    cum = sum((i + 1) * x for i, x in enumerate(v))
    return (2 * cum) / (n * sum(v)) - (n + 1) / n


def losses():
    vic = [i for i in INC if i["role"] == "victim" and i["amount_inr"]]
    amt = sorted((i["amount_inr"] for i in vic), reverse=True)
    total = sum(amt)
    k10 = max(1, round(len(amt) * 0.1))
    by_cat = {}
    for i in vic:
        by_cat.setdefault(i["category"], []).append(i["amount_inr"])
    cats = {c: {"label": bd.CATEGORY_LABELS[c], "n": len(v), "median_inr": median(v)}
            for c, v in by_cat.items() if len(v) >= 5}
    da = [math.log10(x) for x in by_cat.get("digital_arrest", [])]
    rest = [math.log10(i["amount_inr"]) for i in vic if i["category"] != "digital_arrest"]
    d_loss, d_url = official("Delhi", "2024", "Amount lost to cyber cheats")
    d_comp, _ = official("Delhi", "2024", "Cyber complaints filed")
    g_loss, g_url = official("Gurugram", "2024", "Amount defrauded from residents")
    g_comp, _ = official("Gurugram", "2024", "Cyber complaints received")
    RESULTS["losses"] = {
        "n": len(amt), "total_inr": total, "median_inr": median(amt),
        "top10pct_cases": k10, "top10pct_share": round(sum(amt[:k10]) / total, 3),
        "top5_share": round(sum(amt[:5]) / total, 3), "gini": round(gini(amt), 3),
        "by_category": dict(sorted(cats.items(), key=lambda kv: -kv[1]["median_inr"])),
        "p_digital_arrest_vs_rest": perm_p(da, rest),
        "official_average_per_complaint": {
            "delhi_2024_inr": round(float(d_loss) * 1e7 / float(d_comp)) if d_loss and d_comp else None,
            "gurugram_2024_inr": round(float(g_loss) * 1e7 / float(g_comp)) if g_loss and g_comp else None,
            "sources": [d_url, g_url]},
    }


# ---------------------------------------------------------------- 7. timing

def timing():
    vic = [i for i in INC if i["role"] == "victim" and len(i["date"]) >= 7]
    before = [i for i in vic if i["date"] < "2024-10-27"]
    after = [i for i in vic if i["date"] >= "2024-10-27"]
    b_da = sum(1 for i in before if i["category"] == "digital_arrest")
    a_da = sum(1 for i in after if i["category"] == "digital_arrest")
    # Permutation test on the share of digital arrest cases.
    flags = [1 if i["category"] == "digital_arrest" else 0 for i in vic]
    per = [1 if i["date"] >= "2024-10-27" else 0 for i in vic]
    obs = (a_da / len(after)) - (b_da / len(before)) if before and after else 0
    rng = random.Random(SEED)
    hits = 0
    for _ in range(5000):
        rng.shuffle(per)
        na = sum(per)
        nb = len(per) - na
        sa = sum(f for f, q in zip(flags, per) if q)
        sb = sum(f for f, q in zip(flags, per) if not q)
        if na and nb and abs(sa / na - sb / nb) >= abs(obs) - 1e-12:
            hits += 1
    months = {}
    for i in INC:
        if i["role"] == "operation" and len(i["date"]) >= 7:
            months.setdefault(i["date"][:7], []).append(i)
    top = sorted(months.items(), key=lambda kv: -len(kv[1]))[:5]
    RESULTS["timing"] = {
        "digital_arrest_share_before": {"n": len(before), "digital_arrest": b_da,
                                        "share": round(b_da / len(before), 3) if before else None},
        "digital_arrest_share_after": {"n": len(after), "digital_arrest": a_da,
                                       "share": round(a_da / len(after), 3) if after else None},
        "p": round((hits + 1) / 5001, 4),
        "busiest_operation_months": [{"month": m, "n": len(v),
                                      "places": sorted({(x["locality"] or "").split(",")[0] for x in v})[:8]}
                                     for m, v in top],
        "cyhawk_mentions": sum(1 for i in INC if "cyhawk" in (i["summary"] + i["headline"]).lower()),
    }


# ---------------------------------------------------------------- 8. news against official counts

POLICE_DISTRICTS = ["Central", "Dwarka", "East", "New Delhi", "North", "North East", "North West", "Outer",
                    "Outer North", "Rohini", "Shahdara", "South", "South East", "South West", "West"]


def police_district(s):
    s = re.sub(r"\s+", " ", (s or "").lower().replace("district", "").replace("delhi", "").replace("-", " ")).strip()
    for d in sorted(POLICE_DISTRICTS, key=len, reverse=True):
        if s == d.lower():
            return d
    return {"new": "New Delhi"}.get(s)


def news_vs_official():
    news = {d: 0 for d in POLICE_DISTRICTS}
    for i in INC:
        if i["state"] == "Delhi":
            d = police_district(i["district_reported"])
            if d:
                news[d] += 1
    fir = {}
    for d in POLICE_DISTRICTS:
        v, _ = official(f"Delhi - {d} district", "2023", "Cyber crime FIRs registered (district)")
        if v is not None:
            fir[d] = float(v)
    ds = [d for d in POLICE_DISTRICTS if d in fir]
    rho, p = spearman([news[d] for d in ds], [fir[d] for d in ds])
    tn, tf = sum(news[d] for d in ds), sum(fir[d] for d in ds)
    table = [{"district": d, "news": news[d], "firs_2023": fir[d],
              "visibility": round((news[d] / tn) / (fir[d] / tf), 2) if fir[d] else None} for d in ds]

    def val(area, year, part):
        v, u = official(area, year, part)
        try:
            return float(str(v).replace(",", "")), u
        except (TypeError, ValueError):
            return None, u
    d_comp, u1 = val("Delhi", "2024", "Cyber complaints filed")
    d_reg, u2 = val("Delhi", "2024", "Registered cases of digital payment fraud")
    d_ncrb, u3 = val("Delhi (UT)", "2024", "NCRB cyber crime cases")
    g_comp, u4 = val("Gurugram", "2024", "Cyber complaints received")
    g_fir, u5 = val("Gurugram", "2024", "Cyber FIRs registered")
    funnel = {
        "delhi_2024": {"complaints": d_comp, "registered_cases": d_reg, "ncrb_cases": d_ncrb,
                       "registered_share": round(d_reg / d_comp, 4) if d_comp and d_reg else None,
                       "ncrb_share": round(d_ncrb / d_comp, 4) if d_comp and d_ncrb else None, "sources": [u1, u2, u3]},
        "gurugram_2024": {"complaints": g_comp, "firs": g_fir,
                          "fir_share": round(g_fir / g_comp, 4) if g_comp and g_fir else None, "sources": [u4, u5]},
    }
    ncrb_rate = {a: official(a, "2023", "rate")[0] for a in ("Delhi City", "Ghaziabad")}

    # Per-person rates from official figures and Census 2011 populations.
    def per_lakh(v, pop):
        return round(float(v) / (pop / 1e5), 1)
    atm = {}
    for area, popkey in (("Delhi", "Delhi"), ("Alwar", "Alwar"), ("Bharatpur", "Bharatpur"), ("Mathura", "Mathura"),
                         ("Gurgaon", "Gurugram"), ("Faridabad", "Faridabad"), ("Punahana", "Nuh")):
        v, u = official(area, "2024 (presentation dated 26 Jul 2024)", "ATM hotspot")
        if v is not None:
            atm[area] = {"withdrawals": float(v), "population_2011": POP2011[popkey], "per_lakh": per_lakh(v, POP2011[popkey]),
                         "population_unit": "Nuh district" if area == "Punahana" else popkey, "source": u}
    kaman, ku = official("Kaman", "2024 (presentation dated 26 Jul 2024)", "ATM hotspot")
    mule = {}
    md, mu = official("Delhi", "2025 (to 30 Jun)", "Mule accounts")
    mnd, _ = official("New Delhi", "2025 (to 30 Jun)", "Mule accounts")
    mg, _ = official("Gurgaon", "2025 (to 30 Jun)", "Mule accounts")
    if md and mg:
        dsum = float(md) + float(mnd or 0)
        mule = {"Delhi": {"accounts": dsum, "per_lakh": per_lakh(dsum, POP2011["Delhi"])},
                "Gurugram": {"accounts": float(mg), "per_lakh": per_lakh(mg, POP2011["Gurugram"])}, "source": mu}
    pc = {}
    if d_comp and g_comp:
        d_loss, _ = val("Delhi", "2024", "Amount lost to cyber cheats")
        g_loss, _ = val("Gurugram", "2024", "Amount defrauded from residents")
        pc = {"complaints_per_lakh": {"Delhi": per_lakh(d_comp, POP2011["Delhi"]), "Gurugram": per_lakh(g_comp, POP2011["Gurugram"])},
              "loss_per_resident_inr": {"Delhi": round(d_loss * 1e7 / POP2011["Delhi"]) if d_loss else None,
                                        "Gurugram": round(g_loss * 1e7 / POP2011["Gurugram"]) if g_loss else None}}
    ops_by = {}
    for i in INC:
        if i["role"] == "operation":
            ops_by[i["district_reported"]] = ops_by.get(i["district_reported"], 0) + 1
    delhi_ops = sum(1 for i in INC if i["role"] == "operation" and i["state"] == "Delhi")
    news_ops = {"Delhi": delhi_ops, "Alwar": ops_by.get("Alwar", 0),
                "Bharatpur": ops_by.get("Bharatpur", 0) + ops_by.get("Deeg", 0),
                "Mathura": ops_by.get("Mathura", 0), "Gurgaon": ops_by.get("Gurugram", 0),
                "Faridabad": ops_by.get("Faridabad", 0), "Punahana": ops_by.get("Nuh", 0)}
    for area, n in news_ops.items():
        if area in atm:
            atm[area]["news_operations"] = n
            atm[area]["withdrawals_per_news_operation"] = round(atm[area]["withdrawals"] / n) if n else None
    if "Bharatpur" in atm:
        atm["Bharatpur"]["news_operations_note"] = "Bharatpur and Deeg together, since Deeg was cut out of Bharatpur in 2023"
    rural_ops = sum(1 for i in INC if i["role"] == "operation" and i.get("area") == "Rural belt")
    total_ops = sum(1 for i in INC if i["role"] == "operation")
    RESULTS["news_vs_official"] = {
        "delhi_districts": table, "spearman_news_vs_firs": rho, "p": p, "funnel": funnel,
        "ncrb_rate_2023_per_lakh": ncrb_rate, "atm_withdrawals": atm,
        "kaman_withdrawals": float(kaman) if kaman else None, "kaman_source": ku,
        "mule_accounts": mule, "per_capita_2024": pc, "population_source": POP_SOURCE,
        "rural_share_of_news_operations": round(rural_ops / total_ops, 3),
        "mha_origin_share_bharatpur_mathura_nuh": 0.42,
    }


# ---------------------------------------------------------------- 9. camouflage

def camouflage():
    path = DATA / "camouflage.json"
    if not path.exists():
        return
    cam = json.loads(path.read_text())
    groups = {
        "fake_call_centres": [c for c in cam["operation"] if c.get("category") == "fake_call_centre"],
        "other_operations": [c for c in cam["operation"] if c.get("category") != "fake_call_centre"],
        "victims": cam["victim"], "baseline": cam["baseline"],
    }
    out = {}
    for g, v in groups.items():
        out[g] = {"n": len(v), "mean_named_call_centres": round(mean([c["call_centres"] for c in v]), 2),
                  "share_with_one_or_more": round(sum(1 for c in v if c["call_centres"] > 0) / len(v), 3),
                  "mean_results": round(mean([c["returned"] for c in v]), 2)}
    fc = [c["call_centres"] for c in groups["fake_call_centres"]]
    for other in ("other_operations", "victims", "baseline"):
        out[f"p_fake_vs_{other}"] = perm_p(fc, [c["call_centres"] for c in groups[other]], stat=mean)
    # Density-stratified version: compare fake call centres with victims and
    # random points that have a similar density of banks and ATMs.
    prof = {p["id"]: p for g in ("operation", "victim", "baseline") for p in PP["points"][g]}
    dens = {k: log10c(feat(p, "cash", "d10_m"), 1000) for k, p in prof.items()}
    vals = sorted(dens.values())
    cuts = [vals[int(len(vals) * q / 5)] for q in range(1, 5)]
    rng = random.Random(SEED)
    for other in ("victims", "baseline"):
        strata = {}
        for g in ("fake_call_centres", other):
            for c in groups[g]:
                s = sum(1 for ct in cuts if dens[c["id"]] > ct)
                strata.setdefault(s, []).append((g, c["call_centres"]))

        def stat(st):
            num = den = 0.0
            for items in st.values():
                va = [v for g, v in items if g == "fake_call_centres"]
                vb = [v for g, v in items if g != "fake_call_centres"]
                if va and vb:
                    w = len(va) * len(vb) / (len(va) + len(vb))
                    num += w * (sum(va) / len(va) - sum(vb) / len(vb))
                    den += w
            return num / den if den else 0.0
        obs = stat(strata)
        hits = 0
        for _ in range(3000):
            sh = {}
            for k, items in strata.items():
                labels = [g for g, _ in items]
                rng.shuffle(labels)
                sh[k] = [(g, v) for g, (_, v) in zip(labels, items)]
            if abs(stat(sh)) >= abs(obs) - 1e-12:
                hits += 1
        out[f"matched_fake_vs_{other}"] = {"extra_call_centres": round(obs, 2), "p": round((hits + 1) / 3001, 4)}
    names = {}
    for c in groups["fake_call_centres"]:
        for nme in c.get("names", []):
            names[nme] = names.get(nme, 0) + 1
    out["example_names"] = sorted(names, key=lambda k: -names[k])[:6]
    RESULTS["camouflage"] = out


# ---------------------------------------------------------------- 10 and 11. coded details

def load_coded():
    rows = {}
    for f in sorted((DATA / "coding").glob("coded_*.json")):
        try:
            for r in json.loads(f.read_text()):
                rows[r["id"]] = r
        except (json.JSONDecodeError, KeyError):
            print(f"Could not read {f.name}", file=sys.stderr)
    return rows


def norm_list(v):
    if not v:
        return []
    if isinstance(v, str):
        return [v]
    return [x for x in v if isinstance(x, str) and x.strip()]


def loss_equation(coded):
    prof = {p["id"]: p for p in PP["points"]["victim"]}
    rows = []
    for i in INC:
        if i["role"] != "victim" or not i["amount_inr"]:
            continue
        c = coded.get(i["id"], {})
        rows.append({"id": i["id"], "y": math.log10(i["amount_inr"]),
                     "price": price(prof[i["id"]]) if i["id"] in prof else None,
                     "digital_arrest": 1 if i["category"] == "digital_arrest" else 0,
                     "investment": 1 if i["category"] == "investment_trading" else 0,
                     "elderly": c.get("elderly"), "age": c.get("age"),
                     "duration": c.get("duration_days") if isinstance(c.get("duration_days"), (int, float)) else None,
                     "transactions": c.get("transactions") if isinstance(c.get("transactions"), (int, float)) else None})
    use = [r for r in rows if r["price"] is not None]
    pm = None
    X, y, names = [], [], ["Each point of restaurant price level", "Digital arrest case, against other types",
                           "Investment or trading scam, against other types",
                           "Victim aged 60 or over, or retired", "Age not reported",
                           "Each doubling of the days the fraud lasted", "Duration not reported"]
    for r in use:
        el = r["elderly"]
        du = r["duration"]
        X.append([r["price"], r["digital_arrest"], r["investment"], 1 if el is True else 0, 1 if el is None else 0,
                  math.log2(du + 1) if du is not None else 0.0, 1 if du is None else 0])
        y.append(r["y"])
    out = {"n_with_amount": len(rows), "n_model": len(use)}
    if len(use) >= 30:
        beta, se, r2 = ols(X, y)
        out["coefficients"] = [{"label": n, "coef_log10": round(b, 3), "multiplier": round(10 ** b, 2),
                                "p": p_from_z(b / s) if s else None} for n, b, s in zip(names, beta[1:], se[1:])]
        out["r2"] = round(r2, 3)
        out["intercept_log10"] = round(beta[0], 3)
    el = [r for r in rows if r["elderly"] is True]
    ne = [r for r in rows if r["elderly"] is False]
    out["elderly"] = {"n": len(el), "median_inr": median([10 ** r["y"] for r in el]),
                      "share_digital_arrest": round(sum(r["digital_arrest"] for r in el) / len(el), 3) if el else None}
    out["not_elderly"] = {"n": len(ne), "median_inr": median([10 ** r["y"] for r in ne]),
                          "share_digital_arrest": round(sum(r["digital_arrest"] for r in ne) / len(ne), 3) if ne else None}
    out["p_elderly_vs_not"] = perm_p([r["y"] for r in el], [r["y"] for r in ne])
    dur = [(r["duration"], r["y"]) for r in rows if r["duration"] is not None]
    if len(dur) >= 8:
        out["duration_vs_loss_rho"], out["duration_vs_loss_p"] = spearman([d for d, _ in dur], [v for _, v in dur])
        out["duration_n"] = len(dur)
        out["median_duration_days"] = median([d for d, _ in dur])
    tx = [(r["transactions"], r["y"]) for r in rows if r["transactions"] is not None]
    if len(tx) >= 8:
        out["transactions_vs_loss_rho"], out["transactions_vs_loss_p"] = spearman([t for t, _ in tx], [v for _, v in tx])
        out["transactions_n"] = len(tx)
    ages = [c.get("age") for k, c in coded.items() if BYID.get(k, {}).get("role") == "victim" and isinstance(c.get("age"), (int, float))]
    out["ages"] = {"n": len(ages), "median": median(ages),
                   "share_60_plus": round(sum(1 for a in ages if a >= 60) / len(ages), 3) if ages else None}
    da_ages = [c.get("age") for k, c in coded.items() if BYID.get(k, {}).get("category") == "digital_arrest"
               and isinstance(c.get("age"), (int, float))]
    out["digital_arrest_ages"] = {"n": len(da_ages), "median": median(da_ages)}
    RESULTS["loss_equation"] = out


def tally(values):
    t = {}
    for v in values:
        k = v.strip()
        t[k] = t.get(k, 0) + 1
    return dict(sorted(t.items(), key=lambda kv: -kv[1]))


FOREIGN_PLACES = ("cambodia", "myanmar", "laos", "thailand", "vietnam", "dubai", "uae", "united arab emirates", "china",
                  "hong kong", "singapore", "malaysia", "philippines", "nepal", "nigeria", "pakistan", "bangladesh",
                  "usa", "united states", "canada", "uk", "united kingdom", "russia", "taiwan", "indonesia", "sri lanka")


LINK_CACHE = DATA / "geocode_cache_links.json"
_DISTRICTS = []


def map_district(lat, lon):
    """Name of the map district a point falls in, or None outside the 28 districts drawn on the map."""
    if not _DISTRICTS:
        _DISTRICTS.extend(bd.load_districts()[1])
    return bd.district_of(lon, lat, _DISTRICTS)


_last_osm = [0.0]


PLACE_TYPES = {"city", "town", "village", "hamlet", "suburb", "neighbourhood", "quarter", "city_district",
               "borough", "residential", "locality", "isolated_dwelling", "county", "state_district", "district",
               "municipality", "allotments"}


def osm_lookup(q, india_only=False, local=False, many=False):
    """OpenStreetMap's Nominatim search, worldwide, at most one request a
    second as its usage policy asks. It costs nothing against the Google limit."""
    import time
    import urllib.parse
    import urllib.request
    wait = 1.1 - (time.time() - _last_osm[0])
    if wait > 0:
        time.sleep(wait)
    _last_osm[0] = time.time()
    args = {"q": q, "format": "jsonv2", "limit": 10 if many else 1, "addressdetails": 1, "accept-language": "en"}
    if india_only:
        args["countrycodes"] = "in"
    if local:
        # The box drawn on the map: west, north, east, south.
        args["viewbox"] = "76.0,29.4,78.3,26.8"
        args["bounded"] = 1
    params = urllib.parse.urlencode(args)
    req = urllib.request.Request(f"https://nominatim.openstreetmap.org/search?{params}",
                                 headers={"User-Agent": "ncr-incident-map-research/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = json.loads(r.read().decode())
    except Exception as exc:
        print(f"  osm error for {q!r}: {type(exc).__name__}", file=sys.stderr)
        return None
    if not body:
        return [] if many else None
    out = []
    for h in body:
        addr = h.get("address", {})
        kind = h.get("addresstype") or h.get("type") or ""
        level = ("country" if kind == "country" else "state" if kind == "state"
                 else "district" if kind in ("state_district", "county", "district") else "place")
        out.append({"lat": float(h["lat"]), "lon": float(h["lon"]), "name": h.get("display_name", ""),
                    "own": h.get("name") or "",
                    "country": addr.get("country", ""), "state": addr.get("state", ""), "types": [kind],
                    "level": level, "source": "openstreetmap"})
    return out if many else out[0]


FOREIGN_TERMS = re.compile(
    r"\b(cambodia|myanmar|burma|laos|thailand|vietnam|dubai|uae|united arab emirates|abu dhabi|sharjah|china|"
    r"hong kong|singapore|malaysia|kuala lumpur|philippines|manila|nepal|kathmandu|nigeria|lagos|pakistan|karachi|"
    r"bangladesh|dhaka|usa|u\.s\.a?|united states|america|new york|canada|british columbia|toronto|uk|u\.k\.|"
    r"united kingdom|england|london|russia|moscow|taiwan|indonesia|jakarta|sri lanka|colombo|saudi|oman|qatar|"
    r"kuwait|bahrain|australia|germany|france|japan|korea|south africa|kenya|ghana|bangkok|phnom penh|yangon|"
    r"beijing|shenzhen|guangzhou)\b", re.I)


STATE_NAMES = re.compile(
    r"^(andhra pradesh|arunachal pradesh|assam|bihar|chhattisgarh|goa|gujarat|haryana|himachal pradesh|jharkhand|"
    r"karnataka|kerala|madhya pradesh|maharashtra|manipur|meghalaya|mizoram|nagaland|odisha|orissa|punjab|rajasthan|"
    r"sikkim|tamil nadu|telangana|tripura|uttar pradesh|uttarakhand|west bengal|jammu and kashmir|ladakh|delhi|"
    r"new delhi|chandigarh|puducherry|mumbai|kolkata|chennai|bengaluru|bangalore|hyderabad|ahmedabad|pune|jaipur|"
    r"lucknow)$", re.I)


# OpenStreetMap still files some places under their older names.
OLD_NAMES = {"gurugram": "Gurgaon", "nuh": "Mewat", "prayagraj": "Allahabad", "bengaluru": "Bangalore"}


def squash(t):
    return re.sub(r"[^a-z0-9]", "", (t or "").lower())


# Names that a village near the case shares with a better-known town. Each
# reading below was checked against the source report. The Kaushambi call
# centre report names "Aurangabad" alone, which fits several towns, and the
# link is left out.
PLACE_FIXES = {
    ("i131", "Shimla"): "Shimla, Himachal Pradesh",
    ("i13", "Sirsa"): "Sirsa, Haryana",
    ("i40", "Moradabad"): "Moradabad, Uttar Pradesh",
    ("i125", "Fatehabad"): "Fatehabad, Haryana",
    ("i169", "Udaipur"): "Udaipur, Rajasthan",
    ("i30", "Gopalpur"): "Gopalpur, Delhi",
    ("i266", "Shahdara"): "Shahdara, Delhi",
    ("i259", "Aurangabad"): None,
    # "Bijnaur" is the Hindi spelling of Bijnor. OpenStreetMap lacks Ferozepur
    # Dhahar, a village in Nuh. Its link sits at the district centre.
    ("i124", "Bijnaur, Uttar Pradesh"): "Bijnor, Uttar Pradesh",
    ("i143", "Ferozepur Dhahar, Nuh"): "Nuh, Haryana",
    ("i119", "Patti Mohalla, Sahaswan, Badaun district, Uttar Pradesh"): "Sahaswan, Budaun, Uttar Pradesh",
}


def place_lookup(q, near=None, state=None):
    """Google Geocoding without the India-only filter, since a linked place can
    be abroad (Cambodia, Dubai). India stays the default reading of a name."""
    import urllib.parse
    import urllib.request
    cache = json.loads(LINK_CACHE.read_text()) if LINK_CACHE.exists() else {}
    foreign = bool(FOREIGN_TERMS.search(q))
    # Police reports name nearby places without a district or state ("Rohini",
    # "Sagarpur", "Gurugram"). A bare name is looked for inside the map box
    # first and accepted there only if it is a settlement or locality.
    if not foreign and "," not in q and not STATE_NAMES.match(q.strip()):
        # Only places whose own name is the name in the report count, so a
        # housing estate with "Gurugram" in its address is passed over. The
        # search is tried first with the case's own state ("Sagarpur, Delhi").
        base = re.sub(r"\b(village|town|city|area|colony)\b", "", q, flags=re.I).strip()
        names = [base] + ([OLD_NAMES[base.lower()]] if base.lower() in OLD_NAMES else [])
        cands = []
        for name in names:
            # "East Sagarpur" and "West Sagarpur" count as Sagarpur.
            want = {squash(pre + name) for pre in ("", "east ", "west ", "north ", "south ", "new ", "old ")}
            for query in ([f"{name}, {state}"] if state else []) + [name]:
                key = "localn::" + query
                if key not in cache:
                    hits = osm_lookup(query, india_only=True, local=True, many=True) or []
                    cache[key] = [h for h in hits if (h.get("types") or [""])[0] in PLACE_TYPES]
                    LINK_CACHE.write_text(json.dumps(cache, indent=1, ensure_ascii=False))
                cands = [h for h in cache[key] if squash(h.get("own", "")) in want]
                if cands:
                    break
            if cands:
                break
        if cands:
            if near:
                return min(cands, key=lambda h: hav_km((h["lat"], h["lon"]), near))
            return cands[0]
    if q in cache:
        c = cache[q]
        # An earlier worldwide search may have put an Indian name abroad.
        if not (c and not foreign and c.get("country") not in ("India", "")):
            return c
    hit = osm_lookup(q, india_only=not foreign)
    if hit:
        cache[q] = hit
        LINK_CACHE.write_text(json.dumps(cache, indent=1, ensure_ascii=False))
        return hit
    key = os.environ.get("GOOGLE_MAPS_API_KEY", "").strip()
    if not key:
        return None
    # Each Google lookup is counted against the project's Google call limit.
    sys.path.insert(0, str(ROOT.parent / "server"))
    from budget import Budget
    Budget(ROOT.parent / "data" / "live" / "budget.json", cap=4500).charge("geocoding")
    gargs = {"address": q, "region": "in", "key": key}
    if not foreign:
        gargs["components"] = "country:IN"
    params = urllib.parse.urlencode(gargs)
    try:
        with urllib.request.urlopen(f"https://maps.googleapis.com/maps/api/geocode/json?{params}", timeout=30) as r:
            body = json.loads(r.read().decode())
    except Exception as exc:
        print(f"  lookup error for {q!r}: {type(exc).__name__}", file=sys.stderr)
        return None
    hit = None
    if body.get("status") == "OK" and body.get("results"):
        h = body["results"][0]
        comps = h.get("address_components", [])
        country = next((c["long_name"] for c in comps if "country" in c["types"]), "")
        state = next((c["long_name"] for c in comps if "administrative_area_level_1" in c["types"]), "")
        loc = h["geometry"]["location"]
        types = h.get("types", [])
        level = ("country" if "country" in types else "state" if "administrative_area_level_1" in types
                 else "district" if "administrative_area_level_2" in types or "administrative_area_level_3" in types
                 else "place")
        hit = {"lat": loc["lat"], "lon": loc["lng"], "name": h.get("formatted_address", ""),
               "country": country, "state": state, "types": types, "level": level}
    if body.get("status") in ("OK", "ZERO_RESULTS"):
        cache[q] = hit
        LINK_CACHE.write_text(json.dumps(cache, indent=1, ensure_ascii=False))
    return hit


AGENCY_GROUPS = [
    ("CBI", r"\bcbi\b|central bureau"),
    ("Police or another law enforcement agency", r"police|crime branch|\bacp\b|\bdcp\b|\bips\b|commissioner|\bats\b|anti.terror|cyber cell|\bncb\b|narcotic|\bnia\b|national investigation|law enforcement|cyber crime|challan"),
    ("TRAI or telecom department", r"trai|telecom|\bdot\b|department of telecommunications|mobile operator|airtel|jio|vodafone|\bvi\b"),
    ("Enforcement Directorate", r"enforcement directorate|\bed\b"),
    ("Customs", r"customs"),
    ("Courier company", r"courier|fedex|dhl|blue ?dart|parcel"),
    ("Judge or court", r"judge|court|chief justice"),
    ("RBI, SEBI, a bank or a finance company", r"\brbi\b|reserve bank|\bsebi\b|bank|\bsbi\b|hdfc|icici|axis|finance|securities"),
    ("Customer care", r"customer care|customer support|helpline"),
    ("Investment adviser or platform", r"invest|stock|trading|adviser|advisor|broker|\bipo\b|wealth"),
    ("Microsoft, Amazon, YouTube or another tech company", r"microsoft|amazon|apple|google|youtube|tech support|paypal|norton|mcafee"),
    ("US government agency", r"\birs\b|\bssa\b|social security|\bdea\b|\bfbi\b|homeland|u\.?s\.? government"),
    ("Electricity or utility company", r"electric|power|utility|bses|tata power|gas"),
]


MONEY_GROUPS = [
    ("Gift cards", r"gift ?card|voucher|google play|itunes|steam"),
    ("Cryptocurrency", r"crypto|bitcoin|usdt|tether|binance|wallet address"),
    ("Cash taken out at ATMs or by hand", r"cash|atm"),
    ("Other bank accounts (mule or shell company)", r"account|shell|mule|bank|company|firm"),
    ("Payment gateways, UPI or e-wallets", r"gateway|upi|wallet|paytm|phonepe|western union|moneygram|hawala|transfer"),
    ("Sent abroad", r"dubai|china|cambodia|abroad|overseas|foreign|uae|hong kong|singapore|nepal"),
    ("Spent on cars, property or goods", r"car|vehicle|property|house|flat|land|jewel|gold|purchase|bought|luxury|motorcycle|bike"),
]


def money_group(name):
    low = name.lower()
    for label, pat in MONEY_GROUPS:
        if re.search(pat, low):
            return label
    return "Other"


def agency_group(name):
    low = name.lower()
    for label, pat in AGENCY_GROUPS:
        if re.search(pat, low):
            return label
    return "Other"


def chain(coded):
    ops = [(i, coded.get(i["id"], {})) for i in INC if i["role"] == "operation"]
    vic = [(i, coded.get(i["id"], {})) for i in INC if i["role"] == "victim"]
    reach = {}
    for i, c in ops:
        reach.setdefault(i.get("area", "Other"), {}).setdefault(c.get("victim_reach") or "unknown", 0)
        reach[i.get("area", "Other")][c.get("victim_reach") or "unknown"] += 1
    complaints = [c.get("complaints_linked") for _, c in ops if isinstance(c.get("complaints_linked"), (int, float))]
    states = [c.get("states_reached") for _, c in ops if isinstance(c.get("states_reached"), (int, float))]
    traced = [p for _, c in vic for p in norm_list(c.get("traced_to"))]
    abroad_traced = [p for p in traced if any(f in p.lower() for f in FOREIGN_PLACES)]
    vic_with_trace = sum(1 for _, c in vic if norm_list(c.get("traced_to")))
    vic_abroad = sum(1 for _, c in vic if any(any(f in p.lower() for f in FOREIGN_PLACES) for p in norm_list(c.get("traced_to"))))
    RESULTS["chain"] = {
        "operations_coded": sum(1 for _, c in ops if c), "victims_coded": sum(1 for _, c in vic if c),
        "victim_reach_by_area": reach,
        "complaints_linked": {"n": len(complaints), "median": median(complaints), "total": sum(complaints) if complaints else 0},
        "states_reached": {"n": len(states), "median": median(states), "max": max(states) if states else None},
        "settings": tally([c.get("setting") or "unknown" for _, c in ops]),
        "accused_origins": tally([p for _, c in ops for p in norm_list(c.get("accused_origins"))]),
        "sim_sources": tally([p for _, c in ops for p in norm_list(c.get("sim_source"))]),
        "account_sources": tally([p for _, c in ops for p in norm_list(c.get("accounts_source"))]),
        "money_destinations": tally([p for _, c in ops for p in norm_list(c.get("money_destination"))]),
        "operation_foreign_links": tally([p for _, c in ops for p in norm_list(c.get("foreign_links"))]),
        "operation_impersonated": tally([p for _, c in ops for p in norm_list(c.get("impersonated"))]),
        "pay_to_staff": [c.get("pay_to_staff") for _, c in ops if c.get("pay_to_staff")],
        "victim_impersonated": tally([p for _, c in vic for p in norm_list(c.get("impersonated"))]),
        "victim_channels": tally([p for _, c in vic for p in norm_list(c.get("contact_channel"))]),
        "victim_traced_to": tally(traced),
        "victims_with_trace": vic_with_trace, "victims_traced_abroad": vic_abroad,
        "abroad_trace_places": tally(abroad_traced),
    }
    links = []
    for i, c in ops:
        for kind, field in (("accused from", "accused_origins"), ("SIM cards from", "sim_source"),
                            ("bank accounts from", "accounts_source")):
            for place in norm_list(c.get(field)):
                links.append({"incident": i["id"], "kind": kind, "place": place, "to": [i["lat"], i["lon"]]})
    for i, c in vic:
        for place in norm_list(c.get("traced_to")):
            links.append({"incident": i["id"], "kind": "traced to", "place": place, "to": [i["lat"], i["lon"]]})
    # Place each linked place. Vague answers ("abroad", "other states") are skipped.
    vague = re.compile(r"^(abroad|foreign|overseas|other states?|various|multiple|unknown|not stated|india|"
                       r"different states|several states|elsewhere|villages?|rural areas?|local|nearby|"
                       r"delhi[- ]?ncr|ncr|national capital region)\b", re.I)
    placed = []
    calls = 0
    for ln in links:
        q = re.sub(r"\s*\(.*?\)", "", ln["place"]).strip()
        if not q or vague.match(q):
            continue
        if (ln["incident"], q) in PLACE_FIXES:
            q = PLACE_FIXES[(ln["incident"], q)]
            if q is None:
                continue
        hit = place_lookup(q, near=tuple(ln["to"]), state=BYID[ln["incident"]]["state"])
        calls += 1
        if not hit:
            continue
        country = hit.get("country") or ""
        region = hit.get("state") if country == "India" else country
        d = hav_km((hit["lat"], hit["lon"]), tuple(ln["to"]))
        if d < 2:
            continue  # the linked place is the incident's own neighbourhood
        placed.append({**ln, "from": [round(hit["lat"], 4), round(hit["lon"], 4)],
                       "inside_map": bool(map_district(hit["lat"], hit["lon"])),
                       "map_district": map_district(hit["lat"], hit["lon"]),
                       "region": region or country or "Unknown", "abroad": bool(country) and country != "India",
                       "level": hit.get("level", "place"), "found": hit.get("name", ""),
                       "km": round(d, 1)})
    RESULTS["links"] = placed
    # Where each victim's case was traced: inside the NCR map, elsewhere in
    # India or abroad. A case traced to several places can count in more than one.
    trace_by_victim = {}
    for ln in placed:
        if ln["kind"] == "traced to":
            where = "abroad" if ln["abroad"] else ("map" if ln["inside_map"] else "india")
            trace_by_victim.setdefault(ln["incident"], set()).add(where)
    vic_ids = [i["id"] for i, c in vic if c]
    RESULTS["chain"]["victim_trace_split"] = {
        "victims_coded": len(vic_ids), "victims_traced": len(trace_by_victim),
        "map_districts": sum(1 for v in trace_by_victim.values() if "map" in v),
        "india_outside_ncr": sum(1 for v in trace_by_victim.values() if "india" in v),
        "abroad": sum(1 for v in trace_by_victim.values() if "abroad" in v),
        "median_km": median([ln["km"] for ln in placed if ln["kind"] == "traced to"]),
    }
    reach_total = {}
    for _, c in ops:
        if c:
            k = c.get("victim_reach") or "unknown"
            reach_total[k] = reach_total.get(k, 0) + 1
    RESULTS["chain"]["victim_reach_total"] = reach_total
    RESULTS["chain"]["victim_impersonated_groups"] = tally([agency_group(p) for _, c in vic for p in norm_list(c.get("impersonated"))])
    RESULTS["chain"]["operation_impersonated_groups"] = tally([agency_group(p) for _, c in ops for p in norm_list(c.get("impersonated"))])
    RESULTS["chain"]["money_destination_groups"] = tally([money_group(p) for _, c in ops for p in norm_list(c.get("money_destination"))])
    RESULTS["chain"]["operations_with_money_destination"] = sum(1 for _, c in ops if norm_list(c.get("money_destination")))
    regions = {}
    for ln in placed:
        regions.setdefault(ln["kind"], {}).setdefault(ln["region"], 0)
        regions[ln["kind"]][ln["region"]] += 1
    RESULTS["link_regions"] = {k: dict(sorted(v.items(), key=lambda kv: -kv[1])) for k, v in regions.items()}


# ---------------------------------------------------------------- 12. raids that come in bursts (Knox test)

def day_number(d):
    import datetime
    parts = (d or "").split("-")
    if len(parts) < 2 or not parts[0].isdigit():
        return None
    y, m = int(parts[0]), int(parts[1])
    day = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 15
    return datetime.date(y, m, day).toordinal()


def knox():
    """Counts pairs of incidents that are close in place and close in time, and
    compares the count with what shuffled dates give. Many more close pairs
    than chance means incidents come in local bursts, such as a police drive
    that raids several sites in one area within weeks."""
    out = {}
    for role in ("operation", "victim"):
        ev = [(i["lat"], i["lon"], day_number(i["date"])) for i in INC
              if i["role"] == role and i["precision"] in ("reported", "locality", "area") and day_number(i["date"])]
        n = len(ev)
        dist = [[hav_km(ev[a][:2], ev[b][:2]) for b in range(n)] for a in range(n)]
        days = [e[2] for e in ev]
        rows = []
        for s_km, t_days in ((1.0, 30), (2.0, 60), (5.0, 90)):
            close = [(a, b) for a in range(n) for b in range(a + 1, n) if dist[a][b] <= s_km]

            def count(dd):
                return sum(1 for a, b in close if abs(dd[a] - dd[b]) <= t_days)
            obs = count(days)
            rng = random.Random(SEED)
            sims = []
            dd = days[:]
            for _ in range(2000):
                rng.shuffle(dd)
                sims.append(count(dd))
            exp = sum(sims) / len(sims)
            p = (sum(1 for x in sims if x >= obs) + 1) / (len(sims) + 1)
            rows.append({"within_km": s_km, "within_days": t_days, "close_pairs": len(close), "observed": obs,
                         "expected": round(exp, 1), "ratio": round(obs / exp, 2) if exp else None, "p": round(p, 4)})
        out[role] = {"n": n, "rows": rows}
    RESULTS["knox"] = out


# ---------------------------------------------------------------- 13. metro lines

def holm(ps):
    """Holm's adjustment, which raises each p-value to allow for the number of
    lines tested at once."""
    order = sorted(range(len(ps)), key=lambda i: ps[i])
    adj = [None] * len(ps)
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (len(ps) - rank) * ps[i]))
        adj[i] = round(running, 4)
    return adj


def metro_lines(radius_km=1.0):
    """Share of operation sites, victims' homes and random built-up points
    within one kilometre of a station on each metro line. Every line gets the
    same test. Station positions come from OpenStreetMap (data/metro_lines.json)."""
    path = DATA / "metro_lines.json"
    if not path.exists():
        return
    lines = json.loads(path.read_text())["lines"]
    groups = {g: [(p["lat"], p["lon"]) for p in PP["points"][g]] for g in ("operation", "victim", "baseline")}
    rng = random.Random(SEED)
    rows = []
    for name, ln in lines.items():
        st = ln["stations"]
        near = {g: [1 if min(hav_km(pt, s_) for s_ in st) <= radius_km else 0 for pt in pts] for g, pts in groups.items()}
        row = {"line": name, "colour": ln.get("colour"), "stations": len(st)}
        for g, v in near.items():
            row[g] = {"near": sum(v), "n": len(v), "share": round(sum(v) / len(v), 3)}
        for a, b in (("operation", "baseline"), ("operation", "victim"), ("victim", "baseline")):
            va, vb = near[a], near[b]
            obs = sum(va) / len(va) - sum(vb) / len(vb)
            pool = va + vb
            hits = 0
            for _ in range(4000):
                rng.shuffle(pool)
                d = sum(pool[:len(va)]) / len(va) - sum(pool[len(va):]) / len(vb)
                if abs(d) >= abs(obs) - 1e-12:
                    hits += 1
            row[f"p_{a}_vs_{b}"] = round((hits + 1) / 4001, 4)
        rows.append(row)
    for key in ("p_operation_vs_baseline", "p_operation_vs_victim", "p_victim_vs_baseline"):
        for row, adj in zip(rows, holm([r[key] for r in rows])):
            row[key + "_holm"] = adj
    rows.sort(key=lambda r: -r["operation"]["share"])
    # For any line that passes the adjusted test, three further checks: the
    # same comparison within groups of similar bank density, the result with
    # the clusters along the line left out, and the split by period.
    prof = {p["id"]: p for g in ("operation", "victim", "baseline") for p in PP["points"][g]}
    dens = {k: log10c(feat(p, "cash", "d10_m"), 1000) for k, p in prof.items()}
    vals = sorted(dens.values())
    cuts = [vals[int(len(vals) * q / 5)] for q in range(1, 5)]
    clusters = json.loads((DATA / "map-data.js").read_text().split("=", 1)[1].rstrip().rstrip(";"))["clusters"]["operation"]
    member = {i: c["id"] for c in clusters for i in c["members"]}
    for row in rows:
        if row["p_operation_vs_baseline_holm"] >= 0.05:
            continue
        st = lines[row["line"]]["stations"]
        is_near = {k: 1 if min(hav_km((p["lat"], p["lon"]), s_) for s_ in st) <= radius_km else 0 for k, p in prof.items()}
        strata = {}
        for g in ("operation", "baseline"):
            for p in PP["points"][g]:
                strata.setdefault(sum(1 for ct in cuts if dens[p["id"]] > ct), []).append((g, is_near[p["id"]]))

        def stat(stt):
            num = den = 0.0
            for items in stt.values():
                va = [v for g, v in items if g == "operation"]
                vb = [v for g, v in items if g == "baseline"]
                if va and vb:
                    w = len(va) * len(vb) / (len(va) + len(vb))
                    num += w * (sum(va) / len(va) - sum(vb) / len(vb))
                    den += w
            return num / den if den else 0.0
        obs = stat(strata)
        hits = 0
        for _ in range(3000):
            sh = {}
            for k, items in strata.items():
                labels = [g for g, _ in items]
                rng.shuffle(labels)
                sh[k] = [(g, v) for g, (_, v) in zip(labels, items)]
            if abs(stat(sh)) >= abs(obs) - 1e-12:
                hits += 1
        row["matched_operation_minus_baseline"] = round(obs, 3)
        row["matched_p"] = round((hits + 1) / 3001, 4)
        ops = PP["points"]["operation"]
        by_cluster = {}
        for p in ops:
            if is_near[p["id"]]:
                by_cluster[member.get(p["id"], "none")] = by_cluster.get(member.get(p["id"], "none"), 0) + 1
        row["operations_near_by_cluster"] = by_cluster
        along = {c for c, n in by_cluster.items() if c != "none" and n >= 2}
        rest = [p for p in ops if member.get(p["id"]) not in along]
        row["without_clusters_along_line"] = {"clusters_left_out": sorted(along), "near": sum(is_near[p["id"]] for p in rest),
                                              "n": len(rest), "share": round(sum(is_near[p["id"]] for p in rest) / len(rest), 3)}
        early = [p for p in ops if BYID[p["id"]]["year"] <= "2024"]
        late = [p for p in ops if BYID[p["id"]]["year"] >= "2025"]
        row["by_period"] = {"2021-2024": {"near": sum(is_near[p["id"]] for p in early), "n": len(early)},
                            "2025-2026": {"near": sum(is_near[p["id"]] for p in late), "n": len(late)}}
        cats = {}
        for p in ops:
            c = BYID[p["id"]]["category"]
            cats.setdefault(c, [0, 0])
            cats[c][0] += is_near[p["id"]]
            cats[c][1] += 1
        row["by_category"] = {c: {"near": v[0], "n": v[1]} for c, v in sorted(cats.items(), key=lambda kv: -kv[1][1]) if v[1] >= 5}
    # The same test for the operation clusters: which line, if any, passes
    # within a kilometre of each cluster's centre.
    cl = []
    for c in json.loads((DATA / "map-data.js").read_text().split("=", 1)[1].rstrip().rstrip(";"))["clusters"]["operation"]:
        best = min(((min(hav_km((c["lat"], c["lon"]), s_) for s_ in ln["stations"]), name) for name, ln in lines.items()))
        cl.append({"cluster": c["id"], "places": c["top_localities"][:3], "count": c["count"],
                   "nearest_line": best[1], "km": round(best[0], 2)})
    RESULTS["metro_lines"] = {"radius_km": radius_km, "rows": rows, "operation_clusters": cl,
                              "source": json.loads(path.read_text()).get("source")}


def main():
    density_matched()
    site_equation()
    colocation()
    centre_and_drift()
    raid_scale()
    losses()
    timing()
    news_vs_official()
    camouflage()
    knox()
    metro_lines()
    coded = load_coded()
    if coded:
        loss_equation(coded)
        chain(coded)
    (DATA / "deep_results.json").write_text(json.dumps(RESULTS, indent=1, ensure_ascii=False))
    for k, v in RESULTS.items():
        if k == "links":
            print(f"\n== links: {len(v)} placed")
            continue
        print(f"\n== {k}\n" + json.dumps(v, ensure_ascii=False)[:2500])


if __name__ == "__main__":
    main()
