"""SQLite property graph with geometry: nodes, edges, metrics, dataset provenance."""

from __future__ import annotations

import json
import math
import re
import sqlite3
from pathlib import Path

import shapely
from shapely import wkt as shapely_wkt
from shapely.geometry.base import BaseGeometry

SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
  id TEXT PRIMARY KEY,
  type TEXT NOT NULL,
  name TEXT,
  norm_name TEXT,
  lon REAL, lat REAL,                 -- representative point
  minx REAL, miny REAL, maxx REAL, maxy REAL,
  wkt TEXT,                           -- full geometry (WGS84)
  props TEXT NOT NULL DEFAULT '{}',
  dataset TEXT
);
CREATE INDEX IF NOT EXISTS nodes_type ON nodes(type);
CREATE INDEX IF NOT EXISTS nodes_norm ON nodes(norm_name);
CREATE INDEX IF NOT EXISTS nodes_bbox ON nodes(minx, maxx, miny, maxy);

CREATE TABLE IF NOT EXISTS edges (
  src TEXT NOT NULL, dst TEXT NOT NULL, rel TEXT NOT NULL,
  props TEXT NOT NULL DEFAULT '{}',
  dataset TEXT,
  PRIMARY KEY (src, dst, rel)
);
CREATE INDEX IF NOT EXISTS edges_dst ON edges(dst, rel);

CREATE TABLE IF NOT EXISTS metrics (
  node_id TEXT NOT NULL, metric TEXT NOT NULL, period TEXT NOT NULL DEFAULT '',
  value REAL, dataset TEXT,
  PRIMARY KEY (node_id, metric, period)
);
CREATE INDEX IF NOT EXISTS metrics_metric ON metrics(metric, period);

CREATE TABLE IF NOT EXISTS datasets (
  id TEXT PRIMARY KEY, title TEXT, publisher TEXT, licence TEXT,
  source TEXT, loaded_at TEXT, notes TEXT
);
"""

# Local metric projection centred on Bengaluru (accurate to well under 1% city-wide).
LAT0, LON0 = 12.97, 77.59
_KX = 111_320 * math.cos(math.radians(LAT0))
_KY = 110_540


def to_metres(g: BaseGeometry) -> BaseGeometry:
    return shapely.transform(g, lambda c: (c - (LON0, LAT0)) * (_KX, _KY))


def haversine_m(lat1, lon1, lat2, lon2) -> float:
    r = 6_371_000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


_STOP = re.compile(r"\b(ward|no|number|bbmp|gba|corporation|road|rd)\b")


def norm(name: str) -> str:
    s = (name or "").lower()
    s = re.sub(r"^\s*\d+\s*[-.:)]?\s*", "", s)  # leading ward number
    s = _STOP.sub(" ", s)
    return re.sub(r"[^a-z0-9]+", "", s)


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")[:60] or "x"


class Graph:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    # ---------- writes ----------
    def add_node(self, id: str, type: str, name: str, geom: BaseGeometry | None = None,
                 props: dict | None = None, dataset: str = "") -> None:
        lon = lat = minx = miny = maxx = maxy = None
        wkt = None
        if geom is not None and not geom.is_empty:
            rp = geom.representative_point()
            lon, lat = rp.x, rp.y
            minx, miny, maxx, maxy = geom.bounds
            wkt = geom.wkt
        self.db.execute(
            "INSERT OR REPLACE INTO nodes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (id, type, name, norm(name), lon, lat, minx, miny, maxx, maxy, wkt,
             json.dumps(props or {}, ensure_ascii=False), dataset))

    def add_edge(self, src: str, dst: str, rel: str, props: dict | None = None, dataset: str = "") -> None:
        self.db.execute("INSERT OR REPLACE INTO edges VALUES (?,?,?,?,?)",
                        (src, dst, rel, json.dumps(props or {}), dataset))

    def set_metric(self, node_id: str, metric: str, value: float, period: str = "", dataset: str = "") -> None:
        self.db.execute("INSERT OR REPLACE INTO metrics VALUES (?,?,?,?,?)",
                        (node_id, metric, period, value, dataset))

    def record_dataset(self, ds, source: str, loaded_at: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO datasets VALUES (?,?,?,?,?,?,?)",
                        (ds.id, ds.title, ds.publisher, ds.licence, source, loaded_at, ds.notes))

    def commit(self) -> None:
        self.db.commit()

    # ---------- reads ----------
    def geom(self, row) -> BaseGeometry | None:
        return shapely_wkt.loads(row["wkt"]) if row["wkt"] else None

    def nodes(self, type: str) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM nodes WHERE type=?", (type,)).fetchall()

    def node(self, id: str):
        return self.db.execute("SELECT * FROM nodes WHERE id=?", (id,)).fetchone()

    def close(self) -> None:
        self.db.close()
