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
- Aggregates the tracking records into stats.html ("What happens after
  RSI falls below 25?"): rebound rates overall and by RSI band / risk
  badge / chart-shape badge, from completed 2-week tracks only
- Marks each stock with rankedIn (the first date of its current unbroken
  run in the daily reports), daysListed (length of that run in report
  days) and isNew (ranked in today), shown as a small line under the
  stock name: "Ranked in Dec 4 · Day 4", or "New today" for new entries
- Attaches a short company profile to each stock for the detail panel:
  a one-sentence summary from English Wikipedia (strict title match
  against the company name), falling back to an industry/sector line
  from the scanner when Wikipedia has no matching company article.
  Profiles are cached in data/profiles.json so each company is fetched
  only once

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
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "data")
HISTORY_PATH = os.path.join(DATA_DIR, "history.json")
OUT_PATH = os.path.join(DATA_DIR, "data.json")
INDEX_PATH = os.path.join(ROOT, "index.html")
STATS_PATH = os.path.join(ROOT, "stats.html")
ABOUT_PATH = os.path.join(ROOT, "about.html")
SITEMAP_PATH = os.path.join(ROOT, "sitemap.xml")
SITE_URL = "https://godhane.github.io/rsi-report-us/"
REPORT_DIR = os.path.join(ROOT, "report")
ARCHIVES_PATH = os.path.join(DATA_DIR, "archives.json")
PROFILES_PATH = os.path.join(DATA_DIR, "profiles.json")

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
    "exchange", "sector", "industry", "number_of_employees",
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
# Company profiles (detail panel)
# A one-sentence summary from English Wikipedia, matched strictly against
# the company name so an unrelated article is never adopted. When
# Wikipedia has no matching company article, the summary falls back to an
# industry/sector line from the scanner. Results are cached per ticker in
# data/profiles.json; a cached summary is never re-fetched. A transient
# network failure falls back for that run only and is not cached, so the
# next run retries Wikipedia.
# ---------------------------------------------------------------------------
WIKI_UA = {"User-Agent": "RSIReportUS/1.0 (https://godhane.github.io/rsi-report-us/; daily stock screening report)"}
_LEGAL_SUFFIXES = {"inc", "corp", "corporation", "company", "co", "ltd", "llc",
                   "lp", "llp", "plc", "sa", "nv", "ag", "gmbh", "kk", "gk",
                   "pte", "pty", "bv", "srl", "spa", "ab", "oy", "as"}
_SENTENCE_ABBREV = {"inc", "corp", "co", "ltd", "u.s", "u.k", "u.s.a", "no",
                    "dr", "mr", "mrs", "ms", "st", "jr", "sr", "vs", "e.g",
                    "i.e", "approx", "fig", "gen", "sen", "rep", "gov",
                    "l.p", "s.a", "n.v", "a.g", "b.v", "s.p.a", "k.k", "g.k",
                    "p.l.c", "l.l.c"}
# Single-token company names that are also common words: many unrelated
# articles can share them, so these need an industry-consistency check
# on top of the title/subject/keyword guards.
_GENERIC_SINGLE_TOKENS = {
    "orion", "strategy", "strive", "preferred", "national", "first",
    "central", "american", "united", "global", "quantum", "summit",
    "liberty", "pioneer", "heritage", "premier", "alliance", "capital",
    "vanguard", "atlas", "titan", "phoenix", "falcon", "eagle", "beacon",
    "compass", "meridian", "crescent", "vertex", "apex", "zenith", "nova",
    "river", "stone", "bridge", "harbor", "diamond", "pearl", "ruby",
    "onyx", "crown", "royal", "imperial", "federal", "republic", "freedom",
    "victory", "empire", "metro", "urban", "coastal", "western", "eastern",
    "northern", "southern", "pacific", "atlantic", "alpine", "peak",
    "crest", "ridge", "valley", "canyon", "sterling", "standard",
}
_COMPANY_WORDS = ("company", "companies", "inc.", "corp", "corporation",
                  "headquartered", "based", "bank", "holding", "manufacturer",
                  "manufactures", "provider", "provides", "operates", "operator",
                  "firm", "conglomerate", "insurer", "insurance", "retailer",
                  "chain", "airline", "pharmaceutical", "biotech", "software",
                  "developer", "producer", "supplier", "distributor", "utility",
                  "multinational", "enterprise", "business")


class _WikiTransient(Exception):
    """A Wikipedia request failed transiently (timeout / 5xx); retry next run."""


def _wiki_get_json(url):
    req = urllib.request.Request(url, headers=WIKI_UA)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise _WikiTransient(str(e))
    except Exception as e:
        raise _WikiTransient(str(e))


def _core_tokens(name):
    """Name tokens for strict comparison.

    Dots are removed first so dotted abbreviations collapse ("L.P." ->
    "lp", "S.A." -> "sa") and can be dropped as legal suffixes.
    Parentheticals and the token "the" are dropped.
    """
    n = re.sub(r"\([^)]*\)", " ", (name or "").lower().replace(".", ""))
    tokens = re.findall(r"[a-z0-9&]+", n)
    return [t for t in tokens if t not in _LEGAL_SUFFIXES and t != "the"]


def _core_name(name):
    """Space-insensitive core name, so "Franklin Covey Company" matches
    the article "FranklinCovey"."""
    return "".join(_core_tokens(name))


