#!/usr/bin/env python3
"""Write docs/graph.html: one self-contained viewer for the Yggdrasil graph.

Usage:
    python tools/make_graph_html.py [--db data/bengaluru.db] [--out docs/graph.html]

Reads the SQLite graph (default: $YGG_DB, else data/bengaluru.db) and writes a single
HTML file with inline CSS and JavaScript. The page makes no network requests.
Standard library plus shapely (only used to place a ward whose lon/lat is missing).
Runs on CPU in a few seconds.
"""
from __future__ import annotations

import argparse
import html
import json
import math
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DISCLAIMER = "Curated by AI so take it with a pinch of salt."
VB_W = 1000.0          # ward map and schema map use a 1000-unit wide viewBox
VB_PAD = 14.0
CORP_COLOURS = ["#0072B2", "#E69F00", "#009E73", "#CC79A7", "#D55E00"]  # Okabe-Ito, colour-blind safe
AQI_CITIES = ("Bengaluru", "Bangalore")

# Schema nodes: type, short label, description, id convention, hand-laid centre (x, y).
SCHEMA_TYPES = [
    ("state", "State / UT", "States and union territories from the registry and LGD. Census codes where LGD gives them.",
     "state:<slug of state or UT name>", 110, 90),
    ("district", "District", "Census 2011 districts (2011 boundaries) with their Census state codes.",
     "district:<census state>-<census district>", 110, 250),
    ("city", "City", "Registry cities: curated names and approximate centres. Not a government dataset.",
     "city:<registry id>", 360, 170),
    ("aqi_station", "AQI station", "CPCB real-time air-quality stations. Props: state, city, last_update. Metrics are hourly pollutant snapshots.",
     "aqi_station:<slug of station name>", 640, 150),
    ("corporation", "Corporation", "The five GBA corporations (Central, East, North, South, West).",
     "corporation:<slug>", 330, 380),
    ("ward", "Ward", "369 GBA wards (Dec 2025 delimitation). Polygons are in the DB; this viewer uses centroids only.",
     "ward:<corporation slug>-<ward no>", 560, 380),
    ("zone", "Zone", "The ten GBA zones.", "zone:<corporation slug>-<zone slug>", 560, 540),
    ("rain_gauge", "Rain gauge", "KSNDMC rain gauges in Bengaluru districts. The source has no coordinates, so no geometry and no edges.",
     "rain_gauge:<gauge id>", 900, 90),
    ("weather_station", "Weather station", "KSNDMC weather stations (daily max and min temperature). No coordinates, no edges.",
     "weather_station:<slug of station name>", 900, 250),
    ("event", "Event", "News events linked to a ward with OCCURRED_IN. Loader exists; no events in this build.",
     "event:<type>:<date>:<ward>", 760, 370),
    ("school", "School", "UDISE+ school profiles and facilities. Loader exists; source not held in this build.",
     "school:<slug of name>-<i>", 900, 440),
    ("police_station", "Police station", "Police stations, outposts and traffic stations. Loader exists; source not held in this build.",
     "police_station:<slug of name>-<i>", 760, 530),
    ("health_centre", "Health centre", "Urban public health centres. Loader exists; source not held in this build.",
     "health_centre:<slug of name>-<i>", 110, 540),
    ("drain", "Drain", "Stormwater drain segments (primary, secondary, tertiary). Loader exists; source not held in this build.",
     "drain:<class>:<slug><i>", 330, 560),
]

# Schema relations: source type, relation, target type. Planned ones have zero rows until a loader runs.
SCHEMA_EDGES = [
    ("district", "LOCATED_IN", "state"),
    ("city", "LOCATED_IN", "state"),
    ("city", "LOCATED_IN", "district"),
    ("aqi_station", "LOCATED_IN", "city"),
    ("aqi_station", "LOCATED_IN", "state"),
    ("aqi_station", "LOCATED_IN", "ward"),
    ("ward", "LOCATED_IN", "corporation"),
    ("ward", "LOCATED_IN", "zone"),
    ("ward", "ADJACENT_TO", "ward"),
    ("drain", "CROSSES", "ward"),
    ("event", "OCCURRED_IN", "ward"),
    ("school", "LOCATED_IN", "ward"),
    ("police_station", "LOCATED_IN", "ward"),
    ("health_centre", "LOCATED_IN", "ward"),
]

DESCRIPTIONS = {t[0]: t[2] for t in SCHEMA_TYPES}
IDCONV = {t[0]: t[3] for t in SCHEMA_TYPES}
LABELS = {t[0]: t[1] for t in SCHEMA_TYPES}

# Units from docs/graph-model.md (Metrics section).
UNITS = {
    "population": "persons", "population_male": "persons", "population_female": "persons",
    "population_0_6": "persons", "population_sc": "persons", "population_st": "persons",
    "population_rural": "persons", "population_urban": "persons",
    "literates": "persons", "literates_male": "persons", "literates_female": "persons",
    "literacy_rate_7plus_pct": "percent", "households": "households",
    "workers": "persons", "workers_male": "persons", "workers_female": "persons",
    "main_workers": "persons", "marginal_workers": "persons", "non_workers": "persons",
    "population_density_per_km2": "persons per km2",
    "road_accidents": "count", "road_accident_deaths": "persons killed",
    "schools": "count", "school_enrolments": "count", "school_teachers": "count",
    "pupil_teacher_ratio": "pupils per teacher", "schools_zero_enrolment": "count",
    "rain_mm": "mm", "tmax": "deg C (assumed)", "tmin": "deg C (assumed)",
    "trees": "count", "trees_per_km2": "count per km2",
}


