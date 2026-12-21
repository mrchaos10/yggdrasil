"""News-derived events: the benchmark labels for Yggdrasil predictions.

Pipeline
  1. collect  : article metadata (title, URL, date, outlet) from GDELT and optional RSS feeds.
                Only metadata is stored, never article text.
  2. extract  : event type from a keyword lexicon, place from the ward gazetteer.
  3. dedupe   : one event per (type, ward, day window); many articles become evidence.
  4. corroborate with official records (BBMP drain grievances, CPCB readings) per ward-month.
  5. label    : ward x month labels with a weight that corrects for uneven media coverage.

Events are graph nodes (type 'event') linked to wards with OCCURRED_IN.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .cities import City, default_city
from .store import Graph, norm

GDELT_DOC = "https://api.gdeltproject.org/api/v2/doc/doc"
UA = {"User-Agent": "yggdrasil-graph/0.1 (+open data research)"}

# Event lexicon. Patterns run on the headline (lower-cased). Order matters: first match wins.
EVENT_TYPES: dict[str, list[str]] = {
    "waterlogging": [r"water-?logg", r"\bflood", r"inundat", r"submerg", r"rain(?:water)? (?:enters|entered)",
                     r"lake (?:overflow|breach)", r"drain overflow", r"knee-deep"],
    "tree_fall": [r"tree(?:s)? (?:fall|fell|fallen|uproot|collapse)", r"uprooted tree", r"branch(?:es)? fell"],
    "air_quality": [r"\baqi\b", r"air quality", r"air pollution", r"\bsmog\b", r"pm ?2\.5"],
    "heat": [r"heat ?wave", r"hottest", r"record (?:high )?temperature", r"heat stroke"],
    "water_shortage": [r"water (?:crisis|shortage|scarcity)", r"tanker", r"borewells? (?:dry|dried)"],
}
_COMPILED = {k: [re.compile(p, re.I) for p in v] for k, v in EVENT_TYPES.items()}

# Event-side terms per type; the place part comes from the City's news_terms.
GDELT_EVENT_TERMS = {
    "waterlogging": '(waterlogging OR flood OR flooded OR inundated)',
    "tree_fall": '("tree fall" OR uprooted OR "tree fell")',
    "air_quality": '("air quality" OR AQI OR pollution)',
    "heat": '(heatwave OR "heat wave" OR hottest)',
    "water_shortage": '("water crisis" OR "water shortage" OR tanker)',
}


def city_place_clause(city: City) -> str:
    """(Bengaluru OR Bangalore) style clause from a city's news terms."""
    terms = [f'"{t}"' if " " in t else t for t in city.news_terms]
    return f"({' OR '.join(terms)})" if len(terms) > 1 else terms[0]


def gdelt_queries(city: City | None = None) -> dict[str, str]:
    """GDELT query per event type for a city. Default city is Bengaluru (unchanged output)."""
    city = city or default_city()
    place = city_place_clause(city)
    return {etype: f"{place} {terms}" for etype, terms in GDELT_EVENT_TERMS.items()}


GDELT_QUERIES = gdelt_queries(default_city())

# Official signals that corroborate an event type in the same ward and month.
OFFICIAL_SIGNALS = {
    "waterlogging": ("grievances:%storm water%", "grievances:%drain%", "grievances:%flood%"),
    "tree_fall": ("grievances:%tree%", "grievances:%forest%"),
    "water_shortage": ("grievances:%water%",),
}


@dataclass
class Article:
    url: str
    title: str
    published: dt.date
    outlet: str
    language: str = ""
    source: str = "gdelt"


@dataclass
class Event:
    type: str
    ward_id: str
    date: dt.date
    articles: list[Article] = field(default_factory=list)

    @property
    def id(self) -> str:
        return f"event:{self.type}:{self.ward_id.split(':', 1)[-1]}:{self.date.isoformat()}"

    @property
    def outlets(self) -> set[str]:
        return {a.outlet for a in self.articles}


# ---------------- collect ----------------

class Throttle:
    """GDELT asks for at most one request every 5 seconds."""

    def __init__(self, gap: float = 6.0):
        self.gap, self.last = gap, 0.0

    def wait(self):
        delay = self.gap - (time.monotonic() - self.last)
        if delay > 0:
            time.sleep(delay)
        self.last = time.monotonic()


def _get(url: str, throttle: Throttle, tries: int = 4) -> bytes:
    for attempt in range(tries):
        throttle.wait()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == tries - 1:
                raise
            time.sleep(15 * (attempt + 1))
    raise RuntimeError("unreachable")


def parse_gdelt(payload: bytes | str) -> list[Article]:
    text = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else payload
    if not text.strip().startswith("{"):
        return []
    out = []
    for a in json.loads(text).get("articles", []):
        sd = a.get("seendate", "")
        try:
            day = dt.datetime.strptime(sd[:8], "%Y%m%d").date()
        except ValueError:
            continue
        out.append(Article(a.get("url", ""), a.get("title", ""), day, a.get("domain", ""),
                           a.get("language", ""), "gdelt"))
    return out


