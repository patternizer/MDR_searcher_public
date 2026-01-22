#!/usr/bin/env python3
# ====================================================================
# MDR-searcher-batch-extents.py 
# Version v3
#
# michael.taylor@cefas.gov.uk
# 01-Dec-2025
#
# - combined extraction + duration + spatial footprint
# - Title-first years with 2-digit logic (incl. 1A/62)
# - Explicit StartDate / EndDate priority
# - No raw_text column
#
# $ python mdr-searcher-batch-extents.py --queries-file queries.txt --paginate-method url --no-html-fetch --max-pages 0 --out mdr_metadata
# ====================================================================

import argparse, asyncio, os, re, sys, csv, json, requests, openpyxl
from datetime import datetime
from openpyxl.styles import Font
from typing import List
from playwright.sync_api import sync_playwright
from urllib.parse import quote

MDR_BASE  = "https://mdr.cefas.co.uk"
DATA_BASE = "https://data.cefas.co.uk"
API_BASE  = "https://data-api.cefas.co.uk/api"

# --------------------------------------------------------------------
# DATA LAYER / SPATIAL LAYER CLASSIFIERS
# --------------------------------------------------------------------

DATA_LAYER_MAP = {
    # Pelagic / plankton first (to avoid being trumped by "oxygen" etc.)
    "plankton": "Pelagic",
    "pelagic": "Pelagic",

    # Nutrients
    "nutrient": "Nutrients",
    "nutrients": "Nutrients",
    "nitrate": "Nutrients",
    "phosphate": "Nutrients",

    # Chlorophyll
    "chlorophyll": "Chlorophyll",
    "chl-a": "Chlorophyll",
    "chl a": "Chlorophyll",
    "chl ": "Chlorophyll",

    # Dissolved oxygen
    "dissolved oxygen": "Dissolved Oxygen",
    "dissolved-oxygen": "Dissolved Oxygen",
    "do ": "Dissolved Oxygen",
    " oxygen": "Dissolved Oxygen",

    # Noise
    "noise": "Noise",
    "acoustic": "Noise",

    # Invasive
    "invasive": "Invasive Species",
    "non-native": "Invasive Species",
}

SPATIAL_LAYER_MAP = {
    # In situ
    "ctd": "In Situ",
    "insitu": "In Situ",
    "in-situ": "In Situ",
    "in situ": "In Situ",
    "bottle": "In Situ",

    # Sensor / mooring
    "mooring": "Sensor",
    "sensor": "Sensor",

    # Satellite
    "satellite": "Satellite",
    "sentinel": "Satellite",

    # Model
    "model": "Model",
    "hindcast": "Model",
    "reanalysis": "Model",
}

def classify_layer(title: str, meta_text: str, mapping: dict):
    """
    Two-pass classification:
      1) Title only (highest priority)
      2) Title + metadata text if still None
    """
    t_title = title.lower()
    for k, v in mapping.items():
        if k in t_title:
            return v

    t_all = (title + " " + meta_text).lower()
    for k, v in mapping.items():
        if k in t_all:
            return v

    return None


# =========================================================
# PAGE + NAVIGATION ENGINE
# =========================================================

def goto(page, url):
    page.goto(url, timeout=60000, wait_until="domcontentloaded")
    page.wait_for_timeout(500)

def accept_cookies(page):
    for sel in ["#onetrust-accept-btn-handler", "text=Accept all cookies", "text=Accept all", "text=Accept"]:
        try:
            el = page.locator(sel).first
            if el.is_visible():
                el.click()
                return
        except:
            pass

def wait_for_results(page, limit=400):
    for _ in range(limit):
        if page.locator("a[href*='/view/']").count() > 0:
            return True
        page.wait_for_timeout(200)
    return False

def get_ids(page) -> List[int]:
    wait_for_results(page)
    urls = page.eval_on_selector_all("a[href*='/view/']", "els=>els.map(e=>e.href)")
    ids = []
    for u in urls:
        m = re.search(r"/view/(\d+)", u or "")
        if m:
            v = int(m.group(1))
            if v not in ids:
                ids.append(v)
    return ids

def click_next(page, last_ids):
    btn = page.locator("button:has-text('Next'),a:has-text('Next')").first
    if not btn or not btn.is_visible():
        return False
    if btn.get_attribute("disabled") or btn.get_attribute("aria-disabled") == "true":
        return False
    btn.click()
    page.wait_for_timeout(600)
    new = get_ids(page)
    return new != last_ids