def unit_for(metric: str) -> str:
    if metric.startswith("aqi:"):
        return "pollutant average as published by CPCB"
    return UNITS.get(metric, "see docs/graph-model.md")


def open_db(path: Path) -> sqlite3.Connection:
    if not path.exists():
        sys.exit(f"DB not found: {path}. Build it with: YGG_DB={path} python -m ygg.build")
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def fallback_point(lon, lat, wkt):
    if lon is not None and lat is not None:
        return float(lon), float(lat)
    if wkt:
        from shapely import wkt as shp_wkt  # only needed when the DB lacks a representative point
        p = shp_wkt.loads(wkt).representative_point()
        return p.x, p.y
    return None, None


def num(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def build_data(con: sqlite3.Connection) -> dict:
    # Dataset provenance
    ds_rows = con.execute("SELECT id, title, publisher, licence, loaded_at FROM datasets ORDER BY id").fetchall()
    datasets = {r[0]: {"title": r[1] or r[0], "publisher": r[2] or "", "licence": r[3] or "", "loaded_at": r[4] or ""}
                for r in ds_rows}
    build_date = max((r[4] for r in ds_rows if r[4]), default="unknown")

    type_count = dict(con.execute("SELECT type, COUNT(*) FROM nodes GROUP BY type").fetchall())
    type_example = {}
    for t, name in con.execute("SELECT type, MIN(name) FROM nodes GROUP BY type"):
        type_example[t] = name
    type_ds: dict[str, list[str]] = {}
    for t, ds in con.execute("SELECT DISTINCT type, dataset FROM nodes WHERE dataset IS NOT NULL ORDER BY type, dataset"):
        type_ds.setdefault(t, []).append(ds)
    type_metrics: dict[str, list] = {}
    for t, m, p, n in con.execute(
        "SELECT n.type, m.metric, m.period, COUNT(*) FROM metrics m JOIN nodes n ON n.id = m.node_id "
        "GROUP BY n.type, m.metric, m.period ORDER BY n.type, m.metric, m.period"):
        type_metrics.setdefault(t, []).append([m, p, unit_for(m), n])

    edge_counts: dict[tuple, int] = {}
    for s, r, d, n in con.execute(
        "SELECT a.type, e.rel, b.type, COUNT(*) FROM edges e JOIN nodes a ON a.id = e.src "
        "JOIN nodes b ON b.id = e.dst GROUP BY a.type, e.rel, b.type"):
        edge_counts[(s, r, d)] = n

    known = {t[0] for t in SCHEMA_TYPES}
    unknown = sorted(set(type_count) - known)
    if unknown:
        print(f"note: node types not in the schema view (not drawn): {', '.join(unknown)}", file=sys.stderr)

    types = []
    for t, label, desc, idc, x, y in SCHEMA_TYPES:
        n = type_count.get(t, 0)
        types.append({
            "t": t, "label": label, "desc": desc, "idc": idc, "x": x, "y": y,
            "count": n, "planned": n == 0,
            "datasets": [f"{d} ({datasets.get(d, {}).get('title', d)})" for d in type_ds.get(t, [])],
            "metrics": type_metrics.get(t, []),
            "example": type_example.get(t) or "",
        })

    edges = []
    seen = set()
    all_triples = list(SCHEMA_EDGES) + [k for k in edge_counts if k not in SCHEMA_EDGES]
    for s, r, d in all_triples:
        if (s, r, d) in seen or s not in known or d not in known:
            continue
        seen.add((s, r, d))
        n = edge_counts.get((s, r, d), 0)
        if r == "ADJACENT_TO":
            label = f"ADJACENT_TO {n // 2:,} pairs"
        elif n == 0:
            label = f"{r} (no data yet)"
        else:
            label = f"{r} {n:,}"
        edges.append({"s": s, "r": r, "d": d, "count": n, "label": label,
                      "planned": n == 0, "loop": s == d})

    # Wards
    rows = con.execute("SELECT id, name, lon, lat, wkt, props FROM nodes WHERE type='ward' ORDER BY id").fetchall()
    corp_of, zone_of = {}, {}
    for src, name in con.execute(
        "SELECT e.src, n.name FROM edges e JOIN nodes n ON n.id = e.dst "
        "WHERE e.rel='LOCATED_IN' AND n.type='corporation'"):
        corp_of[src] = name
    for src, name in con.execute(
        "SELECT e.src, n.name FROM edges e JOIN nodes n ON n.id = e.dst "
        "WHERE e.rel='LOCATED_IN' AND n.type='zone'"):
        zone_of[src] = name
    pop_of = {nid: num(v) for nid, v in con.execute(
        "SELECT node_id, value FROM metrics WHERE metric='population' AND period='2011'")}

    corp_names = sorted({corp_of[r[0]] for r in rows if r[0] in corp_of} | set(corp_of.values()))
    corp_index = {c: i for i, c in enumerate(corp_names)}
    wards_raw = []
    for nid, name, lon, lat, wkt, props in rows:
        lon, lat = fallback_point(lon, lat, wkt)
        if lon is None:
            continue
        p = json.loads(props or "{}")
        pop = pop_of.get(nid)
        if pop is None:
            pop = num(p.get("TOT_P"))
        wards_raw.append({"id": nid, "name": name or nid, "no": str(p.get("ward_no", "")),
                          "lon": lon, "lat": lat, "pop": pop, "area": num(p.get("area_km2")),
                          "corp": corp_of.get(nid), "zone": zone_of.get(nid) or ""})

    # Projection: equirectangular with cos(latitude) correction, fitted to the viewBox width.
    if wards_raw:
        lons = [w["lon"] for w in wards_raw]
        lats = [w["lat"] for w in wards_raw]
        lon_min, lon_max, lat_min, lat_max = min(lons), max(lons), min(lats), max(lats)
    else:
        lon_min, lon_max, lat_min, lat_max = 0.0, 1.0, 0.0, 1.0
    kx = math.cos(math.radians((lat_min + lat_max) / 2))
    span_x = max((lon_max - lon_min) * kx, 1e-9)
    span_y = max(lat_max - lat_min, 1e-9)
    scale = (VB_W - 2 * VB_PAD) / span_x
    vb_h = round(span_y * scale + 2 * VB_PAD, 1)

    def proj(lon, lat):
        return (round(VB_PAD + (lon - lon_min) * kx * scale, 1),
                round(VB_PAD + (lat_max - lat) * scale, 1))

    max_pop = max([w["pop"] for w in wards_raw if w["pop"]] or [1.0])
    index = {}
    wards = []
    for i, w in enumerate(wards_raw):
        index[w["id"]] = i
        x, y = proj(w["lon"], w["lat"])
        r = 2.2 + 8.5 * math.sqrt((w["pop"] or 0) / max_pop)
        wards.append({"id": w["id"], "n": w["name"], "no": w["no"],
                      "c": corp_index.get(w["corp"], -1), "z": w["zone"],
                      "p": round(w["pop"]) if w["pop"] is not None else None,
                      "a": round(w["area"], 3) if w["area"] is not None else None,
                      "x": x, "y": y, "r": round(r, 2), "nb": []})

    pairs = set()
    for s, d in con.execute("SELECT src, dst FROM edges WHERE rel='ADJACENT_TO'"):
        if s in index and d in index and s != d:
            a, b = index[s], index[d]
            pairs.add((min(a, b), max(a, b)))
    for a, b in sorted(pairs):
        wards[a]["nb"].append(b)
        wards[b]["nb"].append(a)
    for w in wards:
        w["nb"].sort()

    # AQI stations inside the Bengaluru view
    aqi = []
    for nid, name, lon, lat, props in con.execute(
            "SELECT id, name, lon, lat, props FROM nodes WHERE type='aqi_station'"):
        p = json.loads(props or "{}")
        if p.get("city") not in AQI_CITIES or lon is None or lat is None:
            continue
        vals: dict[str, float] = {}
        for metric, period, value in con.execute(
                "SELECT metric, period, value FROM metrics WHERE node_id=? AND metric LIKE 'aqi:%' "
                "ORDER BY period", (nid,)):
            vals[metric[4:]] = value  # ORDER BY period: later snapshots overwrite earlier ones
        x, y = proj(lon, lat)
        aqi.append({"n": name, "x": x, "y": y, "upd": p.get("last_update", ""), "v": vals})

    edges_idx = []
    seen_pairs = set()
    for w_i, w in enumerate(wards):
        for j in w["nb"]:
            key = (min(w_i, j), max(w_i, j))
            if key not in seen_pairs:
                seen_pairs.add(key)
                edges_idx.append([key[0], key[1]])

    corps = []
    for i, c in enumerate(corp_names):
        corps.append({"n": c, "col": CORP_COLOURS[i % len(CORP_COLOURS)],
                      "wards": sum(1 for w in wards if w["c"] == i)})

    used = {d for lst in type_ds.values() for d in lst}
    return {
        "build": build_date,
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "vb": [VB_W, vb_h],
        "schema": {"types": types, "edges": edges},
        "counts": {
            "nodes": sum(type_count.values()),
            "edges": con.execute("SELECT COUNT(*) FROM edges").fetchone()[0],
            "metrics": con.execute("SELECT COUNT(*) FROM metrics").fetchone()[0],
        },
        "corps": corps,
        "wards": wards,
        "edges": edges_idx,
        "aqi": aqi,
        "datasets": {k: v for k, v in datasets.items() if k in used},
    }


def provenance_html(d: dict) -> str:
    items = []
    for k, v in sorted(d["datasets"].items()):
        items.append(
            "<li><strong>{}</strong> ({}). Publisher: {}. Licence: {}. Loaded: {}.</li>".format(
                html.escape(k), html.escape(v["title"]), html.escape(v["publisher"] or "n/a"),
                html.escape(v["licence"] or "n/a"), html.escape(v["loaded_at"] or "n/a")))
    return (
        "<h2>Data provenance</h2>"
        f"<p>Database build date: <time>{html.escape(d['build'])}</time>. "
        f"Page generated: <time>{html.escape(d['generated'])}</time> by tools/make_graph_html.py. "
        f"Graph: {d['counts']['nodes']:,} nodes, {d['counts']['edges']:,} edges, "
        f"{d['counts']['metrics']:,} metric values.</p>"
        "<ul>" + "".join(items) + "</ul>"
        "<p>Ward and corporation geometry comes from the GBA 2025 KML files; ward population is the "
        "2011 Census figure carried on the ward node. CPCB AQI readings are a single hourly snapshot. "
        "Ward points are centroids, not polygons, and map positions are approximate.</p>"
    )


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Yggdrasil graph: schema and Bengaluru wards</title>
<style>
:root {
  --bg: #fbfbf9; --fg: #1d1f23; --muted: #555b66; --line: #8b929c; --panel: #ffffff;
  --accent: #0a5ea8; --focus: #b04a00; --dash: #7a808a; --aqi: #1d1f23;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #14161a; --fg: #eceef2; --muted: #b3bac6; --line: #6b7380; --panel: #1d2026;
    --accent: #7ab8ef; --focus: #f0a050; --dash: #8a909c; --aqi: #eceef2;
  }
}
* { box-sizing: border-box; }
body { margin: 0; font: 15px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--fg); }
header, main, footer { max-width: 1180px; margin: 0 auto; padding: 0 16px; }
header { padding-top: 20px; }
h1 { font-size: 1.6rem; margin: 0 0 4px; }
h2 { font-size: 1.15rem; margin: 0 0 6px; }
.lede, .muted { color: var(--muted); }
code { font-size: .92em; }
.skip { position: absolute; left: -999px; }
.skip:focus { left: 8px; top: 8px; background: var(--panel); padding: 4px 8px; }
button, input, label { font: inherit; }
:focus-visible { outline: 3px solid var(--focus); outline-offset: 2px; }
.tabs { display: flex; gap: 4px; border-bottom: 1px solid var(--line); margin-top: 12px; }
.tabs [role=tab] { background: none; border: 1px solid transparent; border-bottom: 0; padding: 8px 14px; color: var(--muted); cursor: pointer; border-radius: 8px 8px 0 0; }
.tabs [role=tab][aria-selected=true] { color: var(--fg); border-color: var(--line); background: var(--panel); }
.panel[hidden] { display: none; }
.split { display: grid; grid-template-columns: minmax(0, 1fr) 300px; gap: 16px; margin-top: 14px; align-items: start; }
@media (max-width: 800px) { .split { grid-template-columns: 1fr; } }
.stage, .mapwrap { position: relative; margin: 0; background: var(--panel); border: 1px solid var(--line); border-radius: 10px; overflow: hidden; }
svg { display: block; width: 100%; height: auto; }
#map { touch-action: none; cursor: grab; user-select: none; }
#map.grabbing { cursor: grabbing; }
.detail { background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 12px 14px; min-height: 180px; }
.detail dl { display: grid; grid-template-columns: auto 1fr; gap: 2px 12px; margin: 8px 0; font-size: .92em; }
.detail dt { color: var(--muted); }
.detail dd { margin: 0; }
.detail table { border-collapse: collapse; width: 100%; font-size: .85em; margin-top: 6px; }
.detail th, .detail td { text-align: left; border-bottom: 1px solid var(--line); padding: 3px 4px; vertical-align: top; }
.detail ul.nb { list-style: none; padding: 0; margin: 6px 0 0; max-height: 220px; overflow: auto; }
.detail ul.nb button { background: none; border: 0; color: var(--accent); cursor: pointer; padding: 1px 0; text-align: left; }
.toolbar { display: flex; flex-wrap: wrap; gap: 10px 14px; align-items: center; margin-top: 14px; }
.toolbar input[type=search] { padding: 5px 8px; border: 1px solid var(--line); border-radius: 6px; background: var(--panel); color: var(--fg); min-width: 220px; }
.toolbar button { padding: 5px 10px; border: 1px solid var(--line); border-radius: 6px; background: var(--panel); color: var(--fg); cursor: pointer; }
.chk { display: inline-flex; gap: 6px; align-items: center; }
#status { min-height: 1.2em; }
/* schema */
.box { fill: var(--panel); stroke: var(--line); stroke-width: 1.4; }
.node { cursor: pointer; }
.node:hover .box, .node:focus .box { stroke: var(--accent); }
.node.sel .box { stroke: var(--accent); stroke-width: 2.6; }
.node.planned .box { fill: none; stroke: var(--dash); stroke-dasharray: 6 4; }
.node.planned text { fill: var(--dash); }
.nlab { font-size: 14px; font-weight: 600; fill: var(--fg); }
.ncount { font-size: 12px; fill: var(--muted); }
.edge { fill: none; stroke: var(--line); stroke-width: 1.5; }
.edge.planned { stroke-dasharray: 6 5; stroke: var(--dash); }
.elab { font-size: 12px; fill: var(--muted); paint-order: stroke; stroke: var(--bg); stroke-width: 4px; stroke-linejoin: round; text-anchor: middle; }
/* ward map */
.wnode { cursor: pointer; stroke: var(--bg); stroke-width: .8; }
.wnode:focus { outline: none; stroke: var(--focus); stroke-width: 2.2; }
.wedge { stroke: var(--line); stroke-width: .6; opacity: .55; fill: none; }
.wedge.hl { stroke: var(--accent); stroke-width: 1.6; opacity: 1; }
.has-sel .wnode:not(.sel):not(.nb) { opacity: .2; }
.has-sel .wedge:not(.hl) { opacity: .07; }
.wnode.sel { stroke: var(--fg); stroke-width: 2.4; }
.wnode.nb { stroke: var(--fg); stroke-width: 1.4; }
.aqi { fill: var(--aqi); stroke: var(--bg); stroke-width: .8; cursor: default; }
.tip { position: absolute; transform: translate(-50%, -100%); pointer-events: none; background: var(--panel); color: var(--fg); border: 1px solid var(--line); border-radius: 8px; padding: 6px 9px; font-size: .85em; max-width: 260px; box-shadow: 0 2px 8px rgb(0 0 0 / .18); z-index: 2; }
.legend { display: flex; flex-wrap: wrap; gap: 8px 18px; margin: 12px 0 4px; font-size: .9em; }
.legend .sw { display: inline-block; width: 12px; height: 12px; border-radius: 50%; margin-right: 6px; vertical-align: -1px; }
.legend .dia { display: inline-block; width: 10px; height: 10px; background: var(--aqi); transform: rotate(45deg); margin-right: 8px; vertical-align: 0; }
footer { margin-top: 26px; padding-bottom: 28px; border-top: 1px solid var(--line); font-size: .9em; }
.disclaimer { font-style: italic; color: var(--muted); }
footer ul { padding-left: 18px; }
footer li { margin: 3px 0; }
</style>
</head>
<body>
<a class="skip" href="#main">Skip to content</a>
<header>
  <h1>Yggdrasil graph</h1>
  <p class="lede">Two views of the SQLite property graph written by <code>python -m ygg.build</code>. The Schema view shows the model with live counts. The Bengaluru wards view shows the real ward graph.</p>
  <noscript><p><strong>This page needs JavaScript for the interactive views.</strong> The provenance text below still renders.</p></noscript>
