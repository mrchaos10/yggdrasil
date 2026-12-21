"""Tests for tools/make_graph_html.py, run on a SYNTHETIC database.

The fixture below is invented for the test (names, ids and numbers are not real data).
It uses the same tables as ygg.store. Nothing here reads data/bengaluru.db.
"""

import importlib.util
import json
import re
import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools" / "make_graph_html.py"

SCHEMA_TYPES = [
    "state", "district", "city", "ward", "corporation", "zone", "aqi_station", "rain_gauge",
    "weather_station", "drain", "police_station", "school", "health_centre", "event",
]


def _load_tool():
    spec = importlib.util.spec_from_file_location("make_graph_html", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def synthetic_db(tmp_path):
    """Three synthetic wards in a row (A-B-C), two corporations, one zone, one AQI station."""
    db = tmp_path / "synthetic.db"
    con = sqlite3.connect(db)
    con.executescript("""
    CREATE TABLE nodes (id TEXT PRIMARY KEY, type TEXT NOT NULL, name TEXT, norm_name TEXT,
        lon REAL, lat REAL, minx REAL, miny REAL, maxx REAL, maxy REAL, wkt TEXT,
        props TEXT NOT NULL DEFAULT '{}', dataset TEXT);
    CREATE TABLE edges (src TEXT NOT NULL, dst TEXT NOT NULL, rel TEXT NOT NULL,
        props TEXT NOT NULL DEFAULT '{}', dataset TEXT, PRIMARY KEY (src, dst, rel));
    CREATE TABLE metrics (node_id TEXT NOT NULL, metric TEXT NOT NULL, period TEXT NOT NULL DEFAULT '',
        value REAL, dataset TEXT, PRIMARY KEY (node_id, metric, period));
    CREATE TABLE datasets (id TEXT PRIMARY KEY, title TEXT, publisher TEXT, licence TEXT,
        source TEXT, loaded_at TEXT, notes TEXT);
    """)
    con.execute("INSERT INTO datasets VALUES ('synthetic_wards', 'SYNTHETIC test fixture', "
                "'synthetic', 'n/a', 'none', '2026-01-01T00:00:00+00:00', 'synthetic')")
    wards = [("ward:a-1", "SYNTH Alpha", 77.50, 12.90, "Synth North", 1),
             ("ward:a-2", "SYNTH Beta", 77.52, 12.91, "Synth North", 2),
             ("ward:b-3", "SYNTH Gamma", 77.54, 12.92, "Synth South", 3)]
    for nid, name, lon, lat, corp, no in wards:
        con.execute("INSERT INTO nodes (id, type, name, lon, lat, props, dataset) VALUES (?,?,?,?,?,?,?)",
                    (nid, "ward", name, lon, lat,
                     json.dumps({"ward_no": str(no), "area_km2": 1.5}), "synthetic_wards"))
        con.execute("INSERT INTO metrics VALUES (?, 'population', '2011', ?, 'synthetic_wards')",
                    (nid, 1000.0 * no))
    for cid, cname in [("corporation:synth-north", "Synth North"), ("corporation:synth-south", "Synth South")]:
        con.execute("INSERT INTO nodes (id, type, name, props, dataset) VALUES (?,?,?,?,?)",
                    (cid, "corporation", cname, "{}", "synthetic_wards"))
    con.execute("INSERT INTO nodes (id, type, name, props, dataset) VALUES "
                "('zone:synth-1', 'zone', 'Synth zone 1', '{}', 'synthetic_wards')")
    con.execute("INSERT INTO nodes (id, type, name, lon, lat, props, dataset) VALUES "
                "('aqi_station:synth-x', 'aqi_station', 'SYNTH station, Bengaluru', 77.51, 12.905, "
                "'{\"city\": \"Bengaluru\", \"last_update\": \"synthetic\"}', 'synthetic_wards')")
    con.execute("INSERT INTO metrics VALUES ('aqi_station:synth-x', 'aqi:PM2.5', '2026-01-01T10', 42.0, 'synthetic_wards')")
    for a, b in [("ward:a-1", "ward:a-2"), ("ward:a-2", "ward:b-3")]:
        con.execute("INSERT INTO edges (src, dst, rel, dataset) VALUES (?,?,'ADJACENT_TO','synthetic_wards')", (a, b))
        con.execute("INSERT INTO edges (src, dst, rel, dataset) VALUES (?,?,'ADJACENT_TO','synthetic_wards')", (b, a))
    con.execute("INSERT INTO edges (src, dst, rel, dataset) VALUES ('ward:a-1','corporation:synth-north','LOCATED_IN','synthetic_wards')")
    con.execute("INSERT INTO edges (src, dst, rel, dataset) VALUES ('ward:a-2','corporation:synth-north','LOCATED_IN','synthetic_wards')")
    con.execute("INSERT INTO edges (src, dst, rel, dataset) VALUES ('ward:b-3','corporation:synth-south','LOCATED_IN','synthetic_wards')")
    for w in ("ward:a-1", "ward:a-2", "ward:b-3"):
        con.execute("INSERT INTO edges (src, dst, rel, dataset) VALUES (?, 'zone:synth-1', 'LOCATED_IN', 'synthetic_wards')", (w,))
    con.commit()
    con.close()
    return db


def _build(tmp_path, db):
    mod = _load_tool()
    out = tmp_path / "graph.html"
    assert mod.main(["--db", str(db), "--out", str(out)]) == 0
    return out.read_text(encoding="utf-8")


def test_no_external_references(tmp_path, synthetic_db):
    page = _build(tmp_path, synthetic_db)
    assert not re.search(r"(?:src|href)\s*=\s*[\"']?\s*https?://", page)
    assert "http://" not in page and "https://" not in page


def test_contains_every_node_type(tmp_path, synthetic_db):
    page = _build(tmp_path, synthetic_db)
    missing = [t for t in SCHEMA_TYPES if f"'{t}'" not in page and f'"{t}"' not in page and t not in page]
    assert not missing, f"node types missing from page: {missing}"


def test_embedded_json_parses_and_matches_synthetic_db(tmp_path, synthetic_db):
    page = _build(tmp_path, synthetic_db)
    m = re.search(r'<script type="application/json" id="data">(.*?)</script>', page, re.S)
    assert m, "embedded data block not found"
    data = json.loads(m.group(1).replace("<\\/", "</"))
    assert len(data["wards"]) == 3
    assert len(data["edges"]) == 2  # 2 undirected adjacency pairs (4 directed rows in the DB)
    assert len(data["corps"]) == 2
    assert len(data["aqi"]) == 1
    assert data["datasets"]["synthetic_wards"]["title"] == "SYNTHETIC test fixture"
    assert "Curated by AI so take it with a pinch of salt." in page