def ui_ids(page, q, max_pages):
    ids = []
    goto(page, f"{DATA_BASE}/search/1/{quote(q)}")
    accept_cookies(page)
    while True:
        current = get_ids(page)
        for i in current:
            if i not in ids:
                ids.append(i)
        if not click_next(page, current):
            break
        if max_pages > 0 and len(ids) > max_pages * 20:
            break
    return ids

def url_ids(page, q, max_pages):
    ids = set()
    seen = set()
    page_n = 1
    while True:
        goto(page, f"{DATA_BASE}/search/{page_n}/{quote(q)}")
        accept_cookies(page)
        new = get_ids(page)
        sig = tuple(new)
        if not new or sig in seen:
            break
        seen.add(sig)
        ids.update(new)
        page_n += 1
        if max_pages > 0 and page_n > max_pages:
            break
    return sorted(ids)

# =========================================================
# METADATA FETCH
# =========================================================

def fetch_meta(hid: int, no_html: bool):
    api = f"{API_BASE}/holdings/{hid}"
    html_url = f"{MDR_BASE}/view/{hid}"

    try:
        j = requests.get(api, timeout=15).json()
    except Exception:
        j = {}

    # Title from API
    title = (j.get("title") or j.get("Title") or "").strip()

    # Optional HTML
    html_txt = ""
    if not no_html:
        try:
            r = requests.get(html_url, timeout=15)
            if r.ok:
                html_txt = r.text
        except Exception:
            html_txt = ""

    return {
        "id": hid,
        "url": html_url,
        "title": title,
        "meta": j,
        "html": html_txt,
    }

# =========================================================
# 🔥 TITLE-FIRST TEMPORAL ENGINE — V3.3
# =========================================================

YEAR4    = re.compile(r"\b(19\d{2}|20\d{2})\b")
RANGE_Y  = re.compile(r"\b(19\d{2}|20\d{2})\s*[-–/]\s*(19\d{2}|20\d{2})\b")
OPEN_Y1  = re.compile(r"\bsince\s+(19\d{2}|20\d{2})", re.I)
OPEN_Y2  = re.compile(r"\bfrom\s+(19\d{2}|20\d{2})\s+to\s+present\b", re.I)

MMYYYY   = re.compile(r"\b([0-1]?\d)[/.-](19\d{2}|20\d{2})\b")    # 09/1962
MMYY     = re.compile(r"\b([0-1]?\d)[/.-](\d{2})\b")              # 09/62
SURVEY_YY = re.compile(r"\b[A-Za-z0-9]{1,3}/(\d{2})\b")           # 1A/62 etc.

def two_digit_year_convert(yy: int) -> int:
    """
    0–25  -> 2000–2025
    26–99 -> 1926–1999
    """
    if 0 <= yy <= 25:
        return 2000 + yy
    return 1900 + yy

def parse_title_years(title: str):
    T = title.strip()

    # 1) Explicit YYYY–YYYY
    m = RANGE_Y.search(T)
    if m:
        return int(m.group(1)), int(m.group(2))

    # 2) Open ranges
    m = OPEN_Y1.search(T)
    if m:
        return int(m.group(1)), datetime.now().year

    m = OPEN_Y2.search(T)
    if m:
        return int(m.group(1)), datetime.now().year

    # 3) MM/YYYY (cruise notation)
    m = MMYYYY.search(T)
    if m:
        y = int(m.group(2))
        return y, y

    # 4) MM/YY (two-digit year)
    m = MMYY.search(T)
    if m:
        yy = int(m.group(2))
        year = two_digit_year_convert(yy)
        return year, year

    # 5) Survey code with 2-digit year e.g. 1A/62
    m = SURVEY_YY.search(T)
    if m:
        yy = int(m.group(1))
        year = two_digit_year_convert(yy)
        return year, year

    # 6) Standalone YYYYs in title
    yrs = [int(y) for y in YEAR4.findall(T)]
    if len(yrs) >= 2:
        return min(yrs), max(yrs)
    if len(yrs) == 1:
        return yrs[0], yrs[0]

    return None, None

