#!/usr/bin/env python3
# --------------------------------
# mdr-searcher.py
#
# michael.taylor@cefas.gov.uk
# 20-Oct-2025
# --------------------------------

import argparse, base64, json, re
from urllib.parse import quote
from typing import List
import requests
from playwright.sync_api import sync_playwright

MDR_BASE  = "https://mdr.cefas.co.uk"
DATA_BASE = "https://data.cefas.co.uk"
API_BASE  = "https://data-api.cefas.co.uk/api"

def data_search_url(query: str) -> str:
    return f"{DATA_BASE}/search/1/{quote(query)}"

def goto_and_wait(page, url: str):
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(1000)

def accept_cookies(page):
    for sel in (
        "#onetrust-accept-btn-handler",
        "button#onetrust-accept-btn-handler",
        "button:has-text('Accept all cookies')",
        "button:has-text('Accept all')",
        "button:has-text('Accept')",
        "text=Accept all cookies", "text=Accept all", "text=Accept",
    ):
        try:
            el = page.locator(sel).first
            if el and el.is_visible():
                el.click(timeout=1200)
                break
        except Exception:
            pass

def wait_for_result_links(page, max_tries: int = 600) -> bool:
    # Poll for /view/ links to appear (gives you a moment to complete sign-in if prompted).
    sel = "a[href*='/view/'], [routerlink^='/view/'], [ng-reflect-router-link*='/view/']"
    for _ in range(max_tries):
        try:
            if page.locator(sel).count() > 0:
                return True
            page.wait_for_timeout(500)
        except Exception:
            pass
    return False

def extract_ids_from_search(page) -> List[int]:
    ok = wait_for_result_links(page)
    if not ok:
        return []
    hrefs = page.eval_on_selector_all(
        "a[href*='/view/'], [routerlink^='/view/'], [ng-reflect-router-link*='/view/']",
        "els => els.map(el => el.getAttribute('href') || el.getAttribute('routerlink') || el.getAttribute('ng-reflect-router-link') || '')"
    )
    ids = []
    for h in hrefs:
        m = re.search(r'/view/(\d+)', h or '')
        if m:
            ids.append(int(m.group(1)))
    # de-dup preserving order
    seen = set(); out = []
    for i in ids:
        if i not in seen:
            seen.add(i); out.append(i)
    return out

def fetch_title_via_api(hold_id: int) -> str:
    url = f"{API_BASE}/holdings/{hold_id}"
    try:
        r = requests.get(url, timeout=20, headers={"Accept": "application/json"})
        r.raise_for_status()
        data = r.json()
        # Try a few common paths
        for path in (("Title",), ("title",), ("General","Title"), ("general","title")):
            cur = data; ok = True
            for k in path:
                if isinstance(cur, dict) and k in cur:
                    cur = cur[k]
                else:
                    ok = False; break
            if ok and isinstance(cur, (str,int,float)):
                return " ".join(str(cur).split())
        return ""
    except Exception:
        return ""

def run(query: str, out: str, headed: bool):
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not headed, args=["--disable-blink-features=AutomationControlled"])
        ctx = browser.new_context(ignore_https_errors=True, timezone_id="Europe/London")
        ctx.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
        page = ctx.new_page()

        goto_and_wait(page, data_search_url(query))
        accept_cookies(page)
        ids = extract_ids_from_search(page)

        titles = [fetch_title_via_api(i) for i in ids]

        browser.close()

    # Write Excel with clickable hyperlinks using openpyxl
    import openpyxl
    from openpyxl.styles import Font

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Results"

    headers = ["index", "Keyword", "MDR link", "Title"]
    ws.append(headers)

    rows_written = 0
    for idx, (hid, title) in enumerate(zip(ids, titles), start=1):
        mdr_url = f"{MDR_BASE}/view/{hid}"
        ws.append([idx, query, mdr_url, title])
        rows_written += 1

    # Make the MDR link column hyperlinks (Column C)
    link_font = Font(color="0000FF", underline="single")
    for row in ws.iter_rows(min_row=2, min_col=3, max_col=3):
        cell = row[0]
        url = cell.value
        if isinstance(url, str) and url.startswith("http"):
            cell.hyperlink = url
            cell.font = link_font

    wb.save(out)
    print(f"Found {rows_written} results")
    print(f"Saved Excel to {out}")

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--query", "-q", required=True)
    ap.add_argument("--out", "-o", default="mdr_links.xlsx")
    ap.add_argument("--headed", action="store_true")
    args = ap.parse_args()
    run(args.query, args.out, args.headed)