def fetch_gdelt(start: dt.date, end: dt.date, throttle: Throttle | None = None,
                types: list[str] | None = None, city: City | None = None) -> list[Article]:
    """GDELT returns at most 250 articles per query, so walk the period in 30-day windows."""
    throttle = throttle or Throttle()
    queries = gdelt_queries(city)
    out: list[Article] = []
    for etype in types or list(queries):
        cur = start
        while cur < end:
            nxt = min(cur + dt.timedelta(days=30), end)
            q = urllib.parse.urlencode({
                "query": queries[etype], "mode": "artlist", "format": "json", "maxrecords": "250",
                "startdatetime": cur.strftime("%Y%m%d000000"), "enddatetime": nxt.strftime("%Y%m%d235959")})
            out.extend(parse_gdelt(_get(f"{GDELT_DOC}?{q}", throttle)))
            cur = nxt + dt.timedelta(days=1)
    return out


def parse_rss(payload: bytes, outlet: str) -> list[Article]:
    out = []
    root = ET.fromstring(payload)
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = item.findtext("pubDate") or ""
        try:
            day = dt.datetime.strptime(pub[5:16], "%d %b %Y").date()
        except ValueError:
            continue
        out.append(Article(link, title, day, outlet, "", "rss"))
    return out


# ---------------- extract ----------------

def classify(title: str) -> str | None:
    for etype, pats in _COMPILED.items():
        if any(p.search(title) for p in pats):
            return etype
    return None


class Gazetteer:
    """Ward-name matcher. Longest names first so 'HSR Layout' beats 'Layout'."""

    def __init__(self, wards: list[tuple[str, str]], aliases: dict[str, str] | None = None):
        entries = []
        for wid, name in wards:
            key = name.lower().strip()
            if len(norm(key)) >= 4:  # avoid matching very short names everywhere
                entries.append((key, wid))
        for alias, wid in (aliases or {}).items():
            entries.append((alias.lower(), wid))
        entries.sort(key=lambda e: -len(e[0]))
        self.entries = [(re.compile(r"\b" + re.escape(k).replace(r"\ ", r"[\s-]+") + r"\b", re.I), w)
                        for k, w in entries]

    def find(self, text: str) -> list[str]:
        hits, taken = [], []
        for pat, wid in self.entries:
            for m in pat.finditer(text):
                if any(m.start() < e and s < m.end() for s, e in taken):
                    continue  # already covered by a longer name
                taken.append((m.start(), m.end()))
                if wid not in hits:
                    hits.append(wid)
        return hits


def extract(articles: list[Article], gaz: Gazetteer) -> list[tuple[str, str, Article]]:
    """(event_type, ward_id, article) for each article that names a ward and an event."""
    out = []
    for a in articles:
        etype = classify(a.title)
        if not etype:
            continue
        for wid in gaz.find(a.title):
            out.append((etype, wid, a))
    return out


# ---------------- dedupe ----------------

def dedupe(mentions: list[tuple[str, str, Article]], window_days: int = 2) -> list[Event]:
    """Merge mentions of the same type and ward within window_days into one event."""
    by_key: dict[tuple[str, str], list[Article]] = defaultdict(list)
    for etype, wid, a in mentions:
        by_key[(etype, wid)].append(a)
    events: list[Event] = []
    for (etype, wid), arts in by_key.items():
        arts.sort(key=lambda a: a.published)
        seen_urls: set[str] = set()
        cur: Event | None = None
        for a in arts:
            if a.url in seen_urls:
                continue
            seen_urls.add(a.url)
            if cur and (a.published - cur.articles[-1].published).days <= window_days:
                cur.articles.append(a)
            else:
                cur = Event(etype, wid, a.published, [a])
                events.append(cur)
    return events


# ---------------- corroborate + label ----------------

def official_hits(con: sqlite3.Connection, etype: str, ward_id: str, year_month: str) -> float:
    """Official records of the same kind in the same ward and month (e.g. drain grievances)."""
    pats = OFFICIAL_SIGNALS.get(etype)
    if not pats:
        return 0.0
    q = " OR ".join("lower(metric) LIKE ?" for _ in pats)
    row = con.execute(f"SELECT COALESCE(SUM(value),0) FROM metrics WHERE node_id=? AND ({q}) AND period=?",
                      (ward_id, *pats, year_month)).fetchone()
    return float(row[0] or 0)


def coverage(articles: list[Article], gaz: Gazetteer) -> dict[str, int]:
    """How often each ward appears in any Bengaluru news we collected (event or not)."""
    c: dict[str, int] = defaultdict(int)
    for a in articles:
        for w in gaz.find(a.title):
            c[w] += 1
    return c


