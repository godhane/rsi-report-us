#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RSI Report (US edition) data generation script

- Screens US stocks with the TradingView scanner (daily RSI(14) <= 25)
  Filters: type=stock, exchange in NASDAQ/NYSE/AMEX (OTC excluded),
  market cap >= $100M, price >= $1. Sorted by RSI ascending, max 100 stocks.
- Fetches daily/weekly price history from the Yahoo Finance chart API
- Judges risk badges / chart-shape badges with deterministic rules
  (risk badges use financial metrics only; no exchange delisting watchlist)
- Accumulates daily screening results in data/history.json and computes
  the "rebounds" section (2-week tracking from each stock's bottom)

Standard library only (urllib). Proxy env vars (http_proxy/https_proxy) are
picked up by urllib automatically, so this runs as-is locally and on
GitHub Actions.
"""
import html
import json
import os
import re
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
HISTORY_PATH = os.path.join(DATA_DIR, "history.json")
OUT_PATH = os.path.join(DATA_DIR, "data.json")
INDEX_PATH = os.path.join(ROOT, "index.html")
SITEMAP_PATH = os.path.join(ROOT, "sitemap.xml")
SITE_URL = "https://godhane.github.io/rsi-report-us/"
REPORT_DIR = os.path.join(ROOT, "report")
ARCHIVES_PATH = os.path.join(DATA_DIR, "archives.json")

# Google Analytics 4 measurement ID (e.g. "G-XXXXXXXXXX"). Empty = GA disabled.
# Put an ID here and re-run to embed the tag on every page.
GA_ID = "G-5KGK21FG8X"


def ga_snippet():
    """Return the gtag.js snippet if GA_ID is set, otherwise an empty string."""
    if not GA_ID:
        return ""
    return (
        f'<script async src="https://www.googletagmanager.com/gtag/js?id={GA_ID}"></script>\n'
        "<script>\n"
        "window.dataLayer = window.dataLayer || [];\n"
        "function gtag(){dataLayer.push(arguments);}\n"
        "gtag('js', new Date());\n"
        f"gtag('config', '{GA_ID}');\n"
        "</script>"
    )


ET = ZoneInfo("America/New_York")
UA = {"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"}

TV_COLUMNS = [
    "name", "description", "close", "change", "RSI", "volume",
    "market_cap_basic", "debt_to_equity", "current_ratio",
    "net_income_ttm", "earnings_per_share_diluted_ttm", "return_on_equity",
    "exchange",
]


def http_json(url, payload=None, timeout=25):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_screen():
    payload = {
        "filter": [
            {"left": "RSI", "operation": "less", "right": 25.001},
            {"left": "type", "operation": "equal", "right": "stock"},
            {"left": "exchange", "operation": "in_range",
             "right": ["NASDAQ", "NYSE", "AMEX"]},
            {"left": "market_cap_basic", "operation": "egreater", "right": 100_000_000},
            {"left": "close", "operation": "egreater", "right": 1},
        ],
        "options": {"lang": "en"},
        "markets": ["america"],
        "symbols": {"query": {"types": []}, "tickers": []},
        "columns": TV_COLUMNS,
        "sort": {"sortBy": "RSI", "sortOrder": "asc"},
        "range": [0, 100],
    }
    res = http_json("https://scanner.tradingview.com/america/scan", payload)
    stocks = []
    for row in res.get("data", []):
        d = dict(zip(TV_COLUMNS, row["d"]))
        # Fall back to the "EXCHANGE:TICKER" symbol field if needed
        if not d.get("exchange") and ":" in row.get("s", ""):
            d["exchange"] = row["s"].split(":", 1)[0]
        stocks.append(d)
    return stocks


def yahoo_symbol(ticker):
    """Yahoo Finance uses a hyphen where TradingView uses a dot (BRK.B -> BRK-B)."""
    return ticker.replace(".", "-").replace("/", "-")


def fetch_history(code, rng, interval):
    """Yahoo Finance chart API -> [(date_iso, close, volume), ...] (oldest first)"""
    sym = yahoo_symbol(code)
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range={rng}&interval={interval}"
    try:
        res = http_json(url)
        result = (res.get("chart") or {}).get("result") or []
        if not result:
            return []
        r0 = result[0]
        ts = r0.get("timestamp") or []
        quote = ((r0.get("indicators") or {}).get("quote") or [{}])[0]
        closes = quote.get("close") or []
        volumes = quote.get("volume") or [None] * len(closes)
        out = []
        for t, c, v in zip(ts, closes, volumes):
            if c is None:
                continue
            d = datetime.fromtimestamp(t, ET).date().isoformat()
            out.append((d, round(float(c), 2), v))
        return out
    except Exception as e:
        print(f"  [warn] Yahoo fetch failed {code} {interval}: {e}", file=sys.stderr)
        return []


# ---------------------------------------------------------------------------
# Risk assessment (rule-based, financial metrics only)
# Labels: Survival risk / Weak earnings / Financial caution / No major red flags
# Note: unlike the Japanese edition, no exchange delisting/supervision
# watchlist is applied. See about.html for the honest limitation note.
# ---------------------------------------------------------------------------
def fmt_usd(v):
    if abs(v) >= 1e9:
        return f"${v / 1e9:.2f}B"
    return f"${v / 1e6:.0f}M"


def judge_risk(s):
    ni, roe, de = s.get("net_income_ttm"), s.get("return_on_equity"), s.get("debt_to_equity")
    eps, cr, mcap = s.get("earnings_per_share_diluted_ttm"), s.get("current_ratio"), s.get("market_cap_basic")
    facts = []
    if ni is not None:
        facts.append(f"net income (TTM) {fmt_usd(ni)}")
    if roe is not None:
        facts.append(f"ROE {roe:.1f}%")
    if de is not None:
        facts.append(f"debt/equity {de:.1f}x")
    if mcap is not None:
        facts.append(f"market cap ~{fmt_usd(mcap)}")

    # Extreme financial deterioration (heavy losses + deeply negative ROE +
    # high leverage) is treated as a survival-risk case
    if ni is not None and ni < 0 and roe is not None and roe <= -70 and de is not None and de >= 3:
        return {"level": "delist", "label": "Survival risk",
                "basis": "Heavy losses combined with deeply negative ROE and high leverage. Financials: " + ", ".join(facts) + "."}
    if ni is not None and ni < 0 and ((roe is not None and roe <= -30) or (de is not None and de >= 3) or (eps is not None and eps <= -2.0)):
        return {"level": "bad", "label": "Weak earnings",
                "basis": "Loss-making with deteriorating financial metrics. Financials: " + ", ".join(facts) + "."}
    if (ni is not None and ni < 0) or (de is not None and de >= 3) or (cr is not None and cr < 1.0) or (mcap is not None and mcap < 3e8):
        reasons = []
        if ni is not None and ni < 0:
            reasons.append("negative net income")
        if de is not None and de >= 3:
            reasons.append("high debt/equity")
        if cr is not None and cr < 1.0:
            reasons.append("current ratio below 1.0")
        if mcap is not None and mcap < 3e8:
            reasons.append("small market cap")
        return {"level": "caution", "label": "Financial caution",
                "basis": "; ".join(reasons) + ". Financials: " + ", ".join(facts) + "."}
    return {"level": "ok", "label": "No major red flags",
            "basis": "No major red flags detected in this screening. Financials: " + ", ".join(facts) + "."}


# ---------------------------------------------------------------------------
# Chart-shape assessment (deterministic, from daily closes)
# ---------------------------------------------------------------------------
def judge_shape(daily):
    closes = [c for _, c, _ in daily]
    if len(closes) < 21:
        return None
    last = closes[-1]
    ch5 = (last / closes[-6] - 1) * 100
    ch20 = (last / closes[-21] - 1) * 100
    low20 = min(closes[-20:])
    rebound = (last / low20 - 1) * 100 if low20 else 0.0
    if ch5 <= -8:
        label = "Sharp drop"
    elif rebound >= 5 and ch5 > 0 and ch20 < 5:
        label = "Bottoming rebound"
    elif ch20 >= 3:
        label = "Recovering"
    elif abs(ch5) <= 2 and ch20 <= -5:
        label = "Stabilizing"
    elif abs(ch20) <= 3 and abs(ch5) <= 3:
        label = "Sideways"
    else:
        label = "Downtrend"
    return {"label": label, "change5": round(ch5, 1), "change20": round(ch20, 1),
            "rebound_from_low": round(rebound, 1)}


def band_of(rsi):
    if rsi <= 10:
        return "<=10"
    if rsi <= 15:
        return "10-15"
    if rsi <= 20:
        return "15-20"
    return "20-25"


# ---------------------------------------------------------------------------
# Rebounds after appearing (2-week tracking based on history.json)
# ---------------------------------------------------------------------------
def load_history():
    if os.path.exists(HISTORY_PATH):
        with open(HISTORY_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {"entries": []}


def compute_rebounds(history, daily_by_code, today):
    by_code = {}
    for e in history["entries"]:
        by_code.setdefault(e["code"], []).append(e)
    tracks = []
    for code, entries in by_code.items():
        entries.sort(key=lambda x: x["date"])
        bottom_e = min(entries, key=lambda x: x["close"])
        bottom_date = date.fromisoformat(bottom_e["date"])
        bottom = bottom_e["close"]
        window_end = bottom_date + timedelta(days=14)
        series = [(date.fromisoformat(d), c) for d, c, _ in daily_by_code.get(code, [])]
        window = [(d, c) for d, c in series if bottom_date <= d <= window_end]
        if not window or bottom <= 0:
            continue
        peak = max(c for _, c in window)
        max_rise = (peak / bottom - 1) * 100
        if max_rise < 5:
            continue
        latest_d, latest_c = window[-1]
        elapsed = min((today - bottom_date).days, 14)
        tracks.append({
            "code": code, "name": bottom_e["name"],
            "bottom_date": bottom_e["date"], "bottom_close": bottom,
            "bottom_rsi": bottom_e.get("rsi"),
            "peak_close": peak, "max_rise_pct": round(max_rise, 1),
            "latest_close": latest_c, "latest_date": latest_d.isoformat(),
            "latest_change_pct": round((latest_c / bottom - 1) * 100, 1),
            "days_recorded": len(window),
            "progress_pct": round(elapsed / 14 * 100),
            "status": "Complete" if today > window_end else "Tracking",
            "spark": [c for _, c in window],
        })
    tracks.sort(key=lambda x: -x["max_rise_pct"])
    return tracks, len(by_code)


def attach_rebound_series(rebounds, stocks):
    """Attach daily/weekly price history (series) to rebound stocks.

    Only stocks listed in `rebounds` are targeted (not every tracked stock).
    Stocks in today's screening reuse their already-fetched series; others
    are fetched from Yahoo Finance. Stocks whose history cannot be retrieved
    get no series, and the frontend shows a "no data" message instead.
    Format matches the main list: daily=[date, close, volume] / weekly=[date, close].
    """
    by_code = {st["code"]: st for st in stocks}
    for r in rebounds:
        code = r["code"]
        st = by_code.get(code)
        if st and st.get("daily"):
            r["daily"] = st["daily"]
            r["weekly"] = st.get("weekly") or []
            continue
        daily_full = fetch_history(code, "1y", "1d")
        time.sleep(0.1)
        weekly_full = fetch_history(code, "2y", "1wk")
        time.sleep(0.1)
        if len(daily_full) > 1:
            r["daily"] = [[d, c, v] for d, c, v in daily_full[-130:]]
            r["weekly"] = [[d, c] for d, c, _ in weekly_full[-104:]]
            print(f"  rebound {code} {r['name']}: daily={len(r['daily'])} weekly={len(r['weekly'])}")
        else:
            print(f"  [warn] could not fetch price history for rebound {code} {r['name']}", file=sys.stderr)


# ---------------------------------------------------------------------------
# SEO: sitemap.xml generation and a static snapshot embedded in index.html
# (so search/AI crawlers that do not run JS can still read the stock list)
# ---------------------------------------------------------------------------
BAND_TITLES = [("<=10", "Stocks with RSI ≤ 10"), ("10-15", "Stocks with RSI 10–15"),
               ("15-20", "Stocks with RSI 15–20"), ("20-25", "Stocks with RSI 20–25")]
SNAPSHOT_START = "<!-- SEO_SNAPSHOT_START -->"
SNAPSHOT_END = "<!-- SEO_SNAPSHOT_END -->"
SUMMARY_START = "<!-- SUMMARY_START -->"
SUMMARY_END = "<!-- SUMMARY_END -->"


def write_sitemap(report_date):
    rows = [
        (SITE_URL, report_date, "daily", "1.0"),
        (SITE_URL + "about.html", report_date, "monthly", "0.6"),
        (SITE_URL + "report/", report_date, "daily", "0.7"),
    ]
    for entry in load_archives():
        d = entry["date"]
        rows.append((SITE_URL + f"report/{d}.html", d, "monthly", "0.5"))
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for loc, lastmod, freq, prio in rows:
        lines.append("  <url>")
        lines.append(f"    <loc>{loc}</loc>")
        lines.append(f"    <lastmod>{lastmod}</lastmod>")
        lines.append(f"    <changefreq>{freq}</changefreq>")
        lines.append(f"    <priority>{prio}</priority>")
        lines.append("  </url>")
    lines.append("</urlset>")
    with open(SITEMAP_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"  sitemap.xml generated (lastmod={report_date})")


def _stocks(n):
    return f"{n} stock" if n == 1 else f"{n} stocks"


def _fmt_num(v, digits=0):
    if v is None:
        return "-"
    return f"{v:,.{digits}f}"


def _band_tables_html(stocks):
    """Per-band stock tables (HTML fragments), shared by the SEO snapshot
    and the archive pages."""
    by_band = {k: [] for k, _ in BAND_TITLES}
    for st in stocks:
        by_band.setdefault(st["band"], []).append(st)
    parts = []
    for key, title in BAND_TITLES:
        rows = by_band.get(key, [])
        if not rows:
            continue
        parts.append(f"<h3>{html.escape(title)} ({len(rows)} stock{'s' if len(rows) != 1 else ''})</h3>")
        parts.append("<table><thead><tr>"
                     "<th>Ticker</th><th>Company</th><th class=\"num\">RSI</th>"
                     "<th class=\"num\">Close (USD)</th><th class=\"num\">Change (%)</th>"
                     "<th class=\"num\">Volume</th><th>Risk</th><th>Shape</th>"
                     "</tr></thead><tbody>")
        for st in rows:
            chg = st.get("change")
            chg_str = f"{chg:+.2f}" if chg is not None else "-"
            risk_label = (st.get("risk") or {}).get("label") or "-"
            shape_label = (st.get("shape") or {}).get("label") or "No data"
            parts.append(
                "<tr>"
                f"<td>{html.escape(str(st['code']))}</td>"
                f"<td>{html.escape(str(st['name']))}</td>"
                f"<td class=\"num\">{_fmt_num(st.get('rsi'), 1)}</td>"
                f"<td class=\"num\">{_fmt_num(st.get('close'), 2)}</td>"
                f"<td class=\"num\">{chg_str}</td>"
                f"<td class=\"num\">{_fmt_num(st.get('volume'))}</td>"
                f"<td>{html.escape(risk_label)}</td>"
                f"<td>{html.escape(shape_label)}</td>"
                "</tr>")
        parts.append("</tbody></table>")
    return parts


def _previous_report_codes(report_date, history):
    """Return the previous trading day's final report tickers.

    history.json accumulates stocks across same-day re-runs, so the final
    list is taken from archives.json codes first, then the daily archive
    HTML. history.json entries are only a fallback.
    """
    archives = [e for e in load_archives() if e.get("date") and e["date"] < report_date]
    previous_date = None
    if archives:
        previous = max(archives, key=lambda e: e["date"])
        previous_date = previous["date"]
        codes = previous.get("codes")
        if isinstance(codes, list) and codes:
            return previous_date, {str(code) for code in codes}
        archive_path = os.path.join(REPORT_DIR, f"{previous_date}.html")
        if os.path.exists(archive_path):
            with open(archive_path, encoding="utf-8") as f:
                codes = re.findall(r"<tr><td>([^<]+)</td>", f.read())
            if codes:
                return previous_date, set(codes)

    entries = (history or {}).get("entries", [])
    previous_dates = sorted({e.get("date") for e in entries if e.get("date") and e["date"] < report_date})
    if not previous_dates:
        return None, set()
    previous_date = previous_date or previous_dates[-1]
    return previous_date, {e["code"] for e in entries if e.get("date") == previous_date}


def build_daily_summary(stocks, report_date, history):
    """One-paragraph summary of today's result, written for search/AI citation."""
    en_date = _en_date(report_date)
    if not stocks:
        return f"As of {en_date}, no US stocks have an RSI(14) of 25 or below."

    sentences = [f"As of {en_date}, {_stocks(len(stocks))} have an RSI(14) of 25 or below."]

    rsi_values = [st["rsi"] for st in stocks if st.get("rsi") is not None]
    if rsi_values:
        lowest = min(rsi_values)
        lowest_stocks = [st for st in stocks if st.get("rsi") == lowest]
        tickers = [str(st["code"]) for st in lowest_stocks]
        if len(tickers) == 1:
            sentences.append(f"The lowest RSI is {tickers[0]} ({lowest:.1f}).")
        else:
            joined = ", ".join(tickers[:-1]) + f" and {tickers[-1]}"
            sentences.append(f"The lowest RSI is shared by {joined} ({lowest:.1f} each).")

    le10_count = sum(1 for st in stocks if st.get("band") == "<=10")
    le20_count = sum(1 for st in stocks if st.get("rsi") is not None and st["rsi"] <= 20)
    sentences.append(
        f"{_stocks(le10_count)} {'is' if le10_count == 1 else 'are'} at RSI 10 or below, "
        f"and {_stocks(le20_count)} {'is' if le20_count == 1 else 'are'} deeply oversold at RSI 20 or below."
    )

    previous_date, previous_codes = _previous_report_codes(report_date, history)
    if previous_date and previous_codes:
        current_codes = {st["code"] for st in stocks}
        diff = len(current_codes) - len(previous_codes)
        previous_label = _en_date(previous_date)
        if diff > 0:
            comparison = f"That is {diff} more than the previous trading day ({previous_label})"
        elif diff < 0:
            comparison = f"That is {abs(diff)} fewer than the previous trading day ({previous_label})"
        else:
            comparison = f"That matches the previous trading day ({previous_label})"

        new_stocks = [st for st in stocks if st["code"] not in previous_codes]
        if new_stocks:
            shown = [str(st["code"]) for st in new_stocks[:5]]
            names = ", ".join(shown)
            if len(new_stocks) > len(shown):
                names += f" and {len(new_stocks) - len(shown)} others"
            sentences.append(f"{comparison}, with new additions including {names}.")
        else:
            sentences.append(f"{comparison}, with no new additions.")

    return " ".join(sentences)


def update_daily_summary(summary_text):
    """Embed the summary where it is visible in the normal (JS) view, idempotently."""
    if not os.path.exists(INDEX_PATH):
        print("  [warn] index.html not found; skipping daily summary", file=sys.stderr)
        return
    with open(INDEX_PATH, encoding="utf-8") as f:
        page = f.read()
    if SUMMARY_START not in page or SUMMARY_END not in page:
        print("  [warn] daily summary markers not found; skipping", file=sys.stderr)
        return

    section = (
        '<section class="daily-summary">\n'
        "    <h2>Today's summary</h2>\n"
        f"    <p>{html.escape(summary_text)}</p>\n"
        "  </section>"
    )
    head, rest = page.split(SUMMARY_START, 1)
    _, tail = rest.split(SUMMARY_END, 1)
    new_page = head + SUMMARY_START + "\n  " + section + "\n  " + SUMMARY_END + tail
    with open(INDEX_PATH, "w", encoding="utf-8") as f:
        f.write(new_page)
    print("  daily summary embedded into index.html")


def update_seo_snapshot(stocks, report_date, generated_at, summary_text=""):
    if not os.path.exists(INDEX_PATH):
        print("  [warn] index.html not found; skipping snapshot", file=sys.stderr)
        return
    with open(INDEX_PATH, encoding="utf-8") as f:
        page = f.read()
    if SNAPSHOT_START not in page or SNAPSHOT_END not in page:
        print("  [warn] snapshot markers not found; skipping", file=sys.stderr)
        return

    by_band = {k: [] for k, _ in BAND_TITLES}
    for st in stocks:
        by_band.setdefault(st["band"], []).append(st)
    summary = " / ".join(f"{title}: {_stocks(len(by_band.get(key, [])))}" for key, title in BAND_TITLES)

    parts = ['<section class="seo-snapshot">']
    parts.append(f"<h2>Report for {report_date} (RSI ≤25, {len(stocks)} stocks)</h2>")
    if summary_text:
        parts.append(f"<p>{html.escape(summary_text)}</p>")
    gen_str = generated_at.replace("T", " ")[:16]
    parts.append(f"<p>Generated: {gen_str} (ET). {html.escape(summary)}. "
                 "Risk badges are rule-based assessments from financial metrics only; "
                 "shape badges are computed mechanically from daily closes.</p>")
    parts.extend(_band_tables_html(stocks))
    parts.append("</section>")
    snapshot = "\n    ".join(parts)

    head, rest = page.split(SNAPSHOT_START, 1)
    _, tail = rest.split(SNAPSHOT_END, 1)
    new_page = head + SNAPSHOT_START + "\n    " + snapshot + "\n    " + SNAPSHOT_END + tail
    with open(INDEX_PATH, "w", encoding="utf-8") as f:
        f.write(new_page)
    print(f"  SEO snapshot embedded into index.html ({len(stocks)} stocks)")


# ---------------------------------------------------------------------------
# Daily archive pages (report/<date>.html and report/index.html)
# Past reports accumulate as static pages, widening the surface that
# search/AI crawlers can index.
# ---------------------------------------------------------------------------
def _en_date(iso):
    d = date.fromisoformat(iso)
    return d.strftime("%B %-d, %Y")


def _page_head(title, description, canonical):
    """Shared <head> for archive pages. ga_snippet() outputs nothing when unset."""
    ga = ga_snippet()
    ga_block = ga + "\n" if ga else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<meta name="description" content="{html.escape(description)}">
<link rel="canonical" href="{canonical}">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Noto+Sans:wght@400;500;700;900&family=Noto+Sans+Mono:wght@400;600;700&display=swap" rel="stylesheet">
<link rel="stylesheet" href="../styles.css">
{ga_block}</head>"""


def write_archive_page(report_date, stocks):
    os.makedirs(REPORT_DIR, exist_ok=True)
    en = _en_date(report_date)
    title = f"RSI Report for {en} | US stocks with RSI(14) at or below 25"
    desc = (f"RSI Report for {en}. {len(stocks)} US stocks whose daily RSI(14) was at or below 25, "
            "with risk badges and chart-shape badges. Archive page.")
    canonical = SITE_URL + f"report/{report_date}.html"

    by_band = {k: [] for k, _ in BAND_TITLES}
    for st in stocks:
        by_band.setdefault(st["band"], []).append(st)
    summary = " / ".join(f"{t}: {_stocks(len(by_band.get(k, [])))}" for k, t in BAND_TITLES)

    parts = [_page_head(title, desc, canonical)]
    parts.append("<body>")
    parts.append('<header class="site-header">')
    parts.append("  <h1>RSI Report</h1>")
    parts.append(f'  <p class="sub">Report for {en} (archive)</p>')
    parts.append("</header>")
    parts.append("<main>")
    parts.append('<section class="seo-snapshot">')
    parts.append(f"<h2>Report for {en} (RSI ≤25, {len(stocks)} stocks)</h2>")
    parts.append(f"<p>This page is the archive of the {en} report. {html.escape(summary)}. "
                 "Risk badges are rule-based assessments from financial metrics only; "
                 "shape badges are computed mechanically from daily closes. "
                 "See the <a href=\"../\">top page</a> for the latest report.</p>")
    parts.extend(_band_tables_html(stocks))
    parts.append("</section>")
    parts.append('<p class="note"><a href="../">Top page (latest report)</a> / '
                 '<a href="index.html">Archive index</a></p>')
    parts.append("</main>")
    parts.append("</body>")
    parts.append("</html>")
    path = os.path.join(REPORT_DIR, f"{report_date}.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(parts) + "\n")
    print(f"  report/{report_date}.html generated ({len(stocks)} stocks)")


def load_archives():
    if os.path.exists(ARCHIVES_PATH):
        with open(ARCHIVES_PATH, encoding="utf-8") as f:
            return json.load(f)
    return []


def update_archives(report_date, count, codes=None):
    """Add/update today's entry in archives.json, keeping newest first.

    The ticker list is stored as the canonical record of the day's final
    report, used for previous-day comparisons in the daily summary.
    """
    archives = [e for e in load_archives() if e.get("date") != report_date]
    entry = {"date": report_date, "count": count}
    if codes is not None:
        entry["codes"] = codes
    archives.append(entry)
    archives.sort(key=lambda x: x["date"], reverse=True)
    with open(ARCHIVES_PATH, "w", encoding="utf-8") as f:
        json.dump(archives, f, ensure_ascii=False, indent=1)
    print(f"  archives.json updated ({len(archives)} days total)")
    return archives


def update_archive_index():
    archives = load_archives()
    title = "RSI Report Archive | Past daily reports"
    desc = ("Daily archive of RSI Report. US stocks whose daily RSI(14) was at or below 25, "
            "published as static pages day by day.")
    canonical = SITE_URL + "report/"
    parts = [_page_head(title, desc, canonical)]
    parts.append("<body>")
    parts.append('<header class="site-header">')
    parts.append("  <h1>RSI Report</h1>")
    parts.append('  <p class="sub">Past reports (daily archive)</p>')
    parts.append("</header>")
    parts.append("<main>")
    parts.append('<section class="article">')
    parts.append("<h2>Archive</h2>")
    parts.append("<p>Pick a date to see that day's list of US stocks with RSI(14) at or below 25. "
                 "See the <a href=\"../\">top page</a> for the latest report.</p>")
    parts.append("<ul>")
    for e in archives:
        parts.append(f'<li><a href="{e["date"]}.html">Report for {_en_date(e["date"])}</a>'
                     f' ({e["count"]} stocks)</li>')
    parts.append("</ul>")
    parts.append("</section>")
    parts.append('<p class="note"><a href="../">Top page (latest report)</a></p>')
    parts.append("</main>")
    parts.append("</body>")
    parts.append("</html>")
    os.makedirs(REPORT_DIR, exist_ok=True)
    path = os.path.join(REPORT_DIR, "index.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(parts) + "\n")
    print(f"  report/index.html generated ({len(archives)} days)")


def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    print("Fetching screening results...")
    screened = fetch_screen()
    print(f"  RSI<=25: {len(screened)} stocks")

    stocks, daily_by_code = [], {}
    latest_dates = []
    for s in screened:
        code = s["name"]
        daily_full = fetch_history(code, "1y", "1d")
        time.sleep(0.1)
        weekly_full = fetch_history(code, "2y", "1wk")
        time.sleep(0.1)
        daily = daily_full[-130:]
        weekly = weekly_full[-104:]
        daily_by_code[code] = daily_full
        if daily_full:
            latest_dates.append(daily_full[-1][0])
        name = s.get("description") or code
        stocks.append({
            "code": code, "name": name, "exchange": s.get("exchange"),
            "close": s.get("close"), "change": round(s["change"], 2) if s.get("change") is not None else None,
            "rsi": round(s["RSI"], 1) if s.get("RSI") is not None else None,
            "volume": s.get("volume"), "market_cap": s.get("market_cap_basic"),
            "band": band_of(s["RSI"]) if s.get("RSI") is not None else "20-25",
            "risk": judge_risk(s),
            "shape": judge_shape(daily_full),
            "daily": [[d, c, v] for d, c, v in daily],
            "weekly": [[d, c] for d, c, _ in weekly],
        })
        print(f"  {code} {name}: daily={len(daily)} weekly={len(weekly)} shape={(stocks[-1]['shape'] or {}).get('label')}")

    report_date = max(latest_dates) if latest_dates else datetime.now(ET).date().isoformat()
    today = date.fromisoformat(report_date)

    # Append today's results to history.json (no duplicate code+date)
    history = load_history()
    seen = {(e["code"], e["date"]) for e in history["entries"]}
    for st in stocks:
        key = (st["code"], report_date)
        if key not in seen and st["close"] is not None:
            history["entries"].append({
                "code": st["code"], "name": st["name"], "date": report_date,
                "close": st["close"], "rsi": st["rsi"],
            })
            seen.add(key)
    history["entries"].sort(key=lambda x: (x["date"], x["code"]))
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=1)

    rebounds, tracking_count = compute_rebounds(history, daily_by_code, today)
    attach_rebound_series(rebounds, stocks)

    summary_text = build_daily_summary(stocks, report_date, history)

    out = {
        "generated_at": datetime.now(ET).isoformat(timespec="seconds"),
        "report_date": report_date,
        "count": len(stocks),
        "summary": summary_text,
        "stocks": stocks,
        "rebounds": rebounds,
        "tracking_count": tracking_count,
    }
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    write_archive_page(report_date, stocks)
    update_archives(report_date, len(stocks), [st["code"] for st in stocks])
    update_archive_index()
    write_sitemap(report_date)
    update_daily_summary(summary_text)
    update_seo_snapshot(stocks, report_date, out["generated_at"], summary_text)
    print(f"Done: data.json ({len(stocks)} stocks, {len(rebounds)} rebounds, tracking {tracking_count}, report_date={report_date})")


if __name__ == "__main__":
    main()