</header>
<main id="main">
  <div class="tabs" role="tablist" aria-label="Views">
    <button type="button" role="tab" id="tab-schema" aria-controls="panel-schema" aria-selected="true" tabindex="0">Schema</button>
    <button type="button" role="tab" id="tab-wards" aria-controls="panel-wards" aria-selected="false" tabindex="-1">Bengaluru wards</button>
  </div>

  <section id="panel-schema" class="panel" role="tabpanel" aria-labelledby="tab-schema">
    <div class="split">
      <div class="stage">
        <svg id="schema-svg" viewBox="0 0 1000 620" role="img" aria-labelledby="schema-title">
          <title id="schema-title">Graph model: node types and relations with counts from the database</title>
        </svg>
      </div>
      <aside id="type-detail" class="detail" aria-live="polite">
        <h2>Node types and relations</h2>
        <p>Select a node type (click, or Tab to it and press Enter) to see its description, source dataset, id convention and metrics with units.</p>
        <p class="muted">Dashed boxes and lines have no data in this build. Lines show relations with their counts.</p>
      </aside>
    </div>
  </section>

  <section id="panel-wards" class="panel" role="tabpanel" aria-labelledby="tab-wards" hidden>
    <div class="toolbar">
      <label>Find ward <input id="q" type="search" list="wardlist" autocomplete="off" placeholder="e.g. Vinayaka Layout"></label>
      <datalist id="wardlist"></datalist>
      <label class="chk"><input type="checkbox" id="aqi-toggle"> Show AQI stations (<span id="aqi-n">0</span>)</label>
      <button type="button" id="reset">Reset view</button>
      <button type="button" id="clear">Clear selection</button>
      <span id="status" role="status" class="muted"></span>
    </div>
    <div class="split">
      <div class="mapwrap" id="mapwrap">
        <svg id="map" viewBox="0 0 1000 %%MAP_H%%" role="application" aria-label="Ward graph. Tab moves between wards, Enter selects, Escape clears. Drag to pan, mouse wheel to zoom.">
        </svg>
        <div id="tip" class="tip" role="tooltip" hidden></div>
      </div>
      <aside id="ward-detail" class="detail" aria-live="polite"></aside>
    </div>
    <div class="legend" id="legend" aria-label="Legend"></div>
    <p class="muted">Circle area is proportional to ward population (2011). Lines join wards that share a boundary (1 line per pair).</p>
  </section>