def _clean_company_name(description):
    """Company name from the scanner description, minus security descriptors.

    Preferred-share descriptions append terms like "- Depositary Share
    representing...", "Depositary Shares each representing...", or
    "7.75% Series C..."; the issuing company is the part before them.
    TradingView also appends a trailing "New" to renamed securities.
    """
    name = (description or "").strip()
    name = name.split(" - ")[0]
    name = re.split(r"\s+Depositary\b", name)[0]
    name = re.split(r"\s+representing\b", name)[0]
    name = re.split(r"\s+\d+(?:\.\d+)?%\s", name)[0]
    name = re.sub(r"\s+New$", "", name.strip())
    return name.strip().rstrip(",.").strip()


def _first_sentence(text):
    """First sentence of a Wikipedia extract (abbreviation-aware), ~160 chars max."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return ""
    sentence = text
    for m in re.finditer(r"\.\s", text):
        last = text[:m.start()].rstrip().rsplit(" ", 1)[-1].lower().strip("(),\"'")
        if last in _SENTENCE_ABBREV or len(last) == 1 or re.fullmatch(r"([a-z]\.)+[a-z]", last):
            continue
        sentence = text[:m.start() + 1].strip()
        break
    if len(sentence) > 170:
        sentence = sentence[:160].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return sentence


# Tokens that may legitimately follow the company name when it is the
# subject of the lead sentence ("X Inc. is...", "X, founded in...", "X Bank is...").
_SUBJECT_CONTINUATIONS = {
    "is", "was", "are", "were", "inc", "corp", "corporation", "company",
    "co", "ltd", "llc", "lp", "llp", "plc", "sa", "nv", "formerly",
    "stylized", "founded", "trading", "pronounced", "also", "known",
    "bank", "group", "holdings", "bancorp", "trust", "fund",
}


# Trailing name tokens a lead sentence may drop ("MiMedx Group, Inc." ->
# "MiMedx is..."), so the subject check also tries the name without them.
_NAME_TAIL_DESCRIPTORS = {"group", "holdings", "bancorp", "bank", "trust",
                          "fund", "asset", "management", "financial",
                          "energy", "technologies", "systems", "solutions",
                          "services", "international"}


def _subject_spans(company_name, title):
    """Token spans a lead sentence may start with to count as company-subject:
    the company name's core tokens, the same with trailing descriptors
    dropped, and the article title's core tokens (operating-name articles
    such as "Simmons Bank" or "Orion Engineered Carbons")."""
    core = _core_tokens(company_name)
    spans = []
    trimmed = list(core)
    while len(trimmed) > 1 and trimmed[-1] in _NAME_TAIL_DESCRIPTORS:
        trimmed.pop()
    for span in (core, trimmed, _core_tokens(title)):
        if span and span not in spans:
            spans.append(span)
    return spans


def _sentence_starts_with_company(sentence, company_name, title=""):
    """(matched, via_title_only) for the lead sentence's subject.

    The sentence must start with one of the subject spans (an optional
    leading "The" aside), followed by a verb, legal suffix, or generic
    descriptor. This rejects articles about a company's product
    ("The Elroy Air Chaparral, developed by...") and look-alike names
    ("Strategy& is the strategy consulting..."). via_title_only is True
    when only the article-title span matched (operating-name articles),
    which _accept_wiki treats as weaker evidence.
    """
    text = re.sub(r"\([^)]*\)", " ", (sentence or "").lower().replace(".", ""))
    tokens = re.findall(r"[a-z0-9&]+", text)
    if tokens and tokens[0] == "the":
        tokens = tokens[1:]
    name_spans = _subject_spans(company_name, "")
    title_span = _core_tokens(title)
    ordered = [(span, False) for span in name_spans]
    if title_span and title_span not in name_spans:
        ordered.append((title_span, True))
    for span, via_title in ordered:
        if tokens[:len(span)] == span:
            rest = tokens[len(span):]
            if not rest or rest[0] in _SUBJECT_CONTINUATIONS:
                return True, via_title
    return False, False


def _title_matches(title, company_name):
    """True when the article title plausibly names this company.

    Exact core match; one core a prefix/suffix of the other (shorter side
    at least 4 chars, covering "WaFd Bank" for WaFd and the former-name
    article "MicroStrategy" for Strategy); or a shared distinctive first
    token (operating-name articles such as "Simmons Bank"). The subject
    check in _accept_wiki remains the primary guard against wrong articles.
    """
    t, n = _core_name(title), _core_name(company_name)
    if not t or not n:
        return False
    if t == n:
        return True
    short, long_ = (t, n) if len(t) <= len(n) else (n, t)
    if len(short) >= 4 and (long_.startswith(short) or long_.endswith(short)):
        return True
    t_toks, n_toks = _core_tokens(title), _core_tokens(company_name)
    return bool(t_toks and n_toks and t_toks[0] == n_toks[0] and len(t_toks[0]) >= 5)


def _industry_keywords(industry, sector):
    """Keywords a lead sentence should contain for a generic-named company."""
    toks = set()
    for text in (industry, sector):
        for t in re.findall(r"[a-z]+", (text or "").lower()):
            if t in {"other", "miscellaneous", "services", "service",
                     "industry", "industries", "and", "of", "major"}:
                continue
            toks.add(t[:-1] if len(t) > 3 and t.endswith("s") else t)
    if toks & {"finance", "financial", "bank", "banking", "insurance"}:
        toks |= {"financial", "finance", "investment", "bank", "banking",
                 "capital", "fund", "asset", "treasury", "insurance",
                 "mortgage", "lending", "securities", "wealth", "credit"}
    if toks & {"chemical", "process"}:
        toks |= {"chemical", "specialty", "industrial", "materials",
                 "manufacturing"}
    return toks


def _accept_wiki(data, company_name, industry=None, sector=None):
    """Return the one-sentence summary if this article is the company, else None."""
    if not data or data.get("type") != "standard":
        return None
    title = data.get("title") or ""
    if not _title_matches(title, company_name):
        return None
    sentence = _first_sentence(data.get("extract") or "")
    if not sentence:
        return None
    matched, via_title_only = _sentence_starts_with_company(sentence, company_name, title)
    if not matched:
        return None
    low = sentence.lower()
    if not any(w in low for w in _COMPANY_WORDS):
        return None
    core = _core_tokens(company_name)
    # Weaker-evidence cases need the sentence to agree with the scanner's
    # industry/sector: a generic one-word name ("Orion" the chemicals
    # maker vs "Orion Group" the oil trader), or a subject match that
    # rests only on the article title sharing a single token with the
    # company name ("Westwood One" the radio network vs Westwood
    # Holdings Group; "Simmons Bedding" vs Simmons First National).
    shared = len(set(_core_tokens(title)) & set(core))
    need_industry = (
        (len(core) == 1 and core[0] in _GENERIC_SINGLE_TOKENS)
        or (via_title_only and shared < 2)
    )
    if need_industry:
        keywords = _industry_keywords(industry, sector)
        sent_toks = {t[:-1] if len(t) > 3 and t.endswith("s") else t
                     for t in re.findall(r"[a-z]+", low)}
        if keywords:
            if not (keywords & sent_toks):
                return None
        elif via_title_only and shared < 2:
            return None
    return sentence


def _wiki_summary(title):
    url = ("https://en.wikipedia.org/api/rest_v1/page/summary/"
           + urllib.parse.quote(title.replace(" ", "_"), safe=""))
    return _wiki_get_json(url)


def fetch_wiki_summary(company_name, industry=None, sector=None):
    """One-sentence Wikipedia summary for a company.

    Returns (sentence_or_None, definitive). definitive=False means a
    transient failure: fall back for this run but do not cache, so the
    next run retries. A definitive miss (no matching company article)
    is safe to cache as a fallback.
    """
    cleaned = _clean_company_name(company_name)
    if not cleaned:
        return None, True
    stripped = re.sub(r",?\s+(Inc\.?|Corp\.?|Corporation|Company|Co\.?|Ltd\.?|LLC|L\.P\.?|PLC|S\.A\.?|N\.V\.?|A\.G\.?|B\.V\.?)$",
                      "", cleaned).strip().rstrip(",.").strip()
    candidates = [cleaned]
    if stripped and stripped != cleaned:
        candidates.append(stripped)
    if stripped:
        candidates.append(stripped + " (company)")
    try:
        for title in candidates:
            data = _wiki_summary(title)
            time.sleep(0.2)
            sentence = _accept_wiki(data, cleaned, industry, sector)
            if sentence:
                return sentence, True
        # Direct titles missed (404 / disambiguation / wrong article):
        # search and apply the same strict acceptance to each result.
        qs = urllib.parse.urlencode({
            "action": "query", "list": "search",
            "srsearch": (stripped or cleaned) + " company", "format": "json", "srlimit": 5,
        })
        found = _wiki_get_json("https://en.wikipedia.org/w/api.php?" + qs)
        time.sleep(0.2)
        for hit in ((found or {}).get("query") or {}).get("search") or []:
            data = _wiki_summary(hit["title"])
            time.sleep(0.2)
            sentence = _accept_wiki(data, cleaned, industry, sector)
            if sentence:
                return sentence, True
        return None, True
    except _WikiTransient:
        return None, False


def _fallback_summary(sector, industry):
    if industry and sector:
        return f"Industry: {industry} (Sector: {sector})"
    if industry:
        return f"Industry: {industry}"
    if sector:
        return f"Sector: {sector}"
    return None


def load_profiles():
    if os.path.exists(PROFILES_PATH):
        try:
            with open(PROFILES_PATH, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def attach_profiles(stocks):
    """Attach st["profile"] to each stock, using/updating the profile cache."""
    cache = load_profiles()
    wiki_n = fallback_n = cached_n = transient_n = 0
    for st in stocks:
        code = st["code"]
        sector = st.pop("_sector", None)
        industry = st.pop("_industry", None)
        employees_raw = st.pop("_employees", None)
        employees = int(employees_raw) if employees_raw is not None else None
        exchange = st.get("exchange")

        entry = cache.get(code)
        if entry and entry.get("summary"):
            summary, source = entry["summary"], entry.get("source", "fallback")
            cached_n += 1
        else:
            sentence, definitive = fetch_wiki_summary(st["name"], industry, sector)
            if sentence:
                summary, source = sentence, "wikipedia"
                wiki_n += 1
            else:
                summary, source = _fallback_summary(sector, industry), "fallback"
                fallback_n += 1
                if not definitive:
                    transient_n += 1
            if definitive and summary:
                entry = {"summary": summary, "source": source}
                cache[code] = entry
        if entry is not None:
            entry.update({"sector": sector, "industry": industry,
                          "employees": employees, "exchange": exchange})
        if summary:
            st["profile"] = {"summary": summary, "source": source,
                             "sector": sector, "industry": industry,
                             "employees": employees, "exchange": exchange}
        else:
            st["profile"] = None
    with open(PROFILES_PATH, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=1, sort_keys=True)
    print(f"  profiles: wikipedia={wiki_n} fallback={fallback_n} "
          f"cached={cached_n} transient-retry={transient_n}")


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
# Rebound statistics (stats.html)
# Aggregates every tracked stock's 2-week outcome from history.json.
# Only completed tracks (report date past the 14-day window end) enter the
# rates; stocks still being tracked are counted separately. Risk/shape
# badges are those recorded at the stock's bottom appearance (stored in
# history entries; early entries are backfilled from the previous report,
# then from the daily archive pages, and shape badges are recomputed from
# the daily closes up to the bottom date when no record remains).
# ---------------------------------------------------------------------------
RISK_ORDER = ["No major red flags", "Financial caution", "Weak earnings", "Survival risk"]
SHAPE_ORDER = ["Sharp drop", "Downtrend", "Stabilizing", "Bottoming rebound",
               "Recovering", "Sideways", "No data"]


def load_prev_badges():
    """Risk/shape labels from the previous data.json, keyed by ticker.

    Used to backfill history entries recorded before badges were stored
    in history.json, so bottom-time badge breakdowns stay accurate.
    """
    if not os.path.exists(OUT_PATH):
        return {}
    try:
        with open(OUT_PATH, encoding="utf-8") as f:
            prev = json.load(f)
    except Exception:
        return {}
    badges = {}
    for st in prev.get("stocks", []):
        badges[st["code"]] = ((st.get("risk") or {}).get("label"),
                              (st.get("shape") or {}).get("label"))
    return badges


def _archive_badge_lookup():
    """(date, ticker) -> (risk, shape) read from the daily archive pages.

    Used for history entries recorded before badges were stored in
    history.json, so their bottom-time badges can still be recovered.
    """
    lookup = {}
    if not os.path.isdir(REPORT_DIR):
        return lookup
    for fn in sorted(os.listdir(REPORT_DIR)):
        m = re.match(r"(\d{4}-\d{2}-\d{2})\.html$", fn)
        if not m:
            continue
        d = m.group(1)
        with open(os.path.join(REPORT_DIR, fn), encoding="utf-8") as f:
            text = f.read()
        for row in re.findall(r"<tr>(.*?)</tr>", text, re.S):
            cells = re.findall(r"<td[^>]*>(.*?)</td>", row)
            if len(cells) >= 8:
                code = html.unescape(cells[0]).strip()
                risk = html.unescape(cells[6]).strip()
                shape = html.unescape(cells[7]).strip()
                lookup[(d, code)] = (risk, None if shape == "No data" else shape)
    return lookup


def compute_stats(history, daily_by_code, today):
    """One record per tracked stock: bottom, window, outcome."""
    by_code = {}
    for e in history["entries"]:
        by_code.setdefault(e["code"], []).append(e)
    archive_badges = _archive_badge_lookup()
    records = []
    for code, entries in by_code.items():
        entries.sort(key=lambda x: x["date"])
        bottom_e = min(entries, key=lambda x: x["close"])
        bottom_date = date.fromisoformat(bottom_e["date"])
        bottom = bottom_e["close"]
        window_end = bottom_date + timedelta(days=14)
        series = daily_by_code.get(code)
        if series is None:
            series = fetch_history(code, "1y", "1d")
            time.sleep(0.1)
            daily_by_code[code] = series
        window = [c for d, c, _ in series
                  if bottom_date <= date.fromisoformat(d) <= window_end]
        max_rise = None
        if window and bottom and bottom > 0:
            max_rise = (max(window) / bottom - 1) * 100
        risk = bottom_e.get("risk")
        shape = bottom_e.get("shape")
        if risk is None or shape is None:
            ab = archive_badges.get((bottom_e["date"], code))
            if ab:
                if risk is None:
                    risk = ab[0]
                if shape is None:
                    shape = ab[1]
        if shape is None and "shape" not in bottom_e:
            # The shape badge is a deterministic function of daily closes,
            # so recomputing judge_shape on the series truncated at the
            # bottom date restores the bottom-time assessment.
            past = [x for x in series if x[0] <= bottom_e["date"]]
            past_shape = judge_shape(past)
            if past_shape:
                shape = past_shape.get("label")
        if shape is None:
            shape = "No data" if "shape" in bottom_e else "Not recorded"
        records.append({
            "code": code, "name": bottom_e["name"],
            "bottom_date": bottom_e["date"], "bottom_close": bottom,
            "bottom_rsi": bottom_e.get("rsi"),
            "band": band_of(bottom_e["rsi"]) if bottom_e.get("rsi") is not None else "Unknown",
            "risk": risk or "Not recorded",
            "shape": shape,
            "window_end": window_end.isoformat(),
            "completed": today > window_end,
            "max_rise_pct": round(max_rise, 1) if max_rise is not None else None,
            "rebounded": bool(max_rise is not None and max_rise >= 5),
            "has_data": max_rise is not None,
        })
    records.sort(key=lambda r: (r["bottom_date"], r["code"]))
    return records


def _agg(records):
    done = [r for r in records if r["completed"] and r["has_data"]]
    n = len(done)
    reb = sum(1 for r in done if r["rebounded"])
    return {
        "completed": n,
        "rebounded": reb,
        "rate": round(reb / n * 100, 1) if n else None,
        "avg": round(sum(r["max_rise_pct"] for r in done) / n, 1) if n else None,
        "tracking": sum(1 for r in records if not r["completed"]),
        "nodata": sum(1 for r in records if r["completed"] and not r["has_data"]),
    }


def _stats_table_html(title, rows):
    """rows: [(group_label, agg_dict), ...]"""
    parts = [f"<h3>{html.escape(title)}</h3>"]
    parts.append("<table><thead><tr>"
                 "<th>Group</th><th class=\"num\">Completed tracks</th>"
                 "<th class=\"num\">Rebounded ≥5%</th><th class=\"num\">Rebound rate</th>"
                 "<th class=\"num\">Avg max rise</th><th class=\"num\">Still tracking</th>"
                 "</tr></thead><tbody>")
    for label, a in rows:
        rate = f"{a['rate']:.1f}%" if a["rate"] is not None else "—"
        avg = f"{a['avg']:+.1f}%" if a["avg"] is not None else "—"
        parts.append(
            "<tr>"
            f"<td>{html.escape(label)}</td>"
            f"<td class=\"num\">{a['completed']}</td>"
            f"<td class=\"num\">{a['rebounded']}</td>"
            f"<td class=\"num\">{rate}</td>"
            f"<td class=\"num\">{avg}</td>"
            f"<td class=\"num\">{a['tracking']}</td>"
            "</tr>")
    parts.append("</tbody></table>")
    return parts


def _root_page_head(title, description, canonical):
    """<head> for root-level generated pages (stats.html)."""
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
<meta property="og:title" content="{html.escape(title)}">
<meta property="og:description" content="{html.escape(description)}">
<meta property="og:type" content="website">
<meta property="og:url" content="{canonical}">
<meta property="og:locale" content="en_US">
<meta name="twitter:card" content="summary">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Noto+Sans:wght@400;500;700;900&family=Noto+Sans+Mono:wght@400;600;700&display=swap" rel="stylesheet">
<link rel="stylesheet" href="styles.css?v=20261207-14">
{ga_block}</head>"""


