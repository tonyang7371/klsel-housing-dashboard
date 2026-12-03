#!/usr/bin/env python3
"""KL, Selangor & Penang housing prices: public data -> SQLite -> self-contained dashboard.html

Standard library only. Sources (all public, fetched live unless --offline):
  1. NAPIC / JPPH Malaysian House Price Index (MHPI) quarterly tables (.xlsx): state, type and
     district averages and indices.  https://napic.jpph.gov.my/en/archives/indeks-harga-rumah-malaysia
  2. NAPIC Open Sales Data (Tableau Public export): individual residential transfers for
     WP Kuala Lumpur, Selangor and Pulau Pinang -> area medians, psf, counts.  https://napic.jpph.gov.my/en/open-sales-data
  3. Bank Negara Malaysia NSDP FSI07: national MHPI and annual change (cross-check).
  4. DOSM household income by state (data.gov.my, CC BY 4.0): price-to-income ratios.
  5. BNM Open API: SGD/MYR exchange rate and the Overnight Policy Rate.
Manually curated inputs (clearly labelled, with sources): data/curated_areas.json, data/curated_foreign_buyer_rules.json

Usage:  python housing_pipeline.py [--offline] [--db data/housing.sqlite] [--dashboard dashboard.html]
"""
import argparse, csv, datetime as dt, io, json, os, re, sqlite3, statistics, sys, time
import urllib.parse, urllib.request, zipfile
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
RAW = os.path.join(DATA, "raw")
UA = "Mozilla/5.0 (klsel-housing-dashboard; personal research)"

NAPIC_LIST = "https://napic.jpph.gov.my/en/archives/indeks-harga-rumah-malaysia"
NAPIC_BASE = "https://napic.jpph.gov.my/"
TABLEAU_CSV = "https://public.tableau.com/views/NewPublishOpenDataMei2024/OpenTransactionData.csv?:showVizHome=no&Sector=Residential&State="
TABLEAU_META = "https://public.tableau.com/profile/api/single_workbook/NewPublishOpenDataMei2024"
OPEN_SALES_PAGE = "https://napic.jpph.gov.my/en/open-sales-data"
BNM_FSI07 = "https://data.bnm.gov.my/file/nsdp/FSI07.csv"
BNM_FSI07_PAGE = "https://data.bnm.gov.my/nsdp/residential-real-estate-prices.html"
DOSM_INCOME = "https://api.data.gov.my/data-catalogue/?id=hh_income_state&limit=1000"
DOSM_INCOME_PAGE = "https://data.gov.my/data-catalogue/hh_income_state"
BNM_FX = "https://api.bnm.gov.my/public/exchange-rate/SGD?session=1130&quote=rm"
BNM_OPR = "https://api.bnm.gov.my/public/opr"
BNM_API_PAGE = "https://apikijangportal.bnm.gov.my/"

LEAFLET_CSS = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"
LEAFLET_JS = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"
LEAFLET_CSS_SRI = "sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY="
LEAFLET_JS_SRI = "sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo="
CHART_JS = "https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"
CHART_JS_SRI = "sha256-0q+JdOlScWOHcunpUk21uab1jW7C1deBQARHtKMcaB4="

SQM_TO_SQFT = 10.7639
STATES = ("Kuala Lumpur", "Selangor", "Penang")          # dashboard state labels
NAPIC_STATE = {"Kuala Lumpur": "Kuala Lumpur", "Selangor": "Selangor", "Penang": "Pulau Pinang", "Malaysia": "Malaysia"}
TYPE_GROUPS = {  # NAPIC open-data property type -> dashboard group
    "Condominium/Apartment": "highrise", "Flat": "highrise",
    "Low-Cost Flat": "lowcost", "Low-Cost House": "lowcost",
    "1 - 1 1/2 Storey Terraced": "terraced", "2 - 2 1/2 Storey Terraced": "terraced",
    "1 - 1 1/2 Storey Semi-Detached": "semid", "2 - 2 1/2 Storey Semi-Detached": "semid",
    "Detached": "detached", "Town House": "townhouse", "Cluster House": "townhouse",
}
GROUP_LABEL = {"all": "All residential", "highrise": "Condo / apartment / flat", "terraced": "Terraced",
               "semid": "Semi-detached", "detached": "Detached", "townhouse": "Town & cluster house",
               "lowcost": "Low-cost flat / house"}
STRATA_GROUPS = {"highrise", "lowcost"}  # area column = strata parcel (unit) area
MONTHS = {m: i for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July",
                                      "August", "September", "October", "November", "December"], 1)}

def log(*a):
    print(*a, flush=True)

META_FILE = os.path.join(RAW, "fetch_meta.json")

def meta_get(key, default=None):
    try:
        return json.load(open(META_FILE)).get(key, default)
    except (OSError, ValueError):
        return default

def meta_put(key, value):
    os.makedirs(RAW, exist_ok=True)
    try:
        m = json.load(open(META_FILE))
    except (OSError, ValueError):
        m = {}
    m[key] = value
    json.dump(m, open(META_FILE, "w"), indent=1)

def http_get(url, headers=None, timeout=120, tries=3):
    h = {"User-Agent": UA}
    h.update(headers or {})
    last = None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout) as r:
                return r.read()
        except Exception as e:  # network hiccups: retry with backoff
            last = e
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"GET failed {url}: {last}")

