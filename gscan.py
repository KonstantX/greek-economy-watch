#!/usr/bin/env python3
"""
gscan - a Greek-economy news scanner.

Reads sources.json, fetches every feed, keeps the items that are about the
Greek economy, tags them by topic, and writes out/data.json plus a dashboard
page that refreshes itself.

Self-contained: the only non-stdlib dependency is `requests`.

    python gscan.py                 # scan and write out/index.html + out/data.json
    python gscan.py --since 3d      # narrow the window
    python gscan.py --check         # probe every feed, change nothing
    python gscan.py --explain "..." # show how a headline would be classified
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "sources.json")
TEMPLATE_PATH = os.path.join(HERE, "template.html")
OUT_DIR = os.path.join(HERE, "out")
STATE_PATH = os.path.join(HERE, "state.json")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
STALE_WARN_DAYS = 30
STATE_TTL_DAYS = 120

ATOM = {"a": "http://www.w3.org/2005/Atom"}
DC_DATE = "{http://purl.org/dc/elements/1.1/}date"


# --------------------------------------------------------------------------
# Greek-aware text folding
#
# Three things break naive matching on Greek headlines:
#   1. all-caps headlines drop their accents, so "οικονομία" misses "ΟΙΚΟΝΟΜΙΑ"
#   2. final sigma lowercases inconsistently depending on the source's casing
#   3. Greek inflects heavily, so we match stems rather than whole words
# fold() handles 1 and 2; the stem lists in sources.json handle 3.
# --------------------------------------------------------------------------

def fold(text: str) -> str:
    """Lowercase, normalise final sigma, strip accents. Latin text survives intact."""
    if not text:
        return ""
    lowered = text.lower().replace("ς", "σ")  # ς -> σ
    decomposed = unicodedata.normalize("NFD", lowered)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return unicodedata.normalize("NFC", stripped)


def strip_tags(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


def compile_terms(terms):
    """
    Build (label, regex) pairs that run against folded text.

      plain      -> stem match anchored at a word start:  οικονομ matches οικονομία/-ας/-ικός
      =word      -> whole word only:                      =ΑΕΠ will not match ΑΕΠΟΔΟΤΗΣΗ
      re:pattern -> raw regex, already folded by the caller
    """
    compiled = []
    for term in terms or []:
        if not term:
            continue
        if term.startswith("re:"):
            compiled.append((term, re.compile(fold(term[3:]))))
        elif term.startswith("="):
            body = fold(term[1:])
            compiled.append((term[1:], re.compile(r"\b" + re.escape(body) + r"\b")))
        else:
            body = fold(term)
            compiled.append((term, re.compile(r"\b" + re.escape(body))))
    return compiled


def matches(compiled, folded_text):
    """Every label whose pattern fires, in config order."""
    return [label for label, rx in compiled if rx.search(folded_text)]


# --------------------------------------------------------------------------
# Feeds
# --------------------------------------------------------------------------

_RAW_CACHE: dict[str, bytes | None] = {}
_WARNINGS: list[str] = []


def warn(message: str) -> None:
    _WARNINGS.append(message)
    print(f"[gscan] {message}", file=sys.stderr)


def reset_run_state() -> None:
    """
    Clear the per-run feed cache and warnings.

    The cache exists so one feed listed under two sources is fetched once.
    That is correct within a run and badly wrong across runs - a long-lived
    process (serve.py) would keep serving the first scan's bytes forever.
    Call this before every scan that is not a fresh process.
    """
    _RAW_CACHE.clear()
    _WARNINGS.clear()


def parse_entry(node, is_atom: bool):
    if is_atom:
        title = node.findtext("a:title", "", ATOM)
        summary = node.findtext("a:summary", "", ATOM) or node.findtext("a:content", "", ATOM)
        link_node = node.find("a:link", ATOM)
        link = link_node.get("href", "") if link_node is not None else ""
        raw_date = node.findtext("a:published", "", ATOM) or node.findtext("a:updated", "", ATOM)
        guid = node.findtext("a:id", "", ATOM)
    else:
        title = node.findtext("title", "")
        summary = node.findtext("description", "")
        link = node.findtext("link", "")
        raw_date = node.findtext("pubDate", "") or node.findtext(DC_DATE, "")
        guid = node.findtext("guid", "") or link

    published = None
    if raw_date:
        dt = None
        try:
            dt = parsedate_to_datetime(raw_date)
        except (TypeError, ValueError):
            try:
                dt = datetime.fromisoformat(raw_date.strip().replace("Z", "+00:00"))
            except ValueError:
                dt = None
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            published = dt.astimezone(timezone.utc)

    return {
        "title": strip_tags(title),
        "summary": strip_tags(summary),
        "link": (link or "").strip(),
        "published": published,
        "guid": (guid or link or title or "").strip(),
    }


def parse_feed(payload: bytes):
    try:
        root = ET.fromstring(payload)
    except ET.ParseError:
        return None
    nodes = root.findall(".//item")
    is_atom = False
    if not nodes:
        nodes = root.findall(".//a:entry", ATOM)
        is_atom = True
    if not nodes:
        return None
    return [parse_entry(n, is_atom) for n in nodes]


_GOOGLE_LOCK = threading.Lock()


def http_get(url: str, timeout: int = 25):
    """
    Fetch a feed, backing off on 429.

    Google News rate-limits a burst of parallel queries, so those go one at a
    time behind a lock with a pause between them. Everything else runs free.
    """
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
        "Accept-Language": "el-GR,el;q=0.9,en;q=0.8",
    }
    throttled = "news.google.com" in url
    attempts, delay = (4, 3.0) if throttled else (2, 2.0)

    resp = None
    for attempt in range(attempts):
        if throttled:
            with _GOOGLE_LOCK:
                time.sleep(1.2)
                resp = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True)
        else:
            resp = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True)

        if resp.status_code != 429 or attempt == attempts - 1:
            return resp
        time.sleep(delay)
        delay *= 2.2
    return resp


def fetch_feed(source_id: str, url: str, timeout: int = 25):
    """Fetch and parse one feed. Returns (entries, status_string)."""
    if url in _RAW_CACHE:
        cached = _RAW_CACHE[url]
        if cached is None:
            return [], "cached-failure"
        return parse_feed(cached) or [], "cached"

    try:
        resp = http_get(url, timeout)
    except requests.RequestException as exc:
        _RAW_CACHE[url] = None
        warn(f"{source_id}: {type(exc).__name__} - feed unreachable")
        return [], f"error:{type(exc).__name__}"

    if resp.status_code != 200:
        _RAW_CACHE[url] = None
        warn(f"{source_id}: HTTP {resp.status_code} - feed not served")
        return [], f"http:{resp.status_code}"

    entries = parse_feed(resp.content)
    if entries is None:
        _RAW_CACHE[url] = None
        warn(f"{source_id}: response was not a parseable feed")
        return [], "not-a-feed"

    _RAW_CACHE[url] = resp.content

    newest = max((e["published"] for e in entries if e["published"]), default=None)
    if newest:
        age_days = (datetime.now(timezone.utc) - newest).days
        if age_days > STALE_WARN_DAYS:
            warn(f"{source_id}: STALE - newest item is {age_days} days old; the feed may be abandoned")
            return entries, f"stale:{age_days}d"
    return entries, "ok"


# --------------------------------------------------------------------------
# Aggregator handling (Google News)
# --------------------------------------------------------------------------

GNEWS_SUFFIX = re.compile(r"\s+-\s+([^-]{2,40})\s*$")
AGGREGATOR_HOSTS = ("news.google.com", "bing.com")


def is_aggregated(link: str) -> bool:
    return any(host in (link or "") for host in AGGREGATOR_HOSTS)


def tidy_aggregated(item: dict) -> dict:
    """
    Google News reports *index* time, not publication time, and appends the
    publisher to the headline. Mark the date approximate and pull the
    publisher out of the title.
    """
    if not is_aggregated(item["link"]):
        return item
    item["approx_date"] = True
    if "news.google.com" in item["link"]:
        match = GNEWS_SUFFIX.search(item["title"])
        if match:
            item["publisher"] = match.group(1).strip()
            item["title"] = item["title"][: match.start()].strip()
        item["summary"] = ""
    return item


def title_key(title: str) -> str:
    """Normalised headline, for spotting the same story arriving from two feeds."""
    return re.sub(r"[^a-z0-9Ͱ-Ͽἀ-῿]+", " ", fold(title)).strip()


# --------------------------------------------------------------------------
# Scan
# --------------------------------------------------------------------------

def load_config(path: str = CONFIG_PATH) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def load_state() -> dict:
    try:
        with open(STATE_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=STATE_TTL_DAYS)).isoformat()
    pruned = {k: v for k, v in state.items() if v >= cutoff}
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(pruned, fh)
    os.replace(tmp, STATE_PATH)


def parse_since(text: str) -> timedelta:
    match = re.fullmatch(r"\s*(\d+)\s*([hdw])\s*", text or "", re.IGNORECASE)
    if not match:
        raise argparse.ArgumentTypeError("use a form like 12h, 3d or 2w")
    value, unit = int(match.group(1)), match.group(2).lower()
    return {"h": timedelta(hours=value), "d": timedelta(days=value), "w": timedelta(weeks=value)}[unit]


def scan(config: dict, window: timedelta, check_only: bool = False):
    """Fetch every source and return (items, source_report)."""
    sources = config["sources"]
    econ_gate = compile_terms(config.get("economy_terms", []))
    greece_gate = compile_terms(config.get("greece_terms", []))
    foreign_gate = compile_terms(config.get("foreign_terms", []))
    excludes = compile_terms(config.get("exclude", []))
    topics = [(t["name"], compile_terms(t.get("any", []))) for t in config.get("topics", [])]

    cutoff = datetime.now(timezone.utc) - window
    report: dict[str, dict] = {}

    with ThreadPoolExecutor(max_workers=10) as pool:
        fetched = list(pool.map(lambda s: (s, *fetch_feed(s["id"], s["url"])), sources))

    merged: dict[str, dict] = {}

    for source, entries, status in fetched:
        kept = 0
        dropped_foreign = 0
        for entry in entries:
            if not entry["title"]:
                continue

            item = {
                "title": entry["title"],
                "summary": entry["summary"],
                "link": entry["link"],
                "published": entry["published"].isoformat() if entry["published"] else None,
                "source": source["id"],
                "publisher": source.get("publisher", source["id"]),
                "approx_date": False,
                "lang": source.get("lang", "el"),
            }
            item = tidy_aggregated(item)

            if entry["published"] and entry["published"] < cutoff:
                continue
            if item["approx_date"] and not entry["published"]:
                continue

            haystack = fold(item["title"] + " " + item["summary"])

            if matches(excludes, haystack):
                continue

            # Greek outlets flag foreign stories in the headline ("ΗΠΑ:", "Τουρκία:").
            # Drop those unless Greece is mentioned too - a tariff story that touches
            # Greece will say so, so the escape hatch keeps what matters.
            if not source.get("foreign_ok") and foreign_gate:
                if matches(foreign_gate, fold(item["title"])) and not matches(greece_gate, haystack):
                    dropped_foreign += 1
                    continue

            gate = source.get("gate", "econ")
            if gate == "econ" and not matches(econ_gate, haystack):
                continue
            if gate == "greece" and not matches(greece_gate, haystack):
                continue
            if gate == "greece+econ" and not (
                matches(greece_gate, haystack) and matches(econ_gate, haystack)
            ):
                continue

            # Topics are read off the HEADLINE, not the summary. Summaries carry
            # boilerplate - an energy site's standing blurb tagged unrelated
            # stories "Energy" until this was narrowed.
            folded_title = fold(item["title"])
            item["topics"] = [name for name, rx in topics if matches(rx, folded_title)]
            if not item["topics"]:
                item["topics"] = ["Other"]

            key = title_key(item["title"])
            if len(key) < 25:
                key = entry["guid"] or key

            existing = merged.get(key)
            if existing is None:
                item["seen_in"] = [source.get("publisher", source["id"])]
                merged[key] = item
                kept += 1
            else:
                pub = source.get("publisher", source["id"])
                if pub not in existing["seen_in"]:
                    existing["seen_in"].append(pub)
                for topic in item["topics"]:
                    if topic not in existing["topics"]:
                        existing["topics"].append(topic)
                # a publisher-direct hit beats an aggregator's guessed date
                if existing["approx_date"] and not item["approx_date"]:
                    existing["published"] = item["published"]
                    existing["link"] = item["link"]
                    existing["publisher"] = item["publisher"]
                    existing["approx_date"] = False

        report[source["id"]] = {
            "publisher": source.get("publisher", source["id"]),
            "status": status,
            "fetched": len(entries),
            "kept": kept,
            "foreign": dropped_foreign,
            "gate": source.get("gate", "econ"),
        }

    if check_only:
        return [], report

    # "Other" alone is noise; drop it when a real topic also matched
    for item in merged.values():
        if len(item["topics"]) > 1 and "Other" in item["topics"]:
            item["topics"].remove("Other")

    items = sorted(
        merged.values(),
        key=lambda i: ((i["published"] or "")[:10], not i["approx_date"], i["published"] or ""),
        reverse=True,
    )
    return items, report


def mark_new(items):
    """Flag items this run is seeing for the first time."""
    state = load_state()
    now = datetime.now(timezone.utc).isoformat()
    first_run = not state
    for item in items:
        key = item["link"] or item["title"]
        if key not in state:
            state[key] = now
        item["first_seen"] = state[key]
        item["is_new"] = (not first_run) and state[key] == now
    save_state(state)
    return items


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def build_payload(config, items, report, window):
    return {
        "generated": datetime.now(timezone.utc).isoformat(),
        "window_days": round(window.total_seconds() / 86400, 2),
        "title": config.get("title", "Greek economy watch"),
        "topics": [t["name"] for t in config.get("topics", [])] + ["Other"],
        "items": items,
        "sources": report,
        "warnings": _WARNINGS,
    }


ROBOTS_TXT = """# This board is published on a public URL but is not meant to be found
# through search. The page also carries a noindex meta tag.
User-agent: *
Disallow: /
"""


def write_output(payload, out_dir=OUT_DIR, template_path=TEMPLATE_PATH):
    os.makedirs(out_dir, exist_ok=True)

    with open(os.path.join(out_dir, "robots.txt"), "w", encoding="utf-8") as fh:
        fh.write(ROBOTS_TXT)

    data_path = os.path.join(out_dir, "data.json")
    with open(data_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))

    with open(template_path, encoding="utf-8") as fh:
        template = fh.read()
    page = template.replace(
        "__DATA_JSON__",
        json.dumps(payload, ensure_ascii=False).replace("</", "<\\/"),
    )
    index_path = os.path.join(out_dir, "index.html")
    with open(index_path, "w", encoding="utf-8") as fh:
        fh.write(page)
    return index_path, data_path


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def cmd_check(config):
    _, report = scan(config, timedelta(days=7), check_only=True)
    print(f"{'SOURCE':<22} {'GATE':<13} {'STATUS':<16} ITEMS")
    print("-" * 64)
    for source_id, row in report.items():
        print(f"{source_id:<22} {row['gate']:<13} {row['status']:<16} {row['fetched']:>5}")
    broken = [s for s, r in report.items() if r["status"] not in ("ok", "cached")]
    print(f"\n{len(report) - len(broken)}/{len(report)} sources healthy")
    if broken:
        print("needs attention: " + ", ".join(broken))
    return 0


def cmd_explain(config, headline):
    econ_gate = compile_terms(config.get("economy_terms", []))
    greece_gate = compile_terms(config.get("greece_terms", []))
    excludes = compile_terms(config.get("exclude", []))
    topics = [(t["name"], compile_terms(t.get("any", []))) for t in config.get("topics", [])]

    folded = fold(headline)
    print(f"headline : {headline}")
    print(f"folded   : {folded}\n")
    foreign_gate = compile_terms(config.get("foreign_terms", []))
    print(f"economy terms hit : {', '.join(matches(econ_gate, folded)) or '(none)'}")
    print(f"greece terms hit  : {', '.join(matches(greece_gate, folded)) or '(none)'}")
    print(f"foreign markers   : {', '.join(matches(foreign_gate, folded)) or '(none)'}")
    print(f"excluded by       : {', '.join(matches(excludes, folded)) or '(nothing)'}")
    hits = [name for name, rx in topics if matches(rx, folded)]
    print(f"topics            : {', '.join(hits) or 'Other'}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Scan Greek and international feeds for Greek-economy news.")
    parser.add_argument("--since", default="7d", help="how far back to look (12h, 3d, 2w). Default 7d.")
    parser.add_argument("--config", default=CONFIG_PATH)
    parser.add_argument("--template", default=TEMPLATE_PATH)
    parser.add_argument("--out", default=OUT_DIR)
    parser.add_argument("--no-summaries", action="store_true",
                        help="publish headlines and links only, dropping the feed summary text")
    parser.add_argument("--check", action="store_true", help="probe every feed and report, change nothing")
    parser.add_argument("--explain", metavar="HEADLINE", help="show how one headline would be classified")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass

    reset_run_state()
    config = load_config(args.config)

    if args.explain:
        return cmd_explain(config, args.explain)
    if args.check:
        return cmd_check(config)

    window = parse_since(args.since)
    items, report = scan(config, window)
    items = mark_new(items)
    if args.no_summaries:
        for item in items:
            item["summary"] = ""
    payload = build_payload(config, items, report, window)
    index_path, data_path = write_output(payload, args.out, args.template)

    if not args.quiet:
        fresh = sum(1 for i in items if i.get("is_new"))
        healthy = sum(1 for r in report.values() if r["status"] in ("ok", "cached"))
        print(f"[gscan] {len(items)} stories over {args.since} "
              f"({fresh} new since last run), {healthy}/{len(report)} sources healthy")
        print(f"[gscan] {index_path}")
        print(f"[gscan] {data_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