def write_stats_page(records, report_date, generated_at, tracking_since):
    overall = _agg(records)
    since_en = _en_date(tracking_since) if tracking_since else _en_date(report_date)
    report_en = _en_date(report_date)
    n_done, n_reb = overall["completed"], overall["rebounded"]

    if n_done:
        summary = (
            f"Of the {n_done} US stocks that completed two-week tracking after appearing "
            f"at RSI(14) of 25 or below since {since_en}, {n_reb} ({overall['rate']:.1f}%) "
            f"rebounded 5% or more from their bottom within two weeks. "
            f"The average maximum rise from the bottom was {overall['avg']:+.1f}%. "
            f"As of {report_en}, {overall['tracking']} more stocks are still being tracked."
        )
    else:
        first_end = min((r["window_end"] for r in records), default=None)
        first_end_txt = f" The first tracking windows end on {_en_date(first_end)}." if first_end else ""
        summary = (
            f"Tracking began on {since_en}. As of {report_en}, {overall['tracking']} US stocks "
            f"that appeared at RSI(14) of 25 or below are being tracked for two weeks from "
            f"their bottom, and none has completed the two-week window yet, so rebound rates "
            f"are not yet available.{first_end_txt}"
        )

    if n_done and n_done < 30:
        sample_note = (
            f"These rates are based on only {n_done} completed tracks. With such a small "
            "sample they are preliminary reference values, not stable statistics, and will "
            "shift as more tracks complete."
        )
    elif not n_done:
        sample_note = (
            "No track has completed yet, so every rate on this page is still blank. "
            "The tables below show how many stocks are being tracked in each group; "
            "rates will appear as the first two-week windows close."
        )
    else:
        sample_note = (
            f"Rates are based on {n_done} completed tracks. Even so, they describe this "
            "site's screening universe and period only, and can shift as more tracks complete."
        )

    band_rows = [(title, _agg([r for r in records if r["band"] == key]))
                 for key, title in BAND_TITLES]
    if any(r["band"] == "Unknown" for r in records):
        band_rows.append(("RSI not recorded", _agg([r for r in records if r["band"] == "Unknown"])))
    risk_rows = [(label, _agg([r for r in records if r["risk"] == label]))
                 for label in RISK_ORDER
                 if any(r["risk"] == label for r in records)]
    if any(r["risk"] == "Not recorded" for r in records):
        risk_rows.append(("Not recorded", _agg([r for r in records if r["risk"] == "Not recorded"])))
    shape_rows = [(label, _agg([r for r in records if r["shape"] == label]))
                  for label in SHAPE_ORDER
                  if any(r["shape"] == label for r in records)]
    if any(r["shape"] == "Not recorded" for r in records):
        shape_rows.append(("Not recorded", _agg([r for r in records if r["shape"] == "Not recorded"])))

    title = "What Happens After RSI Falls Below 25? (Tracked Results) | RSI Report"
    desc = ("Tracked outcomes of US stocks screened at RSI(14) of 25 or below: how many "
            "rebounded 5% or more within two weeks of their bottom, broken down by RSI "
            "band, risk badge, and chart shape. Measured results, updated daily.")
    canonical = SITE_URL + "stats.html"
    gen_str = generated_at.replace("T", " ")[:16]

    parts = [_root_page_head(title, desc, canonical)]
    parts.append("<body>")
    parts.append('<header class="site-header">')
    parts.append("  <h1>RSI Report</h1>")
    parts.append('  <p class="sub">What happens after RSI falls below 25? — tracked rebound results</p>')
    parts.append(f'  <p class="meta">Data as of {report_en} / Generated: {gen_str} (ET)</p>')
    parts.append("</header>")
    parts.append("<main>")
    parts.append('<section class="daily-summary">')
    parts.append("  <h2>Summary</h2>")
    parts.append(f"  <p>{html.escape(summary)}</p>")
    parts.append("</section>")

    parts.append('<section class="seo-snapshot">')
    parts.append("<h2>Rebound rates (completed two-week tracks)</h2>")
    parts.append(f"<p>{html.escape(sample_note)}</p>")
    parts.extend(_stats_table_html("Overall", [("All tracked stocks", overall)]))
    parts.extend(_stats_table_html("By RSI band at the bottom", band_rows))
    parts.extend(_stats_table_html("By risk badge at the bottom", risk_rows))
    parts.extend(_stats_table_html("By chart shape at the bottom", shape_rows))
    if overall["nodata"]:
        parts.append(f"<p>{overall['nodata']} completed track(s) had no retrievable price "
                     "history and are excluded from the rates above.</p>")
    parts.append("</section>")

    completed = [r for r in records if r["completed"]]
    parts.append('<section class="seo-snapshot">')
    parts.append("<h2>Completed tracks</h2>")
    if completed:
        parts.append("<table><thead><tr>"
                     "<th>Ticker</th><th>Company</th><th>Bottom date</th>"
                     "<th class=\"num\">RSI at bottom</th><th class=\"num\">Bottom (USD)</th>"
                     "<th class=\"num\">Max rise in 2 weeks</th><th>Rebounded ≥5%</th>"
                     "</tr></thead><tbody>")
        for r in sorted(completed, key=lambda x: -(x["max_rise_pct"] if x["max_rise_pct"] is not None else -999)):
            rise = f"{r['max_rise_pct']:+.1f}%" if r["max_rise_pct"] is not None else "No data"
            parts.append(
                "<tr>"
                f"<td>{html.escape(str(r['code']))}</td>"
                f"<td>{html.escape(str(r['name']))}</td>"
                f"<td>{_en_date(r['bottom_date'])}</td>"
                f"<td class=\"num\">{_fmt_num(r['bottom_rsi'], 1)}</td>"
                f"<td class=\"num\">{_fmt_num(r['bottom_close'], 2)}</td>"
                f"<td class=\"num\">{rise}</td>"
                f"<td>{'Yes' if r['rebounded'] else 'No'}</td>"
                "</tr>")
        parts.append("</tbody></table>")
    else:
        parts.append("<p>No stock has completed its two-week tracking window yet. "
                     "Completed tracks will be listed here with their maximum rise.</p>")
    parts.append("</section>")

    parts.append('<section class="article">')
    parts.append("<h2>How these statistics are computed</h2>")
    parts.append(
        "<p>Every stock that appears in a daily report at RSI(14) of 25 or below is tracked "
        "from its bottom — the lowest close recorded while appearing in reports. The tracking "
        "window is the 14 calendar days starting on the bottom date. The maximum rise is the "
        "highest daily close inside that window compared with the bottom close, and a stock "
        "counts as rebounded when that maximum rise reaches 5% or more. A track is complete "
        "once the report date has passed the end of its window; stocks still inside their "
        "window are counted as \"still tracking\" and do not enter the rates. Each stock is "
        "counted once, at its bottom, even if it appeared on several days.</p>")
    parts.append(
        "<p>The RSI band, risk badge, and chart-shape badge in the breakdowns are the values "
        "recorded at the stock's bottom appearance. Risk badges are rule-based assessments "
        "from financial metrics only (no exchange delisting watchlist is applied), and chart "
        "shapes are computed mechanically from daily closes; see the "
        "<a href=\"about.html\">About &amp; RSI guide</a> for the definitions. "
        "Price history comes from Yahoo Finance; completed tracks whose history cannot be "
        "retrieved are excluded from the rates and counted separately above.</p>")
    parts.append("<h2>Disclaimer</h2>")
    parts.append(
        "<p>These are measured past outcomes for this site's screening universe "
        "(NASDAQ/NYSE/AMEX stocks with a market cap of at least $100 million and a price "
        "of at least $1). Past rebound rates do not predict or guarantee future results: "
        "an oversold RSI reading often reflects real business deterioration, and many "
        "tracked stocks kept falling. This page is for information only and is not "
        "investment advice or a recommendation to buy or sell any security.</p>")
    parts.append('<p><a href="index.html">Top page (today\'s report)</a> / '
                 '<a href="about.html">About &amp; RSI guide</a> / '
                 '<a href="report/">Past reports (archive)</a></p>')
    parts.append('<p>Related site: <a href="https://godhane.github.io/rsi-report/">'
                 'RSI Report Japan (oversold Japanese stocks)</a></p>')
    parts.append("</section>")
    parts.append("</main>")
    parts.append("</body>")
    parts.append("</html>")
    with open(STATS_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(parts) + "\n")
    print(f"  stats.html generated (completed={n_done}, rebounded={n_reb}, tracking={overall['tracking']})")
    return overall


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
ABOUT_SUMMARY_START = "<!-- ABOUT_SUMMARY_START -->"
ABOUT_SUMMARY_END = "<!-- ABOUT_SUMMARY_END -->"