def get_resource_years(meta: dict):
    """
    Look specifically at 'StartDate' / 'EndDate'
    (and exportName beginTimePosition/endTimePosition) in properties.
    """
    props = meta.get("properties") or []
    start_y = None
    end_y = None

    for p in props:
        pname = p.get("propertyName", "")
        ename = p.get("exportName", "")
        if pname not in ("StartDate", "EndDate") and ename not in ("beginTimePosition", "endTimePosition"):
            continue
        vals = p.get("values") or []
        for v in vals:
            val = str(v.get("value") or "")
            m = YEAR4.search(val)
            if not m:
                continue
            year = int(m.group(1))
            if pname == "StartDate" or ename == "beginTimePosition":
                start_y = year
            if pname == "EndDate" or ename == "endTimePosition":
                end_y = year

    if start_y or end_y:
        # If only one present, treat both as same year
        y1 = start_y or end_y
        y2 = end_y   or start_y
        return y1, y2

    return None, None

def parse_metadata_years(meta_text: str):
    """Scan metadata text (JSON string) for sensible year range."""
    now = datetime.now().year
    yrs = [int(y) for y in YEAR4.findall(meta_text)
           if 1850 <= int(y) <= now]
    if len(yrs) >= 2:
        return min(yrs), max(yrs)
    if len(yrs) == 1:
        return yrs[0], yrs[0]
    return None, None

def compute_duration(y1, y2):
    if not y1 or not y2:
        return None
    return max(1, (y2 - y1 + 1))

def analyse(record: dict):
    """
    Uses title-first temporal logic, then StartDate/EndDate, then metadata-wide years.
    Also sets data_layer and spatial_layer.
    """
    title = record["title"]
    meta  = record["meta"]
    html  = record.get("html", "")

    meta_text = json.dumps(meta, ensure_ascii=False)

    # 1) Title-first
    ts, te = parse_title_years(title)
    y1 = y2 = None

    if ts and te:
        y1, y2 = ts, te
    else:
        # 2) StartDate / EndDate properties
        rs, re = get_resource_years(meta)
        if rs or re:
            y1, y2 = rs, re
        else:
            # 3) Fallback: metadata-wide (but clamped 1850..now)
            ms, me = parse_metadata_years(meta_text)
            y1, y2 = ms, me

    record["year_start_final"] = y1
    record["year_end_final"]   = y2
    record["duration_years"]   = compute_duration(y1, y2)

    # Classification
    record["data_layer"]    = classify_layer(title, meta_text, DATA_LAYER_MAP)
    record["spatial_layer"] = classify_layer(title, meta_text, SPATIAL_LAYER_MAP)

    return record

# =========================================================
# SPATIAL NLP (extent-first)
# =========================================================

REGIONS = [
    "north-east atlantic",
    "northeast atlantic",
    "north atlantic",
    "nw european shelf",
    "bay of biscay",
    "english channel",
    "celtic sea",
    "north sea",
    "irish sea",
    "english waters",
    "uk waters",
    "global ocean",
    "global",
]

def infer_region(title: str, meta_text: str, html: str):
    # 1) Title-only pass (highest priority)
    t_title = title.lower()
    for r in REGIONS:
        if r in t_title:
            return " ".join(w.capitalize() for w in r.split())

    # 2) Full-text pass
    t_all = (title + " " + meta_text + " " + (html or "")).lower()
    for r in REGIONS:
        if r in t_all:
            return " ".join(w.capitalize() for w in r.split())

    return None

def extract_spatial_from_extent(meta: dict):
    ext = meta.get("extent") or {}
    try:
        west  = ext.get("westBoundLongitude")
        east  = ext.get("eastBoundLongitude")
        south = ext.get("southBoundLatitude")
        north = ext.get("northBoundLatitude")
    except AttributeError:
        return None, None, None, None

    if all(v is not None for v in (south, north, west, east)):
        try:
            la1 = float(south)
            la2 = float(north)
            lo1 = float(west)
            lo2 = float(east)
            return la1, la2, lo1, lo2
        except (TypeError, ValueError):
            return None, None, None, None
    return None, None, None, None

COORD = re.compile(r"(-?\d+\.\d+)")

def extract_spatial_fallback(text: str):
    nums = [float(x) for x in COORD.findall(text)]
    if not nums:
        return None, None, None, None

    lats = [n for n in nums if -90 <= n <= 90]
    lons = [n for n in nums if -180 <= n <= 180]

    if not lats or not lons:
        return None, None, None, None

    return min(lats), max(lats), min(lons), max(lons)