def cached(name, url, offline, headers=None, timeout=120):
    """Download url to data/raw/name (or reuse the cached copy when offline / on failure)."""
    os.makedirs(RAW, exist_ok=True)
    path = os.path.join(RAW, name)
    if not offline:
        try:
            body = http_get(url, headers, timeout)
            with open(path, "wb") as f:
                f.write(body)
            return path, "fetched"
        except Exception as e:
            log("  ! fetch failed, using cache:", e)
    if not os.path.exists(path):
        raise SystemExit(f"No cached copy of {name}; run once online.")
    return path, "cached"

# ---------------------------------------------------------------- xlsx (stdlib) reader
NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}

def col_index(letters):
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n

def read_xlsx(path):
    """Return {sheet_name: {(row, col): value}} using cached cell values."""
    z = zipfile.ZipFile(path)
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", NS):
            shared.append("".join(t.text or "" for t in si.iter("{%s}t" % NS["m"])))
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    target = {r.get("Id"): r.get("Target") for r in rels}
    out = {}
    for s in wb.find("m:sheets", NS):
        rid = s.get("{%s}id" % NS["r"])
        t = target[rid].lstrip("/")
        t = t if t.startswith("xl/") else "xl/" + t
        cells = {}
        for c in ET.fromstring(z.read(t)).iter("{%s}c" % NS["m"]):
            m = re.match(r"([A-Z]+)(\d+)", c.get("r"))
            typ, v = c.get("t"), c.find("m:v", NS)
            if typ == "inlineStr":
                val = "".join(x.text or "" for x in c.iter("{%s}t" % NS["m"]))
            elif v is None or v.text is None:
                continue
            elif typ == "s":
                val = shared[int(v.text)]
            elif typ in ("str", "e"):
                val = v.text
            elif typ == "b":
                val = v.text == "1"
            else:
                f = float(v.text)
                val = int(f) if f.is_integer() and "." not in v.text and "E" not in v.text.upper() else f
            cells[(int(m.group(2)), col_index(m.group(1)))] = val
        out[s.get("name").strip()] = cells
    return out

def norm_q(v):
    m = re.match(r"\s*Q([1-4])\s*(P)?\s*$", str(v or ""), re.I)
    return (int(m.group(1)), bool(m.group(2))) if m else None