def write_sitemap(report_date):
    rows = [
        (SITE_URL, report_date, "daily", "1.0"),
        (SITE_URL + "about.html", report_date, "monthly", "0.6"),
        (SITE_URL + "stats.html", report_date, "daily", "0.7"),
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
            name_str = html.escape(str(st["name"])) + (" (NEW)" if st.get("isNew") else "")
            parts.append(
                "<tr>"
                f"<td>{html.escape(str(st['code']))}</td>"
                f"<td>{name_str}</td>"
                f"<td class=\"num\">{_fmt_num(st.get('rsi'), 1)}</td>"
                f"<td class=\"num\">{_fmt_num(st.get('close'), 2)}</td>"
                f"<td class=\"num\">{chg_str}</td>"
                f"<td class=\"num\">{_fmt_num(st.get('volume'))}</td>"
                f"<td>{html.escape(risk_label)}</td>"
                f"<td>{html.escape(shape_label)}</td>"
                "</tr>")
        parts.append("</tbody></table>")
    return parts


def _report_codes_by_date(report_date, history):
    """Map of report date -> set of tickers, for reports before report_date.

    archives.json codes (each day's final list) take precedence; the daily
    archive HTML is the next fallback, and history.json entries fill in
    dates that have no archive record (e.g. before archiving began).
    Entries for report_date itself (same-day re-run leftovers) are excluded.
    """
    by_date = {}
    for e in load_archives():
        d = e.get("date")
        if not d or d >= report_date:
            continue
        codes = e.get("codes")
        if isinstance(codes, list) and codes:
            by_date[d] = {str(c) for c in codes}
            continue
        archive_path = os.path.join(REPORT_DIR, f"{d}.html")
        if os.path.exists(archive_path):
            with open(archive_path, encoding="utf-8") as f:
                found = re.findall(r"<tr><td>([^<]+)</td>", f.read())
            if found:
                by_date[d] = set(found)
    archive_dates = set(by_date)
    for e in (history or {}).get("entries", []):
        d = e.get("date")
        if d and d < report_date and d not in archive_dates:
            by_date.setdefault(d, set()).add(e["code"])
    return by_date


def assign_ranked_in(stocks, report_date, history):
    """Set rankedIn / daysListed / isNew on each stock, in place.

    rankedIn is the first date of the stock's current unbroken run in the
    daily reports: report dates are walked backwards from today while the
    ticker keeps appearing. daysListed is the length of that run counted
    in report days (the rank-in day itself is Day 1). isNew marks stocks
    whose run starts today (daysListed == 1, i.e. they were not in the
    previous report); on the very first report, with no previous day to
    compare against, nothing is marked new. Returns the number of new
    stocks.
    """
    by_date = _report_codes_by_date(report_date, history)
    dates = sorted(by_date) + [report_date]
    by_date[report_date] = {st["code"] for st in stocks}
    has_previous = len(dates) > 1
    for st in stocks:
        ranked_in = report_date
        days_listed = 0
        for d in reversed(dates):
            if st["code"] in by_date[d]:
                ranked_in = d
                days_listed += 1
            else:
                break
        st["rankedIn"] = ranked_in
        st["daysListed"] = days_listed
        st["isNew"] = bool(has_previous and days_listed == 1)
    return sum(1 for st in stocks if st["isNew"])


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


def _sparkline_svg(daily, points=60):
    """Inline SVG sparkline from daily closes (static, no JS needed).

    Uses the last `points` closes; returns "" when fewer than two usable
    closes exist so cards for stocks without price history simply omit it.
    """
    closes = [row[1] for row in (daily or [])
              if isinstance(row, (list, tuple)) and len(row) >= 2
              and isinstance(row[1], (int, float))]
    closes = closes[-points:]
    if len(closes) < 2:
        return ""
    lo, hi = min(closes), max(closes)
    span = (hi - lo) or 1.0
    width, height, pad = 120.0, 36.0, 2.0
    step = (width - 2 * pad) / (len(closes) - 1)
    coords = []
    for i, c in enumerate(closes):
        x = pad + i * step
        y = pad + (hi - c) / span * (height - 2 * pad)
        coords.append(f"{x:.1f},{y:.1f}")
    color = "#059669" if closes[-1] >= closes[0] else "#dc2626"
    return (f'<svg class="sparkline" viewBox="0 0 {width:.0f} {height:.0f}" '
            f'preserveAspectRatio="none" aria-hidden="true">'
            f'<polyline points="{" ".join(coords)}" fill="none" '
            f'stroke="{color}" stroke-width="1.6" '
            f'stroke-linejoin="round" stroke-linecap="round"/></svg>')


def update_about_card(stocks, report_date):
    """Embed a "Today's most oversold stocks" card grid at the top of
    about.html, idempotently.

    Search visitors often land on about.html first; the card grid shows
    today's five lowest-RSI stocks with sparklines and routes them to the
    top page instead of bouncing.
    """
    if not os.path.exists(ABOUT_PATH):
        print("  [warn] about.html not found; skipping about card", file=sys.stderr)
        return
    with open(ABOUT_PATH, encoding="utf-8") as f:
        page = f.read()
    if ABOUT_SUMMARY_START not in page or ABOUT_SUMMARY_END not in page:
        print("  [warn] about card markers not found; skipping", file=sys.stderr)
        return

    en_date = _en_date(report_date)
    if not stocks:
        summary = f"As of {en_date}, no US stocks have an RSI(14) of 25 or below."
    else:
        sentences = [f"As of {en_date}, {_stocks(len(stocks))} have an RSI(14) of 25 or below."]
        rsi_values = [st["rsi"] for st in stocks if st.get("rsi") is not None]
        if rsi_values:
            lowest = min(rsi_values)
            tickers = [str(st["code"]) for st in stocks if st.get("rsi") == lowest]
            if len(tickers) == 1:
                sentences.append(f"The lowest RSI is {tickers[0]} ({lowest:.1f}).")
            else:
                joined = ", ".join(tickers[:-1]) + f" and {tickers[-1]}"
                sentences.append(f"The lowest RSI is shared by {joined} ({lowest:.1f} each).")
        le20_count = sum(1 for st in stocks if st.get("rsi") is not None and st["rsi"] <= 20)
        sentences.append(
            f"{_stocks(le20_count)} {'is' if le20_count == 1 else 'are'} "
            "deeply oversold at RSI 20 or below."
        )
        summary = " ".join(sentences)

    parts = ['<section class="today-card">',
             "    <h2>Today's most oversold stocks</h2>",
             f'    <p class="today-summary">{html.escape(summary)}</p>']
    top5 = sorted(stocks, key=lambda st: (st.get("rsi") is None, st.get("rsi") or 0))[:5]
    if top5:
        parts.append('    <div class="stock-cards">')
        for st in top5:
            code = html.escape(str(st["code"]))
            name = html.escape(str(st.get("name") or ""))
            rsi_str = _fmt_num(st.get("rsi"), 1)
            price_str = _fmt_num(st.get("close"), 2)
            chg = st.get("change")
            if chg is None:
                chg_html = ""
            else:
                chg_cls = "down" if chg < 0 else "up"
                chg_html = f' <span class="change {chg_cls}">{chg:+.2f}%</span>'
            risk = st.get("risk") or {}
            risk_html = (f'<span class="badge {html.escape(str(risk.get("level") or ""))}">'
                         f'{html.escape(str(risk.get("label") or ""))}</span>'
                         if risk.get("label") else "")
            shape = st.get("shape") or {}
            shape_html = (f'<span class="badge shape">{html.escape(str(shape.get("label")))}</span>'
                          if shape.get("label") else "")
            badges = " ".join(b for b in (risk_html, shape_html) if b)
            spark = _sparkline_svg(st.get("daily"))
            card = [
                '      <a class="stock-card" href="./">',
                f'        <span class="sc-code">{code}</span>',
            ]
            if name:
                card.append(f'        <span class="sc-name">{name}</span>')
            card.append(f'        <span class="sc-rsi">{rsi_str}<small>RSI</small></span>')
            card.append(f'        <span class="sc-price">${price_str}{chg_html}</span>')
            if spark:
                card.append(f"        {spark}")
            if badges:
                card.append(f'        <span class="sc-badges">{badges}</span>')
            card.append("      </a>")
            parts.extend(card)
        parts.append("    </div>")
    if stocks:
        cta = f"See all {_stocks(len(stocks))} and charts →"
    else:
        cta = "See today's report →"
    parts.append(f'    <p class="today-cta"><a class="cta-btn" href="./">{cta}</a></p>')
    parts.append("  </section>")
    card = "\n".join(parts)

    head, rest = page.split(ABOUT_SUMMARY_START, 1)
    _, tail = rest.split(ABOUT_SUMMARY_END, 1)
    new_page = head + ABOUT_SUMMARY_START + "\n  " + card + "\n  " + ABOUT_SUMMARY_END + tail
    with open(ABOUT_PATH, "w", encoding="utf-8") as f:
        f.write(new_page)
    print(f"  about card embedded into about.html ({len(stocks)} stocks)")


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
    prev_badges = load_prev_badges()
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
            "_sector": s.get("sector"), "_industry": s.get("industry"),
            "_employees": s.get("number_of_employees"),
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
                "risk": (st.get("risk") or {}).get("label"),
                "shape": (st.get("shape") or {}).get("label"),
            })
            seen.add(key)
    # Backfill badge labels for entries recorded before they were stored
    for e in history["entries"]:
        if "risk" not in e and e["code"] in prev_badges:
            e["risk"], e["shape"] = prev_badges[e["code"]]
    history["entries"].sort(key=lambda x: (x["date"], x["code"]))
    with open(HISTORY_PATH, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=1)

    new_count = assign_ranked_in(stocks, report_date, history)
    print(f"  ranked-in dates assigned ({new_count} new today)")

    attach_profiles(stocks)

    rebounds, tracking_count = compute_rebounds(history, daily_by_code, today)
    attach_rebound_series(rebounds, stocks)

    summary_text = build_daily_summary(stocks, report_date, history)

    stats_records = compute_stats(history, daily_by_code, today)
    stats_overall = _agg(stats_records)
    tracking_since = min((e["date"] for e in history["entries"]), default=report_date)

    generated_at = datetime.now(ET).isoformat(timespec="seconds")
    out = {
        "generated_at": generated_at,
        "report_date": report_date,
        "count": len(stocks),
        "summary": summary_text,
        "stocks": stocks,
        "rebounds": rebounds,
        "tracking_count": tracking_count,
        "stats_summary": {
            "since": tracking_since,
            "completed": stats_overall["completed"],
            "rebounded": stats_overall["rebounded"],
            "rebound_rate_pct": stats_overall["rate"],
            "avg_max_rise_pct": stats_overall["avg"],
            "tracking": stats_overall["tracking"],
        },
    }
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    write_archive_page(report_date, stocks)
    update_archives(report_date, len(stocks), [st["code"] for st in stocks])
    update_archive_index()
    write_stats_page(stats_records, report_date, generated_at, tracking_since)
    write_sitemap(report_date)
    update_daily_summary(summary_text)
    update_seo_snapshot(stocks, report_date, out["generated_at"], summary_text)
    update_about_card(stocks, report_date)
    print(f"Done: data.json ({len(stocks)} stocks, {len(rebounds)} rebounds, tracking {tracking_count}, report_date={report_date})")


if __name__ == "__main__":
    main()
