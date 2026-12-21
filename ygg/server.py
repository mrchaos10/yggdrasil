"""MCP server: ask questions about Bengaluru from government open data.

Run:  python -m ygg.server            (stdio, for Claude Desktop / Claude Code)
      python -m ygg.server --http     (streamable HTTP on :8000)
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from shapely.geometry import Point

from .catalog import CATALOG, EXCLUDED
from .cities import CITIES, STATES, default_city
from .store import haversine_m, norm, to_metres
from shapely import wkt as shapely_wkt

DB = os.environ.get("YGG_DB", str(Path(os.environ.get("YGG_DATA", "data")) / "bengaluru.db"))

INSTRUCTIONS = f"""Open-data graph built only from government-published datasets. Default city is
Bengaluru (GBA/BBMP, KSRSAC, Karnataka State Police, Bengaluru Traffic Police, CPCB, UDISE+...).
Scope is India: a registry of {len(CITIES)} Indian cities (Bengaluru plus {len(CITIES)-1} major cities) and all {len(STATES)} states/UTs is included (use
list_cities). Only Bengaluru has ward-level government data loaded so far; other cities are
registry entries awaiting government datasets, so do not assume ward data for them.
Registry nodes (city, state) are curated names and approximate centres, not government data.
Node types: ward, corporation, zone, drain, police_station, police_outpost,
traffic_police_station, school, health_centre, aqi_station, event (news-derived incident).
Edges: LOCATED_IN (thing -> ward -> zone/corporation), CROSSES (drain -> ward),
ADJACENT_TO (ward <-> ward sharing a boundary), OCCURRED_IN (event -> ward).
Metrics live per node with a period (e.g. population 2011, trees 2025-07, grievances 2023).
Always cite the dataset and period returned with a number. Data describes places and
public facilities only; there is no data about individuals."""

mcp = MCPServer("yggdrasil", instructions=INSTRUCTIONS)


def _db() -> sqlite3.Connection:
    if not Path(DB).exists():
        raise RuntimeError(f"Graph database not found at {DB}. Run: python -m ygg.fetch && python -m ygg.build")
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _node_summary(r) -> dict:
    return {"id": r["id"], "type": r["type"], "name": r["name"],
            "lat": round(r["lat"], 6) if r["lat"] is not None else None,
            "lon": round(r["lon"], 6) if r["lon"] is not None else None,
            "dataset": r["dataset"]}


def _metrics(con, node_id: str) -> list[dict]:
    return [{"metric": m["metric"], "period": m["period"], "value": round(m["value"], 3), "dataset": m["dataset"]}
            for m in con.execute("SELECT * FROM metrics WHERE node_id=? ORDER BY metric, period", (node_id,))]


def _resolve_ward(con, ward: str):
    w = ward.strip()
    row = con.execute("SELECT * FROM nodes WHERE type='ward' AND (id=? OR id=?)", (w, f"ward:{w}")).fetchone()
    if row:
        return row
    # Ward numbers repeat across the five corporations: a bare number resolves only when unique.
    rows = con.execute("SELECT * FROM nodes WHERE type='ward' AND json_extract(props,'$.ward_no')=? LIMIT 2",
                       (w,)).fetchall()
    if len(rows) == 1:
        return rows[0]
    row = con.execute("SELECT * FROM nodes WHERE type='ward' AND norm_name=?", (norm(w),)).fetchone()
    if row:
        return row
    rows = con.execute("SELECT * FROM nodes WHERE type='ward' AND norm_name LIKE ? LIMIT 2",
                       (f"%{norm(w)}%",)).fetchall()
    return rows[0] if len(rows) == 1 else None


@mcp.tool()
def list_datasets(theme: str = "") -> dict:
    """List government datasets known for Bengaluru, whether each is loaded into the graph,
    its publisher, licence and source URL. Optional theme filter (boundaries, water,
    environment, safety, civic, education, health, housing, mobility, energy, climate)."""
    loaded = {}
    try:
        con = _db()
        loaded = {r["id"]: dict(r) for r in con.execute("SELECT * FROM datasets")}
    except RuntimeError:
        pass
    out = []
    for d in CATALOG:
        if theme and d.theme != theme.lower():
            continue
        rec = loaded.get(d.id, {})
        out.append({"id": d.id, "title": d.title, "publisher": d.publisher, "theme": d.theme,
                    "licence": d.licence, "in_graph": bool(rec.get("loaded_at")),
                    "loaded_at": rec.get("loaded_at"), "source": rec.get("source") or d.ref,
                    "notes": d.notes})
    return {"datasets": out, "excluded": [{"dataset": a, "reason": b} for a, b in EXCLUDED]}


def _wards_loaded() -> bool:
    """True when the ward-level boundary dataset (scope bengaluru) is loaded in the graph."""
    ward_ids = [d.id for d in CATALOG if d.load == "wards_2025"]
    try:
        con = _db()
    except RuntimeError:
        return False
    return any(con.execute("SELECT 1 FROM datasets WHERE id=? AND loaded_at IS NOT NULL", (i,)).fetchone()
               for i in ward_ids)


@mcp.tool()
def list_cities(state: str = "") -> dict:
    """Indian cities in the registry (approximate centre, state, news search terms, local admin unit
    label) and whether ward-level government data is loaded for each. Optional state filter.
    Only Bengaluru has ward data so far; the others are registry entries only."""
    default = default_city().id
    wards = _wards_loaded()
    rows = []
    for c in CITIES:
        if state and state.lower() not in c.state.lower():
            continue
        has_wards = wards and c.id == default
        rows.append({"id": c.id, "name": c.name, "state": c.state, "lat0": c.lat0, "lon0": c.lon0,
                     "news_terms": c.news_terms, "admin_unit": c.admin_unit,
                     "has_wards": has_wards, "is_default": c.id == default})
    return {"cities": rows, "states_and_uts": len(STATES),
            "note": "Registry entries are curated names and approximate centres, not government data. "
                    "has_wards is true only when ward boundaries from a government dataset are loaded."}


@mcp.tool()
def find(query: str, type: str = "", limit: int = 20) -> list[dict]:
    """Find places or facilities by name (wards, police stations, schools, drains...)."""
    con = _db()
    q = f"%{norm(query)}%"
    sql = "SELECT * FROM nodes WHERE norm_name LIKE ?"
    args: list = [q]
    if type:
        sql += " AND type=?"
        args.append(type)
    sql += " ORDER BY length(name) LIMIT ?"
    args.append(max(1, min(limit, 100)))
    return [_node_summary(r) for r in con.execute(sql, args)]


@mcp.tool()
def locate(lat: float, lon: float) -> dict:
    """Which ward, zone and corporation contain a coordinate, plus the nearest police station,
    traffic police station and health centre."""
    con = _db()
    pt = Point(lon, lat)
    out: dict = {"lat": lat, "lon": lon}
    for type_ in ("ward", "zone", "corporation"):
        for r in con.execute("SELECT * FROM nodes WHERE type=? AND minx<=? AND maxx>=? AND miny<=? AND maxy>=?",
                             (type_, lon, lon, lat, lat)):
            if r["wkt"] and shapely_wkt.loads(r["wkt"]).contains(pt):
                out[type_] = _node_summary(r)
                break
    for type_ in ("police_station", "traffic_police_station", "health_centre"):
        best = None
        for r in con.execute("SELECT * FROM nodes WHERE type=? AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?",
                             (type_, lat - 0.1, lat + 0.1, lon - 0.1, lon + 0.1)):
            d = haversine_m(lat, lon, r["lat"], r["lon"])
            if best is None or d < best[0]:
                best = (d, r)
        if best:
            out[f"nearest_{type_}"] = {**_node_summary(best[1]), "distance_m": round(best[0])}
    if "ward" not in out:
        out["note"] = "Point is outside the GBA ward map (or wards are not loaded)."
    return out


@mcp.tool()
def ward_profile(ward: str) -> dict:
    """Everything the graph knows about one ward (name or ward number): corporation, zone,
    area, population, drains crossing it, facilities inside it, tree count, grievances by year."""
    con = _db()
    w = _resolve_ward(con, ward)
    if not w:
        matches = find(ward, "ward", 10)
        return {"error": f"No unique ward matches {ward!r}", "candidates": matches}
    props = json.loads(w["props"])
    parents = [dict(_node_summary(r)) for r in con.execute(
        "SELECT n.* FROM edges e JOIN nodes n ON n.id=e.dst WHERE e.src=? AND e.rel='LOCATED_IN'", (w["id"],))]
    inside = {r["type"]: r["c"] for r in con.execute(
        "SELECT n.type, COUNT(*) c FROM edges e JOIN nodes n ON n.id=e.src "
        "WHERE e.dst=? AND e.rel='LOCATED_IN' GROUP BY n.type", (w["id"],))}
    facilities = [_node_summary(r) for r in con.execute(
        "SELECT n.* FROM edges e JOIN nodes n ON n.id=e.src WHERE e.dst=? AND e.rel='LOCATED_IN' "
        "AND n.type IN ('police_station','police_outpost','traffic_police_station','health_centre','aqi_station') "
        "ORDER BY n.type, n.name LIMIT 50", (w["id"],))]
    drains = [{"drain": r["name"], "class": json.loads(r["props"]).get("class"),
               "length_in_ward_m": json.loads(r["eprops"]).get("length_m")}
              for r in con.execute(
        "SELECT n.name, n.props, e.props AS eprops FROM edges e JOIN nodes n ON n.id=e.src "
        "WHERE e.dst=? AND e.rel='CROSSES' ORDER BY json_extract(e.props,'$.length_m') DESC LIMIT 20", (w["id"],))]
    keep = {k: v for k, v in props.items() if k in ("ward_no", "area_km2", "top_tree_species") or "corporation" in k.lower()}
    return {"ward": _node_summary(w), "attributes": keep, "within": parents, "counts_inside": inside,
            "facilities": facilities, "largest_drains": drains, "metrics": _metrics(con, w["id"])}


@mcp.tool()
def nearby(lat: float, lon: float, radius_m: int = 1000, type: str = "", limit: int = 50) -> list[dict]:
    """Facilities and features within radius_m of a coordinate, nearest first."""
    con = _db()
    radius_m = max(50, min(radius_m, 20_000))
    dlat = radius_m / 110_540
    dlon = radius_m / 107_800
    sql = ("SELECT * FROM nodes WHERE maxx>=? AND minx<=? AND maxy>=? AND miny<=? "
           "AND type NOT IN ('ward','zone','corporation','city','state')")
    args: list = [lon - dlon, lon + dlon, lat - dlat, lat + dlat]
    if type:
        sql += " AND type=?"
        args.append(type)
    pt = to_metres(Point(lon, lat))
    out = []
    for r in con.execute(sql, args):
        d = to_metres(shapely_wkt.loads(r["wkt"])).distance(pt) if r["wkt"] else None
        if d is not None and d <= radius_m:
            out.append({**_node_summary(r), "distance_m": round(d)})
    out.sort(key=lambda x: x["distance_m"])
    return out[: max(1, min(limit, 200))]


@mcp.tool()
def neighbors(node_id: str, rel: str = "") -> dict:
    """Graph edges in and out of a node (e.g. ward:12, drain:primary:..., corporation:...)."""
    con = _db()
    n = con.execute("SELECT * FROM nodes WHERE id=?", (node_id,)).fetchone()
    if not n:
        return {"error": f"unknown node {node_id}"}
    cond, args = ("AND e.rel=?", [rel]) if rel else ("", [])
    out_e = [{"rel": r["rel"], "to": _node_summary(r), "props": json.loads(r["eprops"])} for r in con.execute(
        f"SELECT n.*, e.rel, e.props AS eprops FROM edges e JOIN nodes n ON n.id=e.dst WHERE e.src=? {cond} LIMIT 200",
        [node_id, *args])]
    in_e = [{"rel": r["rel"], "from": _node_summary(r), "props": json.loads(r["eprops"])} for r in con.execute(
        f"SELECT n.*, e.rel, e.props AS eprops FROM edges e JOIN nodes n ON n.id=e.src WHERE e.dst=? {cond} LIMIT 200",
        [node_id, *args])]
    return {"node": _node_summary(n), "props": json.loads(n["props"]), "metrics": _metrics(con, node_id),
            "out": out_e, "in": in_e}


@mcp.tool()
def rank_wards(metric: str, period: str = "", top: int = 10, ascending: bool = False) -> dict:
    """Rank wards by a metric, e.g. trees_per_km2, population_density_per_km2, grievances,
    drain_length_m_primary, count_police_station. Call with an unknown metric to see the list."""
    con = _db()
    available = [r[0] for r in con.execute(
        "SELECT DISTINCT m.metric FROM metrics m JOIN nodes n ON n.id=m.node_id WHERE n.type='ward' ORDER BY 1")]
    if metric not in available:
        return {"error": f"unknown ward metric {metric!r}", "available": available}
    periods = [r[0] for r in con.execute("SELECT DISTINCT period FROM metrics WHERE metric=? ORDER BY 1", (metric,))]
    period = period or (periods[-1] if periods else "")
    order = "ASC" if ascending else "DESC"
    rows = con.execute(
        f"SELECT n.id, n.name, m.value FROM metrics m JOIN nodes n ON n.id=m.node_id "
        f"WHERE n.type='ward' AND m.metric=? AND m.period=? ORDER BY m.value {order} LIMIT ?",
        (metric, period, max(1, min(top, 369)))).fetchall()
    ds = con.execute("SELECT dataset FROM metrics WHERE metric=? LIMIT 1", (metric,)).fetchone()
    return {"metric": metric, "period": period, "periods_available": periods,
            "dataset": ds[0] if ds else None,
            "wards": [{"id": r["id"], "name": r["name"], "value": round(r["value"], 3)} for r in rows]}


@mcp.tool()
def events(ward: str = "", event_type: str = "", since: str = "", limit: int = 30) -> dict:
    """News-derived incidents (waterlogging, tree_fall, air_quality, heat, water_shortage) with
    their evidence links, label weight and whether official records corroborate them.
    Filter by ward (name or number), event type and start date (YYYY-MM-DD)."""
    con = _db()
    sql_ = ("SELECT n.*, e.dst AS ward_id FROM nodes n JOIN edges e ON e.src=n.id AND e.rel='OCCURRED_IN' "
            "WHERE n.type='event'")
    args: list = []
    if ward:
        w = _resolve_ward(con, ward)
        if not w:
            return {"error": f"No unique ward matches {ward!r}"}
        sql_ += " AND e.dst=?"
        args.append(w["id"])
    if event_type:
        sql_ += " AND json_extract(n.props,'$.event_type')=?"
        args.append(event_type)
    if since:
        sql_ += " AND json_extract(n.props,'$.date')>=?"
        args.append(since)
    sql_ += " ORDER BY json_extract(n.props,'$.date') DESC LIMIT ?"
    args.append(max(1, min(limit, 200)))
    out = []
    for r in con.execute(sql_, args):
        p = json.loads(r["props"])
        out.append({"id": r["id"], "ward_id": r["ward_id"], **{k: p.get(k) for k in (
            "event_type", "date", "n_articles", "n_outlets", "official_corroboration", "label_weight")},
            "evidence": p.get("evidence", [])[:5]})
    return {"events": out, "note": "Headlines and links only; events are matched to wards by name and can be wrong."}


_SELECT = re.compile(r"^\s*(with|select)\b", re.I)
_FORBID = re.compile(r"\b(insert|update|delete|drop|alter|create|attach|detach|pragma|replace|vacuum)\b", re.I)


@mcp.tool()
def sql(query: str, limit: int = 200) -> dict:
    """Read-only SQL over tables nodes(id,type,name,norm_name,lon,lat,minx,miny,maxx,maxy,wkt,props,dataset),
    edges(src,dst,rel,props,dataset), metrics(node_id,metric,period,value,dataset), datasets(...).
    props columns are JSON: use json_extract(props,'$.key')."""
    if not _SELECT.match(query) or _FORBID.search(query) or ";" in query.strip().rstrip(";"):
        return {"error": "Only a single SELECT/WITH statement is allowed."}
    con = _db()
    cur = con.execute(query.strip().rstrip(";"))
    cols = [c[0] for c in cur.description]
    rows = []
    for r in cur.fetchmany(max(1, min(limit, 2000))):
        rows.append({c: (v if c != "wkt" or v is None else (v[:200] + "…" if len(v) > 200 else v))
                     for c, v in zip(cols, r)})
    return {"columns": cols, "rows": rows}


@mcp.resource("ygg://schema")
def schema() -> str:
    """Graph schema and the node/edge types present."""
    con = _db()
    types = {r[0]: r[1] for r in con.execute("SELECT type, COUNT(*) FROM nodes GROUP BY type")}
    rels = {r[0]: r[1] for r in con.execute("SELECT rel, COUNT(*) FROM edges GROUP BY rel")}
    metrics = [r[0] for r in con.execute("SELECT DISTINCT metric FROM metrics ORDER BY 1")]
    return json.dumps({"node_types": types, "edge_types": rels, "metrics": metrics}, indent=2)


def main() -> None:
    if "--http" in sys.argv:
        mcp.run("streamable-http")
    else:
        mcp.run("stdio")


if __name__ == "__main__":
    main()