def tonum(v):
    """Cell value as a number (some NAPIC cells store numbers as text), else None."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None

def wide_table(cells, label_cols=(1,)):
    """NAPIC 'TABLE I..XIV' layout: years in a header row (merged), quarters in the next row; first data block only.
    Returns ({label_tuple: {period: value}}, preliminary_periods)."""
    yr_row = min(r for (r, c), v in cells.items() if c >= 2 and isinstance(v, int) and 2000 <= v <= 2100)
    q_row = yr_row + 1
    maxc = max(c for _, c in cells)
    colper, year, prelim = {}, None, set()
    for c in range(1, maxc + 1):
        if isinstance(cells.get((yr_row, c)), int):
            year = cells[(yr_row, c)]
        q = norm_q(cells.get((q_row, c)))
        if q and year:
            colper[c] = f"{year}-Q{q[0]}"
            if q[1]:
                prelim.add(colper[c])
    data, carry, started = {}, {}, False
    maxr = max(r for r, _ in cells)
    for r in range(q_row + 1, maxr + 1):
        labels = []
        for lc in label_cols:
            v = cells.get((r, lc))
            if isinstance(v, str) and v.strip():
                carry[lc] = v.strip()
                # a new state resets the sub-label carry
                for lc2 in label_cols:
                    if lc2 > lc:
                        carry.pop(lc2, None)
            labels.append(carry.get(lc))
        vals = {p: tonum(cells.get((r, c))) for c, p in colper.items() if tonum(cells.get((r, c))) is not None}
        a = str(cells.get((r, 1)) or "")
        if started and ("change" in a.lower() or "perubahan" in a.lower()):
            break
        if vals and labels[-1]:
            started = True
            data[tuple(labels)] = vals
    return data, prelim

def long_table(cells, header_row=4):
    """NAPIC 'Table 1.x / 2.x' layout: quarterly rows (A=year carried, B=quarter), series names in row 4."""
    names = {c: str(v).strip() for (r, c), v in cells.items() if r == header_row and isinstance(v, str)}
    maxr = max(r for r, _ in cells)
    out, year, inq, prelim = {n: {} for n in names.values()}, None, False, set()
    for r in range(1, maxr + 1):
        a = cells.get((r, 1))
        if isinstance(a, str) and "quarterly" in a.lower():
            inq = True
            continue
        if not inq:
            continue
        if isinstance(a, int):
            year = a
        q = norm_q(cells.get((r, 2)))
        if not (q and year):
            continue
        per = f"{year}-Q{q[0]}"
        if q[1]:
            prelim.add(per)
        for c, n in names.items():
            v = tonum(cells.get((r, c)))
            if v is not None:
                out[n][per] = v
    return out, prelim

def prev_year(per):
    y, q = per.split("-Q")
    return f"{int(y) - 1}-Q{q}"

def yoy(series, per):
    a, b = series.get(per), series.get(prev_year(per))
    return round((a / b - 1) * 100, 1) if a and b else None

# ---------------------------------------------------------------- 1. NAPIC MHPI
def napic_mhpi(offline):
    meta = {}
    link = None
    if not offline:
        try:
            html = http_get(NAPIC_LIST).decode("utf-8", "ignore")
            cands = []
            for m in re.finditer(r"storage/app/media/+3-penerbitan/[^\"'<>]*?Jadual Penerbitan MHPI Q([1-4]) (\d{4})P?[^\"'<>]*?\.xlsx", html):
                cands.append(((int(m.group(2)), int(m.group(1))), m.group(0)))
            if cands:
                cands.sort()
                link = NAPIC_BASE + urllib.parse.quote(cands[-1][1])
        except Exception as e:
            log("  ! NAPIC listing failed:", e)
    path, how = cached("napic_mhpi_latest.xlsx", link or "about:blank", offline or not link)
    if how == "fetched":
        meta_put("napic_xlsx_url", link)
    link = link if how == "fetched" else meta_get("napic_xlsx_url")
    meta.update(file_url=link or NAPIC_LIST, fetch=how)
    wb = read_xlsx(path)
    by_state = {}
    for key, sheet, typ in [("index", "TABLE I", "all"), ("price", "TABLE II", "all"), ("price", "TABLE V", "terraced"),
                            ("price", "TABLE X", "highrise"), ("price", "TABLE XII", "semid"), ("price", "TABLE XIV", "detached"),
                            ("index", "TABLE IV", "terraced"), ("index", "TABLE IX", "highrise"),
                            ("index", "TABLE XI", "semid"), ("index", "TABLE XIII", "detached")]:
        tab, prelim = wide_table(wb[sheet])
        meta.setdefault("prelim", set()).update(prelim)
        for (label,), ser in tab.items():
            by_state.setdefault(label, {}).setdefault(key, {})[typ] = ser
    dist_price, _ = wide_table(wb["TABLE VIII"], label_cols=(1, 2))
    long = {}
    for sheet, region in [("TABLE 1.0", "Malaysia"), ("Table 1.1", "Kuala Lumpur"), ("Table 2.1", "Selangor"),
                          ("Table 1.2", "KL terraced regions"), ("Table 1.3", "KL high-rise regions"),
                          ("Table 2.2", "Selangor terraced districts"), ("Table 2.3", "Selangor high-rise districts"),
                          ("Table 4.1", "Penang"), ("Table 4.2", "Penang terraced regions"), ("Table 4.3", "Penang high-rise regions")]:
        ser, prelim = long_table(wb[sheet])
        meta["prelim"].update(prelim)
        long[region] = ser
    latest = max(long["Malaysia"]["All House"])
    meta["latest_period"] = latest
    meta["prelim"] = sorted(meta["prelim"])
    m = re.search(r"Q([1-4])%20(\d{4})", link or "")
    meta["publication"] = f"Jadual Penerbitan MHPI Q{m.group(1)} {m.group(2)}P" if m else "MHPI tables (cached)"
    return {"by_state": by_state, "district_terraced_price": {f"{a}|{b}": s for (a, b), s in dist_price.items()},
            "long": long, "meta": meta}

# ---------------------------------------------------------------- 2. NAPIC open transactions
def parse_month(s):
    m = re.match(r"(\w+)\s+(\d{4})", s.strip())
    return f"{m.group(2)}-{MONTHS[m.group(1)]:02d}"

def num(s):
    try:
        v = float(str(s).replace(",", "").strip())
        return v if v > 0 else None
    except ValueError:
        return None

def mukim_name(v):
    """Penang (and some other) mukims are numbered or lettered in the file: show them as 'Mukim 12'."""
    v = v.strip()
    return f"Mukim {v}" if re.fullmatch(r"\d+|[A-Za-z]", v) else v

def napic_transactions(offline):
    rows, meta = [], {}
    for state, param, fname in [("Kuala Lumpur", "WP Kuala Lumpur", "napic_open_kl.csv"), ("Selangor", "Selangor", "napic_open_selangor.csv"),
                                ("Penang", "Pulau Pinang", "napic_open_penang.csv")]:
        path, how = cached(fname, TABLEAU_CSV + urllib.parse.quote(param), offline, timeout=240)
        meta[state] = how
        with open(path, encoding="utf-8-sig", newline="") as f:
            rd = csv.reader(f)
            head = [h.strip() for h in next(rd)]
            ix = {h: i for i, h in enumerate(head)}
            # 'Unit' appears twice: first = land/parcel unit, second = floor-area unit
            for x in rd:
                if len(x) < len(head):
                    continue
                ptype = x[ix["Property Type"]].strip()
                price = num(x[ix["Transaction Price"]])
                if not price or ptype not in TYPE_GROUPS:
                    continue
                rows.append(dict(state=state, district=x[ix["District"]].strip(), mukim=mukim_name(x[ix["Mukim"]]),
                                 month=parse_month(x[ix["Month, Year of Transaction Date"]]), ptype=ptype,
                                 grp=TYPE_GROUPS[ptype], scheme=x[ix["Scheme Name/Area"]].strip(), road=x[ix["Road Name"]].strip(),
                                 tenure=x[ix["Tenure"]].strip(), price=price, land_sqm=num(x[ix["Land/Parcel Area"]]),
                                 floor_sqm=num(x[ix["Main Floor Area"]]), level=x[ix["Unit Level"]].strip()))
    try:
        if not offline:
            wbm = json.loads(http_get(TABLEAU_META))
            meta["tableau_last_publish"] = dt.datetime.fromtimestamp(wbm["lastPublishDate"] / 1000, dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d")
            meta_put("tableau_last_publish", meta["tableau_last_publish"])
    except Exception as e:
        log("  ! tableau meta:", e)
    meta.setdefault("tableau_last_publish", meta_get("tableau_last_publish", "n/a"))
    return rows, meta

def psf(r):
    if r["grp"] in STRATA_GROUPS:
        a = r["land_sqm"]        # strata: the 'Land/Parcel Area' column holds the unit's parcel area
        ok = a and 15 <= a <= 1500
    else:
        a = r["floor_sqm"]       # landed: main floor (built-up) area
        ok = a and 30 <= a <= 3000
    if not ok:
        return None
    v = r["price"] / (a * SQM_TO_SQFT)
    return v if 30 <= v <= 6000 else None

def month_add(ym, k):
    y, m = map(int, ym.split("-"))
    t = y * 12 + (m - 1) + k
    return f"{t // 12}-{t % 12 + 1:02d}"

def q(vals, p):
    vals = sorted(vals)
    if not vals:
        return None
    k = (len(vals) - 1) * p
    f = int(k)
    return vals[f] + (vals[min(f + 1, len(vals) - 1)] - vals[f]) * (k - f)

def rule_ok(r, rule):
    if "mukim" in rule and r["mukim"] not in rule["mukim"]:
        return False
    if "district" in rule and r["district"] not in rule["district"]:
        return False
    if "any" in rule:
        text = (r["scheme"] + " | " + r["road"]).upper()
        if not any(k in text for k in rule["any"]):
            return False
    if "or" in rule and not any(rule_ok(r, sub) for sub in rule["or"]):
        return False
    return True

def matches(r, area):
    return r["state"] == area["state"] and rule_ok(r, area["rule"])

def foreign_eligible(r, rules):
    """True if a transfer is at or above the foreign-buyer minimum for its state/district and kind of title.
    Each rule gives strata_min_rm and landed_min_rm (None = landed on individual title not permitted).
    Low/medium-cost housing is never open to foreign buyers."""
    if r["grp"] == "lowcost":
        return False
    for ru in rules:
        if ru["state"] == r["state"] and (not ru.get("districts") or r["district"] in ru["districts"]):
            m = ru["strata_min_rm"] if r["grp"] in STRATA_GROUPS else ru["landed_min_rm"]
            return m is not None and r["price"] >= m
    return False

def summarise(rs, lo12, hi12, lo_prev, hi_prev, min_n=30):
    prices = [r["price"] for r in rs]
    out = {"n": len(rs), "median": round(statistics.median(prices)) if prices else None,
           "p25": round(q(prices, .25)) if prices else None, "p75": round(q(prices, .75)) if prices else None}
    ps = [p for p in (psf(r) for r in rs) if p]
    out["psf"] = round(statistics.median(ps)) if len(ps) >= 10 else None
    out["psf_n"] = len(ps)
    cur = [r["price"] for r in rs if lo12 <= r["month"] <= hi12]
    prv = [r["price"] for r in rs if lo_prev <= r["month"] <= hi_prev]
    out["n12"], out["nprev"] = len(cur), len(prv)
    out["yoy"] = round((statistics.median(cur) / statistics.median(prv) - 1) * 100, 1) if len(cur) >= min_n and len(prv) >= min_n else None
    return out

def build_areas(rows, curated, rules):
    latest = max(r["month"] for r in rows)
    start = month_add(latest, -23)
    lo12, lo_prev, hi_prev = month_add(latest, -11), start, month_add(latest, -12)
    win = [r for r in rows if r["month"] >= start]
    min_n = curated.get("min_transactions", 30)
    areas, skipped = [], []
    for a in curated["areas"]:
        rs = [r for r in win if matches(r, a)]
        if len(rs) < min_n:
            skipped.append({"name": a["name"], "n": len(rs)})
            continue
        item = {k: a[k] for k in ("id", "name", "level", "state", "lat", "lon", "coord_source")}
        item["covers"] = a.get("covers")
        item["rule_text"] = rule_text(a)
        item["all"] = summarise(rs, lo12, latest, lo_prev, hi_prev, min_n)
        item["types"] = {}
        for g in GROUP_LABEL:
            if g == "all":
                continue
            sub = [r for r in rs if r["grp"] == g]
            if len(sub) >= 10:
                item["types"][g] = summarise(sub, lo12, latest, lo_prev, hi_prev, min_n)
        item["freehold_pct"] = round(100 * sum(r["tenure"] == "Freehold" for r in rs) / len(rs))
        # foreign-buyer price band (strata-only in Selangor; island/mainland and strata/landed split in Penang)
        elig = [r for r in rs if foreign_eligible(r, rules)]
        item["foreign_band_n"] = len(elig)
        item["foreign_band_pct"] = round(100 * len(elig) / len(rs), 1)
        sc = {}
        for r in rs:
            sc.setdefault(r["scheme"], []).append(r["price"])
        top = sorted(sc.items(), key=lambda kv: -len(kv[1]))[:3]
        item["top_schemes"] = [{"name": k.title(), "n": len(v), "median": round(statistics.median(v))} for k, v in top if k]
        mk = {}
        for r in rs:
            mk[r["mukim"]] = mk.get(r["mukim"], 0) + 1
        item["mukims"] = sorted(mk, key=lambda k: -mk[k])[:4]
        areas.append(item)
    state_tx = {}
    for st_ in STATES:
        rs = [r for r in win if r["state"] == st_]
        state_tx[st_] = summarise(rs, lo12, latest, lo_prev, hi_prev)
        state_tx[st_]["by_type"] = {g: summarise([r for r in rs if r["grp"] == g], lo12, latest, lo_prev, hi_prev) for g in GROUP_LABEL if g != "all"}
    months = {}
    for r in rows:
        months[r["month"]] = months.get(r["month"], 0) + 1
    window = {"start": start, "end": latest, "last12": [lo12, latest], "prev12": [lo_prev, hi_prev]}
    return areas, skipped, state_tx, window, months

def rule_text(a):
    r, parts = a["rule"], []
    if "any" in r:
        parts.append("scheme or road name contains " + " / ".join(f"“{k.title()}”" for k in r["any"]))
    if "mukim" in r:
        parts.append(("mukim " if a["level"] != "official" else "") + ", ".join(r["mukim"]))
    if "district" in r:
        parts.append("district " + ", ".join(r["district"]))
    return "; ".join(parts) + f" ({a['state']})"

# ---------------------------------------------------------------- 3-5. BNM / DOSM
def bnm_fsi07(offline):
    path, how = cached("bnm_fsi07.csv", BNM_FSI07, offline)
    idx, chg = {}, {}
    with open(path, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if r["INDICATOR"] == "FSI07_mhpi":
                idx[r["TIME_PERIOD"]] = float(r["OBS_VALUE"])
            elif r["INDICATOR"] == "FSI07_mhpi_annual_change":
                chg[r["TIME_PERIOD"]] = float(r["OBS_VALUE"])
    return {"index": idx, "annual_change": chg, "fetch": how}

def dosm_income(offline):
    path, how = cached("dosm_hh_income_state.json", DOSM_INCOME, offline)
    d = json.load(open(path))
    out = {}
    for x in d:
        s = {"W.P. Kuala Lumpur": "Kuala Lumpur", "Selangor": "Selangor", "Pulau Pinang": "Penang"}.get(x["state"])
        if s and x.get("income_median"):
            if s not in out or x["date"] > out[s]["date"]:
                out[s] = {"date": x["date"], "year": int(x["date"][:4]), "median_monthly": x["income_median"], "mean_monthly": x["income_mean"]}
    return {"by_state": out, "fetch": how}

def bnm_rates(offline):
    h = {"Accept": "application/vnd.BNM.API.v1+json"}
    out = {}
    try:
        p, how = cached("bnm_fx_sgd.json", BNM_FX, offline, headers=h)
        d = json.load(open(p))["data"]["rate"]
        mid = (d["buying_rate"] + d["selling_rate"]) / 2
        out["sgd"] = {"date": d["date"], "buying": d["buying_rate"], "selling": d["selling_rate"], "mid": round(mid, 4), "fetch": how}
    except Exception as e:
        log("  ! FX:", e)
    try:
        p, how = cached("bnm_opr.json", BNM_OPR, offline, headers=h)
        d = json.load(open(p))["data"]
        out["opr"] = {"date": d["date"], "level": d["new_opr_level"], "fetch": how}
    except Exception as e:
        log("  ! OPR:", e)
    return out

# ---------------------------------------------------------------- SQLite
SCHEMA = """
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, run_at TEXT, napic_period TEXT, tx_window TEXT, notes TEXT);
CREATE TABLE IF NOT EXISTS napic_series(source_table TEXT, region TEXT, series TEXT, measure TEXT, period TEXT, value REAL,
  preliminary INTEGER, publication TEXT, PRIMARY KEY(source_table, region, series, measure, period, publication));