def label_weight(n_outlets: int, ward_coverage: int, corroborated: bool, median_coverage: float) -> float:
    """Confidence weight in (0, 1].

    - more independent outlets -> stronger evidence (diminishing returns)
    - official corroboration -> strong boost
    - wards the media cover heavily are down-weighted so the model does not learn
      'flooding happens where journalists are'
    """
    evidence = 1 - math.exp(-0.7 * n_outlets)
    if corroborated:
        evidence = max(evidence, 0.8)
    damp = math.sqrt(max(median_coverage, 1) / max(ward_coverage, 1))
    return round(min(1.0, evidence * min(1.5, damp)), 3)


def store_events(g: Graph, events: list[Event], cov: dict[str, int]) -> int:
    con = g.db
    med = sorted(cov.values())[len(cov) // 2] if cov else 1
    for e in events:
        corro = official_hits(con, e.type, e.ward_id, e.date.strftime("%Y-%m")) > 0
        w = label_weight(len(e.outlets), cov.get(e.ward_id, 1), corro, med)
        evidence = [{"title": a.title[:200], "url": a.url, "outlet": a.outlet,
                     "date": a.published.isoformat(), "source": a.source} for a in e.articles[:25]]
        g.add_node(e.id, "event", f"{e.type} in {e.ward_id} on {e.date}", None,
                   {"event_type": e.type, "date": e.date.isoformat(), "n_articles": len(e.articles),
                    "n_outlets": len(e.outlets), "official_corroboration": corro, "label_weight": w,
                    "evidence": evidence}, "news_events")
        g.add_edge(e.id, e.ward_id, "OCCURRED_IN", {"date": e.date.isoformat()}, "news_events")
    g.commit()
    return len(events)


def ward_month_labels(con: sqlite3.Connection, etype: str) -> dict[tuple[str, str], float]:
    """{(ward_id, 'YYYY-MM'): weight} — max weight of that type's events in the month."""
    out: dict[tuple[str, str], float] = {}
    for r in con.execute(
            "SELECT e.dst, json_extract(n.props,'$.date'), json_extract(n.props,'$.label_weight') "
            "FROM nodes n JOIN edges e ON e.src=n.id AND e.rel='OCCURRED_IN' "
            "WHERE n.type='event' AND json_extract(n.props,'$.event_type')=?", (etype,)):
        key = (r[0], r[1][:7])
        out[key] = max(out.get(key, 0.0), float(r[2]))
    return out


def run(db_path: str, start: dt.date, end: dt.date, rss: dict[str, str] | None = None,
        cache: Path | None = None, city: City | None = None) -> dict:
    city = city or default_city()
    if city.id != default_city().id:
        # Only Bengaluru has ward-level data, and events are placed by ward name.
        raise RuntimeError(f"News events need ward-level data; none is loaded for {city.name}. "
                           "Only Bengaluru has wards so far (use --print-queries to see the search terms).")
    g = Graph(db_path)
    wards = [(r["id"], r["name"]) for r in g.nodes("ward")]
    if not wards:
        raise RuntimeError("Load wards first (python -m ygg.build)")
    gaz = Gazetteer(wards)
    articles: list[Article] = []
    if cache and cache.exists():
        articles = [Article(a["url"], a["title"], dt.date.fromisoformat(a["published"]), a["outlet"],
                            a.get("language", ""), a.get("source", "gdelt"))
                    for a in json.loads(cache.read_text())]
    else:
        articles = fetch_gdelt(start, end, city=city)
        for outlet, url in (rss or {}).items():
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                    articles.extend(parse_rss(r.read(), outlet))
            except Exception as e:
                print(f"rss {outlet}: {e}", file=sys.stderr)
        if cache:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps([{**a.__dict__, "published": a.published.isoformat()} for a in articles]))
    events = dedupe(extract(articles, gaz))
    n = store_events(g, events, coverage(articles, gaz))
    by_type = defaultdict(int)
    for e in events:
        by_type[e.type] += 1
    g.close()
    return {"articles": len(articles), "events": n, "by_type": dict(by_type)}


def main(argv: list[str]) -> int:
    """python -m ygg.events [DAYS] [--city ID] [--print-queries]"""
    import argparse
    import os

    from .cities import get_city

    ap = argparse.ArgumentParser(prog="python -m ygg.events")
    ap.add_argument("days", nargs="?", type=int, default=365)
    ap.add_argument("--city", default=default_city().id, help="city id from ygg.cities (default bengaluru)")
    ap.add_argument("--print-queries", action="store_true", help="print the GDELT queries and exit")
    args = ap.parse_args(argv)
    city = get_city(args.city)
    if args.print_queries:
        print(json.dumps(gdelt_queries(city), indent=2))
        return 0
    db = os.environ.get("YGG_DB", "data/bengaluru.db")
    end = dt.date.today()
    start = end - dt.timedelta(days=args.days)
    # Bengaluru keeps the original cache filename; other cities get a city prefix.
    tag = "" if city.id == default_city().id else f"{city.id}-"
    cache = Path(os.environ.get("YGG_DATA", "data")) / "raw" / "news" / f"articles-{tag}{start}-{end}.json"
    print(json.dumps(run(db, start, end, cache=cache, city=city), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
