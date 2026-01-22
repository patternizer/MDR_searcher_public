#!/usr/bin/env python3
# --------------------------------
# mdr-searcher-batch.py
#
# michael.taylor@cefas.gov.uk
# 20-Oct-2025
# --------------------------------

"""
Batch MDR scraper (Data Portal -> MDR links) with robust pagination, clean last-page exit,
and optional post-filtering on Title.

Outputs (per keyword and combined):
  - index
  - Keyword
  - MDR link (clickable)
  - Title
"""

import argparse
import re
from urllib.parse import quote
from typing import List, Tuple, Optional

import requests
from playwright.sync_api import sync_playwright

# Excel deps
import openpyxl
from openpyxl.styles import Font

MDR_BASE  = "https://mdr.cefas.co.uk"
DATA_BASE = "https://data.cefas.co.uk"
API_BASE  = "https://data-api.cefas.co.uk/api"

# -------------------- Page helpers --------------------

def data_search_url_page(query: str, page_num: int) -> str:
    # Data Portal generally supports /search/<page>/<query>
    return f"{DATA_BASE}/search/{page_num}/{quote(query)}"

def data_search_url_first(query: str) -> str:
    # Original working entry point
    return f"{DATA_BASE}/search/1/{quote(query)}"

def goto_and_wait(page, url: str):
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    # settle a bit for SPA render
    page.wait_for_timeout(800)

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

def wait_for_result_links(page, max_tries: int = 400) -> bool:
    """
    Poll until /view/ links exist (gives you time to complete MS sign-in in headed mode).
    Returns True once any link is present.
    """
    sel = "a[href*='/view/'], [routerlink^='/view/'], [ng-reflect-router-link*='/view/']"
    for _ in range(max_tries):
        try:
            if page.locator(sel).count() > 0:
                return True
            page.wait_for_timeout(300)
        except Exception:
            pass
    return False

def extract_ids_on_page(page) -> List[int]:
    ok = wait_for_result_links(page)
    if not ok:
        return []
    hrefs = page.eval_on_selector_all(
        "a[href*='/view/'], [routerlink^='/view/'], [ng-reflect-router-link*='/view/']",
        "els => els.map(el => el.getAttribute('href') || el.getAttribute('routerlink') || el.getAttribute('ng-reflect-router-link') || '')"
    )
    ids: List[int] = []
    for h in hrefs:
        m = re.search(r"/view/(\d+)", h or "")
        if m:
            ids.append(int(m.group(1)))
    # de-dup preserving order
    seen = set(); out = []
    for i in ids:
        if i not in seen:
            seen.add(i); out.append(i)
    return out

def click_next_ui(page, before_ids: List[int]) -> bool:
    """
    Click the UI 'Next' control if available & enabled.
    Returns True only if we detect a real page change (URL OR ID set changes).
    """
    next_selectors = [
        "a[aria-label='Next']",
        "button[aria-label='Next']",
        "a:has-text('Next')",
        "button:has-text('Next')",
        "[rel='next']",
        "li.next a",
        "text=Next ›",
        "text=›",
    ]

    before_url = page.url
    before_set = set(before_ids)

    for sel in next_selectors:
        try:
            loc = page.locator(sel).first
            if not loc or not loc.is_visible():
                continue

            # Disabled detection
            try:
                if (loc.get_attribute("aria-disabled") or "").lower() == "true":
                    continue
            except Exception:
                pass
            try:
                if loc.evaluate("el => !!el.disabled"):
                    continue
            except Exception:
                pass
            cls = (loc.get_attribute("class") or "").lower()
            if any(k in cls for k in ("disabled", "is-disabled")):
                continue

            # Attempt click
            loc.click(timeout=2000)

            # Wait up to ~5s for either URL OR IDs to change
            for _ in range(20):
                page.wait_for_timeout(250)
                after_url = page.url
                after_ids = extract_ids_on_page(page)
                if after_url != before_url:
                    return True
                if after_ids and set(after_ids) != before_set:
                    return True
            # No change → treat as last page
            return False
        except Exception:
            continue
    # No Next control found → last page
    return False

# -------------------- Data fetching --------------------

def fetch_title_via_api(hold_id: int) -> str:
    url = f"{API_BASE}/holdings/{hold_id}"
    try:
        r = requests.get(url, timeout=20, headers={"Accept": "application/json"})
        r.raise_for_status()
        data = r.json()
        # Try common locations for Title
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

# -------------------- Title post-filter helpers --------------------

BOOLEAN_WORDS = {"and", "or", "not"}

def _tokenize(s: str) -> List[str]:
    """Lowercase alnum tokens."""
    return re.findall(r"[A-Za-z0-9]+", s.lower())

def _extract_terms(query: str) -> List[str]:
    """
    Extract quoted phrases (kept intact) and remaining word tokens.
    Drops boolean words AND/OR/NOT.
    """
    q = query or ""
    phrases = re.findall(r'"([^"]+)"', q)
    remainder = re.sub(r'"[^"]+"', " ", q)
    tokens = [t for t in _tokenize(remainder) if t not in BOOLEAN_WORDS]
    # Keep phrases as-is (lowercased for matching)
    return [p.lower() for p in phrases] + tokens