def enrich(record: dict):
    meta = record["meta"]
    html = record.get("html", "")
    title = record["title"]
    meta_text = json.dumps(meta, ensure_ascii=False)

    # 1) Try explicit extent block
    la1, la2, lo1, lo2 = extract_spatial_from_extent(meta)

    # 2) If still missing, fallback to numeric scrape
    if la1 is None or la2 is None or lo1 is None or lo2 is None:
        fa1, fa2, fo1, fo2 = extract_spatial_fallback(meta_text + "\n" + html)
        if fa1 is not None:
            la1, la2, lo1, lo2 = fa1, fa2, fo1, fo2

    region = infer_region(title, meta_text, html)

    record["lat_min"] = la1
    record["lat_max"] = la2
    record["lon_min"] = lo1
    record["lon_max"] = lo2
    record["region"]  = region
    record["has_geo"] = int(all(v is not None for v in (la1, la2, lo1, lo2)))

    return record

# =========================================================
# QUERY EXECUTION
# =========================================================

def run_query(page, q, max_pages, mode, no_html):
    print(f"\n🔍 Searching → {q}", flush=True)
    ids = url_ids(page, q, max_pages) if mode == "url" else ui_ids(page, q, max_pages)
    print(f" → {len(ids)} found — fetching metadata", flush=True)

    rows = []
    for n, hid in enumerate(ids, 1):
        rec = fetch_meta(hid, no_html)
        rec = analyse(rec)
        rec = enrich(rec)

        # Lean output row (no raw_text / meta / html)
        rows.append({
            "keyword": q,
            "id": rec["id"],
            "url": rec["url"],
            "title": rec["title"],
            "year_start_final": rec.get("year_start_final"),
            "year_end_final": rec.get("year_end_final"),
            "duration_years": rec.get("duration_years"),
            "data_layer": rec.get("data_layer"),
            "spatial_layer": rec.get("spatial_layer"),
            "lat_min": rec.get("lat_min"),
            "lat_max": rec.get("lat_max"),
            "lon_min": rec.get("lon_min"),
            "lon_max": rec.get("lon_max"),
            "region": rec.get("region"),
            "has_geo": rec.get("has_geo", 0),
        })

        if n % 25 == 0:
            print(f"   {n}/{len(ids)} processed", flush=True)
    return rows

# =========================================================
# EXPORT
# =========================================================

def save(rows, outname):
    ts = datetime.now().strftime("%Y%m%d_%H%M")
    base = f"{outname}_{ts}"

    # JSON
    with open(base + ".json", "w", encoding="utf8") as f:
        json.dump(rows, f, indent=2, ensure_ascii=False)

    # CSV
    with open(base + ".csv", "w", newline="", encoding="utf8") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)

    # XLSX
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "MDR"
    ws.append(list(rows[0].keys()))
    for r in rows:
        ws.append(list(r.values()))

    # Make URLs clickable
    url_idx = list(rows[0].keys()).index("url") + 1
    link_font = Font(color="0000FF", underline="single")
    for row in ws.iter_rows(min_row=2, min_col=url_idx, max_col=url_idx):
        cell = row[0]
        if isinstance(cell.value, str) and cell.value.startswith("http"):
            cell.hyperlink = cell.value
            cell.font = link_font

    wb.save(base + ".xlsx")

    print(f"\n✔ Output saved → {base}.json / .csv / .xlsx\n")

# =========================================================
# BATCH RUNNER + CLI
# =========================================================

def run_batch(queries, headed, mode, pages, nohtml, out):
    all_rows = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not headed)
        page = browser.new_page()
        for q in queries:
            all_rows += run_query(page, q, pages, mode, nohtml)
        browser.close()
    print(f"\nTOTAL RECORDS: {len(all_rows)}")
    if all_rows:
        save(all_rows, out)
    else:
        print("⚠ No records found; nothing to save.")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--query", "-q", action="append")
    ap.add_argument("--queries-file")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--paginate-method", default="url", choices=["url", "ui"])
    ap.add_argument("--max-pages", type=int, default=0)
    ap.add_argument("--no-html-fetch", action="store_true")
    ap.add_argument("--out", default="mdr_metadata")
    a = ap.parse_args()

    Q = []
    if a.query:
        Q += a.query
    if a.queries_file:
        for L in open(a.queries_file, encoding="utf8"):
            if L.strip():
                Q.append(L.strip())
    if not Q:
        sys.exit("No queries supplied")

    run_batch(Q, a.headed, a.paginate_method, a.max_pages, a.no_html_fetch, a.out)

if __name__ == "__main__":
    main()