CREATE TABLE IF NOT EXISTS transactions(state TEXT, district TEXT, mukim TEXT, month TEXT, property_type TEXT, type_group TEXT,
  scheme TEXT, road TEXT, tenure TEXT, price REAL, land_sqm REAL, floor_sqm REAL, unit_level TEXT);
CREATE TABLE IF NOT EXISTS area_stats(run_id INTEGER, area_id TEXT, name TEXT, level TEXT, state TEXT, type_group TEXT,
  n INTEGER, median REAL, p25 REAL, p75 REAL, psf REAL, yoy REAL, window_start TEXT, window_end TEXT);
CREATE TABLE IF NOT EXISTS reference(key TEXT PRIMARY KEY, value TEXT, as_of TEXT, source TEXT);
"""

def save_sqlite(db, napic, rows, areas, window, bnm, income, rates):
    os.makedirs(os.path.dirname(db), exist_ok=True)
    con = sqlite3.connect(db)
    con.executescript(SCHEMA)
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).isoformat(timespec="seconds")
    cur = con.execute("INSERT INTO runs(run_at, napic_period, tx_window, notes) VALUES(?,?,?,?)",
                      (now, napic["meta"]["latest_period"], f"{window['start']}..{window['end']}", napic["meta"]["publication"]))
    run_id = cur.lastrowid
    pub, prelim = napic["meta"]["publication"], set(napic["meta"]["prelim"])
    recs = []
    for st_, d in napic["by_state"].items():
        for measure, types in d.items():
            for typ, ser in types.items():
                for per, v in ser.items():
                    recs.append(("TABLE I-XIV", st_, typ, measure, per, v, per in prelim, pub))
    for key, ser in napic["district_terraced_price"].items():
        for per, v in ser.items():
            recs.append(("TABLE VIII", key, "terraced", "price", per, v, per in prelim, pub))
    for region, d in napic["long"].items():
        for series, ser in d.items():
            for per, v in ser.items():
                recs.append(("Table 1.x/2.x", region, series, "index", per, v, per in prelim, pub))
    con.executemany("INSERT OR REPLACE INTO napic_series VALUES(?,?,?,?,?,?,?,?)", recs)
    con.execute("DELETE FROM transactions")  # the open-data file is a full snapshot; replace it
    con.executemany("INSERT INTO transactions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [(r["state"], r["district"], r["mukim"], r["month"], r["ptype"], r["grp"], r["scheme"], r["road"],
                      r["tenure"], r["price"], r["land_sqm"], r["floor_sqm"], r["level"]) for r in rows])
    st = []
    for a in areas:
        for g, s in [("all", a["all"])] + list(a["types"].items()):
            st.append((run_id, a["id"], a["name"], a["level"], a["state"], g, s["n"], s["median"], s["p25"], s["p75"], s["psf"], s["yoy"], window["start"], window["end"]))
    con.executemany("INSERT INTO area_stats VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", st)
    ref = [("bnm_mhpi_latest", json.dumps({k: bnm["index"][k] for k in sorted(bnm["index"])[-8:]}), max(bnm["index"]), BNM_FSI07)]
    for s, v in income["by_state"].items():
        ref.append((f"hh_income_median_{s}", str(v["median_monthly"]), v["date"], DOSM_INCOME))
    if "sgd" in rates:
        ref.append(("fx_sgd_myr_mid", str(rates["sgd"]["mid"]), rates["sgd"]["date"], BNM_FX))
    if "opr" in rates:
        ref.append(("bnm_opr", str(rates["opr"]["level"]), rates["opr"]["date"], BNM_OPR))
    con.executemany("INSERT OR REPLACE INTO reference VALUES(?,?,?,?)", ref)
    con.commit()
    con.close()
    return run_id

# ---------------------------------------------------------------- dashboard payload
def period_label(p):
    y, q_ = p.split("-Q")
    return f"Q{q_} {y}"

_MON_ABBR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
_MON_FULL = ["January", "February", "March", "April", "May", "June",
             "July", "August", "September", "October", "November", "December"]

def freshness_info(period, preliminary, generated_at):
    """Labels for the dashboard's data-freshness note.

    `period` is the latest NAPIC quarter parsed from the MHPI tables ("2026-Q3").
    `generated_at` is this run's build timestamp ("2026-12-03 13:49", MYT).
    NAPIC publishes a quarter roughly two and a half months after it ends, so the
    next release is about one quarter ahead of `period`, plus that lag. The month
    is approximate ("mid-March 2027"): quarter-end month + 3 lands mid-way through
    the publication month.
    """
    built = dt.datetime.strptime(generated_at[:10], "%Y-%m-%d")
    year, q = (int(x) for x in period.split("-Q"))
    nq, ny = (1, year + 1) if q == 4 else (q + 1, year)
    pub_month = nq * 3 + 3
    pub_year = ny
    if pub_month > 12:
        pub_month -= 12
        pub_year += 1
    return {
        "built_label": f"{built.day} {_MON_ABBR[built.month - 1]} {built.year}",
        "next_period": f"{ny}-Q{nq}",
        "next_period_label": period_label(f"{ny}-Q{nq}"),
        "next_expected": f"mid-{_MON_FULL[pub_month - 1]} {pub_year}",
        "preliminary": bool(preliminary),
        "lag": "about 2.5 months after the next quarter ends",
    }

def first_rule_per_state(rules):
    seen, out = set(), []
    for r in rules:
        if r["state"] not in seen:
            seen.add(r["state"])
            out.append(r)
    return out

def build_payload(napic, areas, skipped, state_tx, window, months, txmeta, bnm, income, rates, fb, curated):
    lp = napic["meta"]["latest_period"]
    prelim = set(napic["meta"]["prelim"])
    bs = napic["by_state"]
    states = {}
    for s in ("Malaysia",) + STATES:
        d = bs[NAPIC_STATE[s]]
        types = {}
        for t in ("all", "terraced", "highrise", "semid", "detached"):
            pr, ix = d["price"].get(t, {}), d["index"].get(t, {})
            types[t] = {"price": round(pr[lp]) if lp in pr else None, "price_prev_year": round(pr[prev_year(lp)]) if prev_year(lp) in pr else None,
                        "index": ix.get(lp), "yoy": yoy(ix, lp), "price_yoy": yoy(pr, lp)}
        states[s] = {"types": types}
    for s, v in income["by_state"].items():
        p = states[s]["types"]["all"]["price"]
        states[s]["income"] = v
        states[s]["price_to_income"] = round(p / (v["median_monthly"] * 12), 1) if p else None
    # trends
    L = napic["long"]
    periods = sorted(L["Malaysia"]["All House"])
    trend_index = {"periods": periods, "Malaysia": [L["Malaysia"]["All House"].get(p) for p in periods],
                   "Kuala Lumpur": [L["Kuala Lumpur"]["All House"].get(p) for p in periods],
                   "Selangor": [L["Selangor"]["All House"].get(p) for p in periods],
                   "Penang": [L["Penang"]["All House"].get(p) for p in periods]}
    trend_type = {}
    for s, key_map in [("Kuala Lumpur", {"Terraced": "terraced", "High-Rise": "highrise", "Semi-Detached": "semid", "Detached": "detached"}),
                       ("Selangor", {"Terrace": "terraced", "High-Rise": "highrise", "Semi-Detach": "semid", "Detach": "detached"}),
                       ("Penang", {"Terrace": "terraced", "High-Rise": "highrise", "Semi-Detach": "semid", "Detach": "detached"})]:
        trend_type[s] = {g: [L[s][k].get(p) for p in periods] for k, g in key_map.items() if k in L[s]}
    pp = sorted(bs["Malaysia"]["price"]["all"])
    trend_price = {"periods": pp, **{s: [round(bs[NAPIC_STATE[s]]["price"]["all"][p]) if p in bs[NAPIC_STATE[s]]["price"]["all"] else None for p in pp] for s in ("Malaysia",) + STATES}}
    # NAPIC districts / regions
    region_ix = {"KL Central": ("KL terraced regions", "Kuala Lumpur Central"), "KL North": ("KL terraced regions", "Kuala Lumpur North"),
                 "KL South": ("KL terraced regions", "Kuala Lumpur South")}
    districts = []
    for key, ser in napic["district_terraced_price"].items():
        st_, d = key.split("|")
        if st_ == "Pulau Pinang":
            st_ = "Penang"
            pen = {"Pulau Pinang(Island)": ("Penang Island", "Pulau Pinang (Island)"), "Seberang Perai": ("Seberang Perai", "Seberang Perai")}[d]
            d, ixser = pen[0], L["Penang terraced regions"].get(pen[1])
        elif st_ not in ("Kuala Lumpur", "Selangor"):
            continue
        else:
            ixser = L["KL terraced regions"].get(region_ix[d][1]) if d in region_ix else L["Selangor terraced districts"].get(d)
        districts.append({"state": st_, "name": d, "type": "terraced", "price": round(ser[lp]) if lp in ser else None,
                          "index_yoy": yoy(ixser or {}, lp), "price_yoy": yoy(ser, lp)})
    hr = bs  # high-rise regions are rows of TABLE X
    hr_rows = [("Kuala Lumpur", "KL Central", "KL high-rise regions", "Kuala Lumpur Central"), ("Kuala Lumpur", "KL North", "KL high-rise regions", "Kuala Lumpur North"),
               ("Kuala Lumpur", "KL South", "KL high-rise regions", "Kuala Lumpur South"), ("Selangor", "Petaling", "Selangor high-rise districts", "Petaling"),
               ("Selangor", "Hulu Langat", "Selangor high-rise districts", "Hulu Langat"),
               ("Penang", "Pulau Pinang (Island)", "Penang high-rise regions", "Pulau Pinang (Island)"), ("Penang", "Seberang Perai", "Penang high-rise regions", "Seberang Perai")]
    for st_, d, lt, col in hr_rows:
        ser = hr.get(d, {}).get("price", {}).get("highrise", {})
        d = "Penang Island" if d == "Pulau Pinang (Island)" else d
        districts.append({"state": st_, "name": d, "type": "highrise", "price": round(ser[lp]) if lp in ser else None,
                          "index_yoy": yoy(L[lt].get(col, {}), lp), "price_yoy": yoy(ser, lp)})
    sources = [
        {"name": "NAPIC (JPPH) Malaysian House Price Index – " + napic["meta"]["publication"], "url": napic["meta"]["file_url"], "page": NAPIC_LIST,
         "as_of": period_label(lp) + (" (preliminary)" if lp in prelim else ""), "used_for": "State averages and index by type, district terraced averages, KL/Selangor/Penang high-rise regions, trend charts"},
        {"name": "NAPIC Open Sales Data – residential transfers, WP Kuala Lumpur, Selangor & Pulau Pinang (Tableau Public export)", "url": OPEN_SALES_PAGE, "page": OPEN_SALES_PAGE,
         "as_of": f"transactions {window['start']} to {window['end']}; workbook published {txmeta.get('tableau_last_publish', 'n/a')}", "used_for": "Area medians, price psf, counts, YoY of medians, schemes, foreign-buyer price band"},
        {"name": "Bank Negara Malaysia – Residential real estate prices (NSDP FSI07)", "url": BNM_FSI07, "page": BNM_FSI07_PAGE,
         "as_of": max(bnm["index"]).replace("-", " "), "used_for": "Cross-check of the national MHPI"},
        {"name": "DOSM – Household income by state (data.gov.my, CC BY 4.0)", "url": DOSM_INCOME, "page": DOSM_INCOME_PAGE,
         "as_of": str(income["by_state"].get("Selangor", {}).get("year", "")), "used_for": "Price-to-income ratio"},
        {"name": "Bank Negara Malaysia Open API – SGD exchange rate & OPR", "url": BNM_FX, "page": BNM_API_PAGE,
         "as_of": f"FX {rates.get('sgd', {}).get('date', 'n/a')} 11:30 session; OPR set {rates.get('opr', {}).get('date', 'n/a')}", "used_for": "Default SGD conversion rate; context for the mortgage-rate assumption"},
    ] + [{"name": r["source"], "url": r["url"], "page": r["url"], "as_of": r["as_of"], "used_for": f"Foreign-buyer minimum – {r['state']} {r['zone']}"} for r in first_rule_per_state(fb["rules"])] + [
        {"name": "Penang Bar Committee circular CPC 2/25 (14 Mar 2025) – confirms the PTG Penang control prices from 1 Jan 2025", "url": r["secondary_url"], "page": r["secondary_url"],
         "as_of": "2025-03-14", "used_for": "Cross-check of the Penang foreign-buyer minimums"} for r in fb["rules"] if r.get("secondary_url")][:1] + [
        {"name": "OpenStreetMap Nominatim (© OpenStreetMap contributors, ODbL)", "url": "https://nominatim.openstreetmap.org/", "page": "https://www.openstreetmap.org/copyright",
         "as_of": "queried 3 Dec 2026", "used_for": "Approximate pin coordinates (data/curated_areas.json)"}]
    generated_at = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    return {
        "generated_at": generated_at,
        "freshness": freshness_info(lp, lp in prelim, generated_at),
        "napic_period": lp, "napic_period_label": period_label(lp), "napic_prelim": lp in prelim,
        "states": states, "trend_index": trend_index, "trend_price": trend_price, "trend_type": trend_type,
        "districts": districts, "areas": areas, "skipped_areas": skipped, "state_tx": state_tx, "tx_window": window,
        "tx_months": dict(sorted(months.items())), "group_labels": GROUP_LABEL,
        "bnm": {"latest": max(bnm["index"]), "index": bnm["index"][max(bnm["index"])], "annual_change": bnm["annual_change"].get(max(bnm["index"]))},
        "rates": rates, "foreign_rules": fb["rules"], "sources": sources,
    }

def render(payload, template, out):
    html = open(template, encoding="utf-8").read()
    js = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    for k, v in {"__LEAFLET_CSS__": LEAFLET_CSS, "__LEAFLET_CSS_SRI__": LEAFLET_CSS_SRI, "__LEAFLET_JS__": LEAFLET_JS,
                 "__LEAFLET_JS_SRI__": LEAFLET_JS_SRI, "__CHART_JS__": CHART_JS, "__CHART_JS_SRI__": CHART_JS_SRI}.items():
        html = html.replace(k, v)
    html = html.replace("__DATA_JSON__", js)
    with open(out, "w", encoding="utf-8") as f:
        f.write(html)

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--offline", action="store_true", help="use cached files in data/raw instead of downloading")
    ap.add_argument("--db", default=os.path.join(DATA, "housing.sqlite"))
    ap.add_argument("--dashboard", default=os.path.join(HERE, "dashboard.html"))
    ap.add_argument("--template", default=os.path.join(HERE, "dashboard_template.html"))
    a = ap.parse_args()
    curated = json.load(open(os.path.join(DATA, "curated_areas.json"), encoding="utf-8"))
    fb = json.load(open(os.path.join(DATA, "curated_foreign_buyer_rules.json"), encoding="utf-8"))
    log("1/5 NAPIC MHPI tables…")
    napic = napic_mhpi(a.offline)
    log("    latest period", napic["meta"]["latest_period"], "|", napic["meta"]["publication"])
    log("2/5 NAPIC open transactions (KL, Selangor, Penang)…")
    rows, txmeta = napic_transactions(a.offline)
    log(f"    {len(rows):,} residential rows")
    areas, skipped, state_tx, window, months = build_areas(rows, curated, fb["rules"])
    log(f"    {len(areas)} areas with ≥{curated.get('min_transactions', 30)} transactions in {window['start']}..{window['end']}; skipped {[s['name'] for s in skipped]}")
    log("3/5 BNM FSI07, DOSM income, BNM FX/OPR…")
    bnm, income, rates = bnm_fsi07(a.offline), dosm_income(a.offline), bnm_rates(a.offline)
    log("4/5 SQLite →", a.db)
    save_sqlite(a.db, napic, rows, areas, window, bnm, income, rates)
    log("5/5 dashboard →", a.dashboard)
    render(build_payload(napic, areas, skipped, state_tx, window, months, txmeta, bnm, income, rates, fb, curated), a.template, a.dashboard)
    log("done")

if __name__ == "__main__":
    main()