def title_matches(title: str, query: str, mode: Optional[str]) -> bool:
    """
    mode in {None, 'phrase', 'any', 'all'}
    - None: no filtering
    - phrase: query substring must appear in title (case-insensitive)
    - any: any extracted term/phrase must appear in title
    - all: all extracted terms/phrases must appear in title
    """
    if not mode:
        return True
    t = (title or "").lower()
    if mode == "phrase":
        return (query or "").strip().lower() in t
    terms = _extract_terms(query)
    if not terms:
        return True  # nothing to filter on
    if mode == "any":
        return any(term in t for term in terms)
    if mode == "all":
        return all(term in t for term in terms)
    return True

# -------------------- Excel writing --------------------

def write_rows_to_excel(rows: List[Tuple[int, str, str, str]], out_path: str):
    """
    rows: list[(index, Keyword, MDR link, Title)]
    Writes sheet with clickable hyperlinks in 'MDR link' column.
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Results"
    headers = ["index", "Keyword", "MDR link", "Title"]
    ws.append(headers)

    for idx, keyword, url, title in rows:
        ws.append([idx, keyword, url, title])

    # Make MDR link (col C) clickable
    link_font = Font(color="0000FF", underline="single")
    for row in ws.iter_rows(min_row=2, min_col=3, max_col=3):
        cell = row[0]
        if isinstance(cell.value, str) and cell.value.startswith("http"):
            cell.hyperlink = cell.value
            cell.font = link_font

    wb.save(out_path)

# -------------------- Pagination strategies --------------------

def _normalize_max_pages(max_pages: int) -> int:
    """
    Interpret 0 (or negative) as 'unlimited' by using a very large ceiling.
    """
    return 999999 if max_pages is None or max_pages <= 0 else max_pages

def _page_signature(url: str, ids: List[int]) -> Tuple[str, Tuple[int, ...]]:
    return (url, tuple(sorted(ids)))

def collect_ids_ui_pagination(page, query: str, max_pages: int) -> List[int]:
    """
    Page 1 via the working route, then click 'Next' until last page.
    Strong last-page detection via URL/ID changes and page signatures.
    """
    goto_and_wait(page, data_search_url_first(query))
    accept_cookies(page)

    all_ids: List[int] = []
    prev_ids: List[int] = []
    seen_sigs = set()
    page_index = 1
    limit = _normalize_max_pages(max_pages)

    while page_index <= limit:
        ids = extract_ids_on_page(page)
        curr_sig = _page_signature(page.url, ids)

        # Stop if we've already seen this exact page (prevents loops)
        if curr_sig in seen_sigs:
            break
        seen_sigs.add(curr_sig)

        # If no IDs or same set as previous loop → we're done
        if not ids or set(ids) == set(prev_ids):
            break

        # Append new IDs
        for i in ids:
            if i not in all_ids:
                all_ids.append(i)

        # Prepare for next
        prev_ids = ids[:]

        # Try to advance; if not possible, we've hit the last page
        moved = click_next_ui(page, before_ids=ids)
        if not moved:
            break

        page_index += 1

    return all_ids

def collect_ids_url_pagination(page, query: str, max_pages: int) -> List[int]:
    """
    Load /search/<page>/<query> pages in sequence.
    If a requested page redirects back to a previous (e.g. last) page, stop immediately.
    Also stop on repeated signatures or no-IDs.
    """
    all_ids: List[int] = []
    prev_ids: List[int] = []
    limit = _normalize_max_pages(max_pages)
    seen_sigs = set()

    # Page 1 first (works with login flow reliably)
    goto_and_wait(page, data_search_url_page(query, 1))
    accept_cookies(page)

    for pno in range(1, limit + 1):
        expected_url = data_search_url_page(query, pno)
        # Navigate only if not already on this page
        if page.url != expected_url:
            goto_and_wait(page, expected_url)
            accept_cookies(page)

        # If site refuses the page (e.g., /13) and redirects back to prior (e.g., /12), we’ll see that here
        actual_url = page.url
        ids = extract_ids_on_page(page)
        curr_sig = _page_signature(actual_url, ids)

        # If we've already seen this signature, or no IDs at all, stop
        if curr_sig in seen_sigs or not ids:
            break
        seen_sigs.add(curr_sig)

        # If no progress compared to previous page's IDs, stop
        if set(ids) == set(prev_ids):
            break

        # Collect
        for i in ids:
            if i not in all_ids:
                all_ids.append(i)
        prev_ids = ids[:]

        # Prepare to try next page number on next loop iteration
        # (If next page doesn't exist, the next loop will redirect back and we'll break.)
        # Loop continues…

    return all_ids

# -------------------- Batch run --------------------

def safe_slug(s: str) -> str:
    s = s.strip().lower()
    s = re.sub(r"\s+", "-", s)
    s = re.sub(r"[^a-z0-9\-]+", "", s)
    return s or "query"

def run_single_query(page, query: str, max_pages: int, paginate_method: str, title_match: Optional[str]) -> List[Tuple[int, str, str, str]]:
    if paginate_method == "url":
        ids = collect_ids_url_pagination(page, query, max_pages=max_pages)
    else:
        ids = collect_ids_ui_pagination(page, query, max_pages=max_pages)

    # Fetch titles, then apply post-filter, then reindex for this keyword
    tmp_rows: List[Tuple[str, str]] = []  # (url, title)
    for hid in ids:
        url = f"{MDR_BASE}/view/{hid}"
        title = fetch_title_via_api(hid)
        tmp_rows.append((url, title))

    filtered: List[Tuple[int, str, str, str]] = []
    idx = 1
    for url, title in tmp_rows:
        if title_matches(title, query, title_match):
            filtered.append((idx, query, url, title))
            idx += 1
    return filtered

def run_batch(queries: List[str],
              out_dir: str,
              combined_out: str,
              headed: bool,
              dedupe_links: bool,
              max_pages: int,
              paginate_method: str,
              title_match: Optional[str]):
    """
    Single browser context so your MS login persists across all queries/pages.
    """
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not headed, args=["--disable-blink-features=AutomationControlled"])
        ctx = browser.new_context(ignore_https_errors=True, timezone_id="Europe/London")
        # Hide automation hint
        ctx.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
        page = ctx.new_page()

        all_rows: List[Tuple[int, str, str, str]] = []

        for q in queries:
            q_rows = []
            try:
                q_rows = run_single_query(page, q, max_pages=max_pages, paginate_method=paginate_method, title_match=title_match)
            finally:
                # Always write per-keyword output even if something hiccups
                fname = f"{out_dir.rstrip('/').rstrip('\\\\')}/{safe_slug(q)}.xlsx"
                write_rows_to_excel(q_rows, fname)
                # accumulate for combined (reindex later)
                all_rows.extend([(0, kw, url, title) for (_, kw, url, title) in q_rows])

        browser.close()

    # Optional de-duplication by MDR link
    if dedupe_links:
        seen = set()
        deduped = []
        for (_, kw, url, title) in all_rows:
            if url in seen:
                continue
            seen.add(url)
            deduped.append((len(deduped)+1, kw, url, title))
        all_rows = deduped
    else:
        # Reindex sequentially for combined
        all_rows = [(i, kw, url, title) for i, (_, kw, url, title) in enumerate(all_rows, start=1)]

    write_rows_to_excel(all_rows, combined_out)

# -------------------- CLI --------------------

def read_queries_file(path: str) -> List[str]:
    with open(path, "r", encoding="utf-8") as f:
        lines = [ln.strip() for ln in f.readlines()]
    return [ln for ln in lines if ln]

def main():
    ap = argparse.ArgumentParser(description="Batch MDR scraper with robust pagination, clickable links, and optional Title post-filter.")
    ap.add_argument("--query", "-q", action="append", help="Keyword phrase. Can be repeated, or use --queries-file.")
    ap.add_argument("--queries-file", help="Path to a text file with one keyword phrase per line.")
    ap.add_argument("--out-dir", default=".", help="Folder for per-keyword spreadsheets (default: current folder).")
    ap.add_argument("--combined-out", default="mdr_links_combined.xlsx", help="Filename for concatenated results.")
    ap.add_argument("--headed", action="store_true", help="Show the browser so you can complete Microsoft sign-in.")
    ap.add_argument("--dedupe-links", action="store_true", help="Remove duplicate MDR links in the combined workbook.")
    ap.add_argument("--max-pages", type=int, default=50, help="Max pages per query. Use 0 for unlimited (stop at real last page).")
    ap.add_argument("--paginate-method", choices=["ui","url"], default="url",
                    help="Pagination strategy: 'ui' clicks Next or 'url' loads /search/<page>/<query> directly (default).")
    ap.add_argument("--title-match", choices=["phrase", "any", "all"], default=None,
                    help="Post-filter: keep rows where Title matches the query by phrase/any/all. Default: no filtering.")
    args = ap.parse_args()

    queries: List[str] = []
    if args.query:
        queries.extend(args.query)
    if args.queries_file:
        queries.extend(read_queries_file(args.queries_file))
    queries = [q for q in (queries or []) if q.strip()]
    if not queries:
        raise SystemExit("Please provide --query (can repeat) or --queries-file with one phrase per line.")

    run_batch(
        queries=queries,
        out_dir=args.out_dir,
        combined_out=args.combined_out,
        headed=args.headed,
        dedupe_links=args.dedupe_links,
        max_pages=args.max_pages,
        paginate_method=args.paginate_method,
        title_match=args.title_match,
    )
    print(f"Done. Wrote per-keyword files to {args.out_dir} and combined workbook to {args.combined_out}")

if __name__ == "__main__":
    main()