</main>
<footer>
  <p class="disclaimer">%%DISCLAIMER%%</p>
  <div id="provenance">%%PROVENANCE%%</div>
</footer>
<script type="application/json" id="data">%%DATA%%</script>
<script>
(function () {
  'use strict';
  var D = JSON.parse(document.getElementById('data').textContent);
  var fmt = function (n) { return (n == null) ? 'n/a' : Math.round(n).toLocaleString('en-IN'); };

  function mk(tag, attrs) {
    var e = document.createElement(tag);
    if (attrs) Object.keys(attrs).forEach(function (k) {
      if (k === 'text') e.textContent = attrs[k]; else e.setAttribute(k, attrs[k]);
    });
    for (var i = 2; i < arguments.length; i++) {
      var c = arguments[i];
      if (c == null) continue;
      e.appendChild(typeof c === 'string' || typeof c === 'number' ? document.createTextNode(String(c)) : c);
    }
    return e;
  }
  function tabs() { return Array.prototype.slice.call(document.querySelectorAll('[role=tab]')); }

  /* ---------- tabs (ARIA pattern: arrow keys move between tabs) ---------- */
  function showPanel(id) {
    tabs().forEach(function (tb) {
      var on = tb.id === id;
      tb.setAttribute('aria-selected', on ? 'true' : 'false');
      tb.tabIndex = on ? 0 : -1;
      document.getElementById(tb.getAttribute('aria-controls')).hidden = !on;
    });
  }
  tabs().forEach(function (tb, i, all) {
    tb.addEventListener('click', function () { showPanel(tb.id); });
    tb.addEventListener('keydown', function (ev) {
      if (ev.key === 'ArrowRight' || ev.key === 'ArrowLeft') {
        var n = all[(i + (ev.key === 'ArrowRight' ? 1 : all.length - 1)) % all.length];
        n.focus(); showPanel(n.id); ev.preventDefault();
      }
    });
  });

  /* ---------- Schema view ---------- */
  var sv = document.getElementById('schema-svg');
  var NS = sv.namespaceURI;
  function el(tag, attrs, parent) {
    var e = document.createElementNS(NS, tag);
    Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
    if (parent) parent.appendChild(e);
    return e;
  }
  var S = D.schema, T = {};
  S.types.forEach(function (t) { T[t.t] = t; });
  var defs = el('defs', {}, sv);
  var marker = el('marker', { id: 'arrow', viewBox: '0 0 10 10', refX: '9', refY: '5', markerWidth: '7', markerHeight: '7', orient: 'auto' }, defs);
  el('path', { d: 'M0,0 L10,5 L0,10 z', style: 'fill:var(--line)' }, marker);
  var edgeG = el('g', {}, sv), nodeG = el('g', {}, sv), labG = el('g', {}, sv);
  var HW = 92, HH = 29;
  // fraction of the vector (dx, dy) at which it leaves a box centred on the origin
  function leave(dx, dy) {
    return Math.min(dx ? HW / Math.abs(dx) : Infinity, dy ? HH / Math.abs(dy) : Infinity);
  }
  S.edges.forEach(function (e) {
    var a = T[e.s], b = T[e.d];
    if (!a || !b) return;
    var cls = 'edge' + (e.planned ? ' planned' : '');
    if (e.loop) {
      var x = a.x, y = a.y - HH;
      el('path', { class: cls, d: 'M' + (x - 50) + ',' + y + ' C' + (x - 90) + ',' + (y - 70) + ' ' + (x + 90) + ',' + (y - 70) + ' ' + (x + 50) + ',' + y, 'marker-end': 'url(#arrow)' }, edgeG);
      el('text', { class: 'elab', x: x, y: y - 50 }, labG).textContent = e.label;
    } else {
      var dx = b.x - a.x, dy = b.y - a.y;
      var sa = leave(dx, dy), sb = leave(-dx, -dy);
      var x1 = a.x + sa * dx, y1 = a.y + sa * dy, x2 = b.x - sb * dx, y2 = b.y - sb * dy;
      el('line', { class: cls, x1: x1, y1: y1, x2: x2, y2: y2, 'marker-end': 'url(#arrow)' }, edgeG);
      el('text', { class: 'elab', x: (x1 + x2) / 2, y: (y1 + y2) / 2 - 5 }, labG).textContent = e.label;
    }
  });
  var selNode = null;
  function pickType(t, g) {
    if (selNode) { selNode.classList.remove('sel'); selNode.setAttribute('aria-pressed', 'false'); }
    selNode = g; g.classList.add('sel'); g.setAttribute('aria-pressed', 'true');
    fillType(T[t]);
  }
  S.types.forEach(function (t) {
    var g = el('g', {
      class: 'node' + (t.planned ? ' planned' : ''), tabindex: '0', role: 'button', 'aria-pressed': 'false',
      'aria-label': t.label + ': ' + fmt(t.count) + ' nodes' + (t.planned ? ', no data yet' : '')
    }, nodeG);
    el('rect', { class: 'box', x: t.x - HW, y: t.y - HH, width: 2 * HW, height: 2 * HH, rx: 10 }, g);
    el('text', { class: 'nlab', x: t.x, y: t.y - 4, 'text-anchor': 'middle' }, g).textContent = t.label;
    el('text', { class: 'ncount', x: t.x, y: t.y + 15, 'text-anchor': 'middle' }, g).textContent =
      t.planned ? 'no data yet' : fmt(t.count) + ' nodes';
    g.addEventListener('click', function () { pickType(t.t, g); });
    g.addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); pickType(t.t, g); }
    });
  });

  function fillType(t) {
    var box = document.getElementById('type-detail');
    box.textContent = '';
    var dl = mk('dl');
    [['Node type', mk('code', { text: t.t })],
     ['Nodes in this build', fmt(t.count) + (t.planned ? ' (no data yet: loader exists, source not held)' : '')],
     ['Id convention', mk('code', { text: t.idc })],
     ['Example', t.example || 'none'],
     ['Source dataset(s)', t.datasets.length ? t.datasets.join('; ') : 'none in this build']
    ].forEach(function (row) { dl.appendChild(mk('dt', { text: row[0] })); dl.appendChild(mk('dd', {}, row[1])); });
    box.appendChild(mk('h2', { text: t.label }));
    box.appendChild(mk('p', { text: t.desc }));
    box.appendChild(dl);
    box.appendChild(mk('h2', { text: 'Metrics' }));
    if (!t.metrics.length) { box.appendChild(mk('p', { class: 'muted', text: 'No metrics for this type in this build.' })); return; }
    var table = mk('table');
    var head = mk('tr');
    ['Metric', 'Period', 'Unit', 'Values'].forEach(function (h) { head.appendChild(mk('th', { text: h })); });
    table.appendChild(mk('thead', {}, head));
    var body = mk('tbody');
    t.metrics.forEach(function (m) {
      var tr = mk('tr');
      tr.appendChild(mk('td', {}, mk('code', { text: m[0] })));
      tr.appendChild(mk('td', { text: m[1] || 'none' }));
      tr.appendChild(mk('td', { text: m[2] }));
      tr.appendChild(mk('td', { text: fmt(m[3]) }));
      body.appendChild(tr);
    });
    table.appendChild(body);
    box.appendChild(table);
  }

  /* ---------- Ward view ---------- */
  var W = D.wards, C = D.corps, VW = D.vb[0], VH = D.vb[1];
  var mapEl = document.getElementById('map');
  mapEl.setAttribute('viewBox', '0 0 ' + VW + ' ' + VH);
  var world = el('g', {}, mapEl);
  var edgeLayer = el('g', {}, world), nodeLayer = el('g', {}, world), aqiLayer = el('g', {}, world);
  aqiLayer.style.display = 'none';
  var T2 = { k: 1, tx: 0, ty: 0 };
  function apply() { world.setAttribute('transform', 'translate(' + T2.tx + ' ' + T2.ty + ') scale(' + T2.k + ')'); }

  var incident = W.map(function () { return []; });
  var edgeEls = D.edges.map(function (p, k) {
    var a = W[p[0]], b = W[p[1]];
    incident[p[0]].push(k); incident[p[1]].push(k);
    return el('line', { class: 'wedge', x1: a.x, y1: a.y, x2: b.x, y2: b.y }, edgeLayer);
  });
  var nodeEls = W.map(function (w, i) {
    var g = el('circle', {
      class: 'wnode', cx: w.x, cy: w.y, r: w.r,
      fill: w.c >= 0 ? C[w.c].col : '#888', tabindex: '0', role: 'button',
      'aria-label': w.n + ', ' + (w.c >= 0 ? C[w.c].n : 'no corporation') + ', ' + w.nb.length + ' neighbours'
    }, nodeLayer);
    g.addEventListener('pointerenter', function () { showTip(i, g); });
    g.addEventListener('pointerleave', hideTip);
    g.addEventListener('focus', function () { showTip(i, g); });
    g.addEventListener('blur', hideTip);
    g.addEventListener('click', function () {
      if (Date.now() - movedAt < 250) return;
      select(i);
    });
    g.addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); select(i); }
    });
    return g;
  });
  D.aqi.forEach(function (s) {
    var poly = el('polygon', { class: 'aqi', points: [[s.x, s.y - 7], [s.x + 7, s.y], [s.x, s.y + 7], [s.x - 7, s.y]].map(function (p) { return p.join(','); }).join(' ') }, aqiLayer);
    var pm = s.v['PM2.5'];
    el('title', {}, poly).textContent = s.n + (pm != null ? ' (PM2.5 ' + pm + ')' : '') + ' - latest ' + (s.upd || 'n/a');
  });
  document.getElementById('aqi-n').textContent = D.aqi.length;

  var sel = -1;
  var wardDetail = document.getElementById('ward-detail');
  function clearSel() {
    if (sel < 0) return;
    nodeEls[sel].classList.remove('sel');
    W[sel].nb.forEach(function (j) { nodeEls[j].classList.remove('nb'); });
    incident[sel].forEach(function (k) { edgeEls[k].classList.remove('hl'); });
    mapEl.classList.remove('has-sel');
    sel = -1;
  }
  function select(i) {
    clearSel();
    sel = i;
    mapEl.classList.add('has-sel');
    nodeEls[i].classList.add('sel');
    W[i].nb.forEach(function (j) { nodeEls[j].classList.add('nb'); });
    incident[i].forEach(function (k) { edgeEls[k].classList.add('hl'); });
    fillWard(i);
  }
  function fillWard(i) {
    var w = W[i];
    wardDetail.textContent = '';
    wardDetail.appendChild(mk('h2', { text: w.n }));
    wardDetail.appendChild(mk('p', { class: 'muted', text: w.id + (w.no ? ' (ward ' + w.no + ')' : '') }));
    var dl = mk('dl');
    [['Corporation', w.c >= 0 ? C[w.c].n : 'n/a'],
     ['Zone', w.z || 'n/a'],
     ['Population (2011)', fmt(w.p)],
     ['Area (km2)', w.a == null ? 'n/a' : w.a],
     ['Neighbours', String(w.nb.length)]
    ].forEach(function (row) { dl.appendChild(mk('dt', { text: row[0] })); dl.appendChild(mk('dd', { text: String(row[1]) })); });
    wardDetail.appendChild(dl);
    wardDetail.appendChild(mk('p', { class: 'muted', text: 'Neighbours (select to jump):' }));
    var ul = mk('ul', { class: 'nb' });
    w.nb.forEach(function (j) {
      var b = mk('button', { type: 'button', text: W[j].n });
      b.addEventListener('click', function () { select(j); centerOn(j); });
      ul.appendChild(mk('li', {}, b));
    });
    wardDetail.appendChild(ul);
  }
  function emptyDetail() {
    wardDetail.textContent = '';
    wardDetail.appendChild(mk('h2', { text: 'Bengaluru wards' }));
    wardDetail.appendChild(mk('p', { text: 'Hover a ward for a summary. Click or press Enter on a ward to highlight its neighbours. Drag to pan and use the mouse wheel to zoom. Escape clears the selection.' }));
  }
  emptyDetail();

  // tooltip
  var tip = document.getElementById('tip'), wrap = document.getElementById('mapwrap');
  function showTip(i, anchor) {
    var w = W[i];
    tip.textContent = '';
    tip.appendChild(mk('strong', { text: w.n }));
    tip.appendChild(mk('div', { text: (w.c >= 0 ? C[w.c].n : 'n/a') + ' corporation, zone ' + (w.z || 'n/a') }));
    tip.appendChild(mk('div', { text: 'Population (2011): ' + fmt(w.p) }));
    tip.appendChild(mk('div', { text: 'Neighbours: ' + w.nb.length }));
    tip.hidden = false;
    var r = anchor.getBoundingClientRect(), m = wrap.getBoundingClientRect();
    tip.style.left = (r.left - m.left + r.width / 2) + 'px';
    tip.style.top = (r.top - m.top - 6) + 'px';
  }
  function hideTip() { tip.hidden = true; }

  // pan and zoom
  function toSvg(cx, cy) {
    var r = mapEl.getBoundingClientRect();
    return { x: (cx - r.left) * VW / r.width, y: (cy - r.top) * VH / r.height };
  }
  function zoomAt(p, f) {
    var nk = Math.min(8, Math.max(0.8, T2.k * f)), ratio = nk / T2.k;
    T2.tx = p.x - (p.x - T2.tx) * ratio;
    T2.ty = p.y - (p.y - T2.ty) * ratio;
    T2.k = nk; apply();
  }
  function centerOn(i) {
    T2.k = Math.max(T2.k, 2.5);
    T2.tx = VW / 2 - W[i].x * T2.k;
    T2.ty = VH / 2 - W[i].y * T2.k;
    apply();
  }
  mapEl.addEventListener('wheel', function (ev) {
    ev.preventDefault();
    zoomAt(toSvg(ev.clientX, ev.clientY), ev.deltaY < 0 ? 1.15 : 1 / 1.15);
  }, { passive: false });
  var drag = null, movedAt = 0;
  mapEl.addEventListener('pointerdown', function (ev) {
    if (ev.button !== 0) return;
    drag = { x: ev.clientX, y: ev.clientY, moved: false };
  });
  mapEl.addEventListener('pointermove', function (ev) {
    if (!drag) return;
    if (!drag.moved && Math.hypot(ev.clientX - drag.x, ev.clientY - drag.y) < 4) return;
    var r = mapEl.getBoundingClientRect();
    drag.moved = true; movedAt = Date.now(); mapEl.classList.add('grabbing');
    T2.tx += (ev.clientX - drag.x) * VW / r.width;
    T2.ty += (ev.clientY - drag.y) * VH / r.height;
    drag.x = ev.clientX; drag.y = ev.clientY;
    apply();
  });
  window.addEventListener('pointerup', function () {
    drag = null; mapEl.classList.remove('grabbing');
  });
  window.addEventListener('keydown', function (ev) {
    if (ev.key === 'Escape' && document.getElementById('panel-wards').hidden === false) {
      clearSel(); emptyDetail(); hideTip();
    }
  });

  // controls
  var q = document.getElementById('q'), status = document.getElementById('status');
  var dlist = document.getElementById('wardlist');
  W.forEach(function (w) { dlist.appendChild(mk('option', { value: w.n })); });
  function findWard(text) {
    var s = text.trim().toLowerCase();
    if (!s) return null;
    var hits = [];
    W.forEach(function (w, i) { if (w.n.toLowerCase().indexOf(s) !== -1) hits.push(i); });
    var exact = hits.filter(function (i) { return W[i].n.toLowerCase() === s; });
    return { hits: hits, pick: exact.length ? exact[0] : (hits.length ? hits[0] : -1) };
  }
  q.addEventListener('input', function () {
    var f = findWard(q.value);
    status.textContent = f ? (f.hits.length + ' match' + (f.hits.length === 1 ? '' : 'es')) : '';
  });
  q.addEventListener('change', function () {
    var f = findWard(q.value);
    if (f && f.pick >= 0) { select(f.pick); centerOn(f.pick); }
  });
  q.addEventListener('keydown', function (ev) {
    if (ev.key === 'Enter') { ev.preventDefault(); q.dispatchEvent(new Event('change')); }
  });
  document.getElementById('aqi-toggle').addEventListener('change', function (ev) {
    aqiLayer.style.display = ev.target.checked ? '' : 'none';
  });
  document.getElementById('reset').addEventListener('click', function () {
    T2 = { k: 1, tx: 0, ty: 0 }; apply();
  });
  document.getElementById('clear').addEventListener('click', function () {
    clearSel(); emptyDetail(); hideTip();
  });

  // legend
  var legend = document.getElementById('legend');
  C.forEach(function (c) {
    var sw = mk('span', { class: 'sw' });
    sw.style.background = c.col;
    legend.appendChild(mk('span', {}, sw, c.n + ' (' + c.wards + ' wards)'));
  });
  legend.appendChild(mk('span', {}, mk('span', { class: 'dia' }), 'AQI station (CPCB, Bengaluru: ' + D.aqi.length + ')'));
  apply();
})();
</script>
</body>
</html>
"""


def render(data: dict) -> str:
    # Escape '</' so the JSON can never close the script element early.
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    page = TEMPLATE.replace("%%MAP_H%%", f"{data['vb'][1]:g}")
    page = page.replace("%%DISCLAIMER%%", html.escape(DISCLAIMER))
    page = page.replace("%%PROVENANCE%%", provenance_html(data))
    page = page.replace("%%DATA%%", payload)
    return page


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default=os.environ.get("YGG_DB", "data/bengaluru.db"))
    ap.add_argument("--out", default="docs/graph.html")
    args = ap.parse_args(argv)
    db = Path(args.db)
    if not db.is_absolute():
        db = ROOT / db
    out = Path(args.out)
    if not out.is_absolute():
        out = ROOT / out
    con = open_db(db)
    try:
        data = build_data(con)
    finally:
        con.close()
    page = render(data)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8", newline="\n")

    # Sanity facts from the generated data
    n_pairs = len(data["edges"])
    print(f"wards: {len(data['wards'])}")
    print(f"ward adjacency pairs (undirected edges drawn): {n_pairs}")
    print(f"corporations: {len(data['corps'])}")
    print(f"AQI stations drawn: {len(data['aqi'])}")
    print(f"wrote {out} ({out.stat().st_size / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
