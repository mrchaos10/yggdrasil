"""Build the Bengaluru graph from files in data/raw/ (run fetch first).

Each loader is defensive about column names: government files rename columns
between releases, so loaders look for several candidate names and report
what they could not use instead of failing.
"""

from __future__ import annotations

import collections
import datetime as dt
import json
import os
import sys
from pathlib import Path

from shapely.geometry import Point
from shapely.strtree import STRtree

from .catalog import CATALOG, Dataset
from .readers import read_csv, read_kml, pick
from .store import Graph, norm, slug, to_metres

DATA = Path(os.environ.get("OPENGNN_DATA", "data"))
RAW = DATA / "raw"

WARD_NAME = ("Ward Name", "ward_name", "WARD_NAME", "Ward_Name", "name", "Name", "ward")
WARD_NO = ("Ward No", "ward_no", "WARD_NO", "Ward_No", "Ward Number", "ward_id", "WardNo", "KGISWardNo")
POP = ("Population", "population", "POP_TOTAL", "Total Population", "pop")
LAT = ("Latitude", "lat", "LAT", "y", "latitude")
LON = ("Longitude", "lon", "lng", "LON", "LONG", "x", "longitude")


def year_month(date: str) -> str:
    """'2023-06-11', '11-06-2023', '11/06/2023 10:30' -> '2023-06' ('' if unparseable)."""
    s = (date or "").strip()[:10]
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d.%m.%Y"):
        try:
            return dt.datetime.strptime(s, fmt).strftime("%Y-%m")
        except ValueError:
            continue
    return s[:4] if s[:4].isdigit() else ""


def files(ds_id: str, *exts: str) -> list[Path]:
    d = RAW / ds_id
    if not d.exists():
        return []
    return sorted(p for p in d.iterdir() if p.suffix.lower() in exts)


def provenance(ds_id: str) -> str:
    srcs = []
    for p in (RAW / ds_id).glob("*.source.json"):
        try:
            srcs.append(json.loads(p.read_text()).get("url", ""))
        except Exception:
            pass
    return ", ".join(s for s in srcs if s)


class Builder:
    def __init__(self, g: Graph):
        self.g = g
        self.report: dict[str, str] = {}
        self._wards: tuple[STRtree, list[str], list] | None = None

    # ---------- spatial helpers ----------
    def ward_index(self):
        if self._wards is None:
            rows = self.g.nodes("ward")
            geoms = [self.g.geom(r) for r in rows]
            keep = [(r["id"], g) for r, g in zip(rows, geoms) if g is not None]
            self._wards = (STRtree([g for _, g in keep]), [i for i, _ in keep], [g for _, g in keep])
        return self._wards

    def ward_of(self, pt: Point) -> str | None:
        tree, ids, geoms = self.ward_index()
        for i in tree.query(pt, predicate="intersects"):
            return ids[int(i)]
        return None

    def ward_by_name(self) -> dict[str, str]:
        out = {}
        for r in self.g.nodes("ward"):
            out.setdefault(r["norm_name"], r["id"])
            alt = json.loads(r["props"]).get("old_names", [])
            for a in alt:
                out.setdefault(norm(a), r["id"])
        return out

    # ---------- loaders ----------
    def wards_2025(self, ds: Dataset):
        n = 0
        for path in files(ds.id, ".kml", ".kmz"):
            for f in read_kml(path):
                if f.geom is None or f.geom.geom_type not in ("Polygon", "MultiPolygon"):
                    continue
                no = pick(f.props, *WARD_NO)
                name = pick(f.props, *WARD_NAME) or f.name
                wid = f"ward:{no}" if no else f"ward:{slug(name)}"
                area_km2 = to_metres(f.geom).area / 1e6
                props = {k: v for k, v in f.props.items() if v}
                props["area_km2"] = round(area_km2, 3)
                if no:
                    props["ward_no"] = no
                popv = pick(f.props, *POP)
                self.g.add_node(wid, "ward", name, f.geom, props, ds.id)
                if popv.replace(",", "").isdigit():
                    pop = int(popv.replace(",", ""))
                    self.g.set_metric(wid, "population", pop, "2011", ds.id)
                    if area_km2 > 0:
                        self.g.set_metric(wid, "population_density_per_km2", pop / area_km2, "2011", ds.id)
                n += 1
            if n:
                break  # first matching file is the authoritative map
        self._wards = None
        # Ward adjacency (shared boundary) — the neighbourhood graph used by GNN models.
        tree, ids, geoms = self.ward_index()
        adj = 0
        for i, g in enumerate(geoms):
            for j in tree.query(g, predicate="intersects"):
                j = int(j)
                if j <= i:
                    continue
                shared = to_metres(g.boundary.intersection(geoms[j].boundary)).length
                if shared > 1:  # ignore corner-only contact
                    for a, b in ((ids[i], ids[j]), (ids[j], ids[i])):
                        self.g.add_edge(a, b, "ADJACENT_TO", {"shared_boundary_m": round(shared)}, ds.id)
                    adj += 1
        return f"{n} wards, {adj} adjacent pairs"

    def _areas(self, ds: Dataset, type_: str):
        n = 0
        for path in files(ds.id, ".kml", ".kmz"):
            for f in read_kml(path):
                if f.geom is None or f.geom.geom_type not in ("Polygon", "MultiPolygon"):
                    continue
                name = f.name or pick(f.props, "Name", "name", "Corporation", "Zone")
                nid = f"{type_}:{slug(name)}"
                self.g.add_node(nid, type_, name, f.geom, f.props, ds.id)
                n += 1
                # Contain wards whose representative point falls inside.
                tree, ids, geoms = self.ward_index() if self.g.nodes("ward") else (None, [], [])
                if tree is not None:
                    for i in tree.query(f.geom, predicate="intersects"):
                        w = ids[int(i)]
                        if f.geom.contains(geoms[int(i)].representative_point()):
                            self.g.add_edge(w, nid, "LOCATED_IN", dataset=ds.id)
        return f"{n} {type_}s"

    def corporations(self, ds):
        return self._areas(ds, "corporation")

    def zones(self, ds):
        return self._areas(ds, "zone")

    def drains(self, ds: Dataset):
        tree, ids, geoms = self.ward_index()
        n = e = 0
        for path in files(ds.id, ".kml", ".kmz"):
            klass = next((k for k in ("primary", "secondary", "tertiary") if k in path.name.lower()), "drain")
            for i, f in enumerate(read_kml(path)):
                if f.geom is None or "Line" not in f.geom.geom_type:
                    continue
                nid = f"drain:{klass}:{slug(f.name) if f.name else ''}{i}"
                length = to_metres(f.geom).length
                self.g.add_node(nid, "drain", f.name or f"{klass} drain", f.geom,
                                {**f.props, "class": klass, "length_m": round(length)}, ds.id)
                n += 1
                for j in tree.query(f.geom, predicate="intersects"):
                    part = f.geom.intersection(geoms[int(j)])
                    self.g.add_edge(nid, ids[int(j)], "CROSSES",
                                    {"length_m": round(to_metres(part).length)}, ds.id)
                    e += 1
        # Ward-level totals.
        totals = collections.defaultdict(float)
        for dst, l, cls in self.g.db.execute(
                "SELECT e.dst, json_extract(e.props,'$.length_m'), json_extract(n.props,'$.class') "
                "FROM edges e JOIN nodes n ON n.id=e.src WHERE e.rel='CROSSES' AND n.type='drain'"):
            totals[(dst, cls)] += l or 0
        for (w, cls), v in totals.items():
            self.g.set_metric(w, f"drain_length_m_{cls}", v, "2022", ds.id)
        return f"{n} drain segments, {e} ward crossings"

    def _points(self, ds: Dataset, type_: str):
        n = 0
        for path in files(ds.id, ".kml", ".kmz"):
            for i, f in enumerate(read_kml(path)):
                if f.geom is None or f.geom.geom_type != "Point":
                    continue
                nid = f"{type_}:{slug(f.name)}-{i}"
                self.g.add_node(nid, type_, f.name, f.geom, f.props, ds.id)
                w = self.ward_of(f.geom)
                if w:
                    self.g.add_edge(nid, w, "LOCATED_IN", dataset=ds.id)
                n += 1
        for path in files(ds.id, ".csv"):
            for i, row in enumerate(read_csv(path)):
                lat, lon = pick(row, *LAT), pick(row, *LON)
                try:
                    pt = Point(float(lon), float(lat))
                except ValueError:
                    continue
                if not (12.5 < pt.y < 13.5 and 77.0 < pt.x < 78.2):
                    continue
                name = pick(row, "Name", "name", "School Name", "school_name", "Facility Name", "PHC Name")
                nid = f"{type_}:{slug(name)}-{i}"
                self.g.add_node(nid, type_, name, pt, {k: v for k, v in row.items() if v}, ds.id)
                w = self.ward_of(pt)
                if w:
                    self.g.add_edge(nid, w, "LOCATED_IN", dataset=ds.id)
                n += 1
        # Per-ward counts.
        for w, c in self.g.db.execute(
                "SELECT e.dst, COUNT(*) FROM edges e JOIN nodes n ON n.id=e.src "
                "WHERE n.type=? AND e.rel='LOCATED_IN' GROUP BY e.dst", (type_,)):
            self.g.set_metric(w, f"count_{type_}", c, "", ds.id)
        return f"{n} {type_} points"

    def police(self, ds):
        return self._points(ds, "police_station")

    def police_outposts(self, ds):
        return self._points(ds, "police_outpost")

    def traffic_police(self, ds):
        return self._points(ds, "traffic_police_station")

    def schools(self, ds):
        return self._points(ds, "school")

    def phc(self, ds):
        return self._points(ds, "health_centre")

    def trees(self, ds: Dataset):
        tree, ids, geoms = self.ward_index()
        counts = collections.Counter()
        species = collections.defaultdict(collections.Counter)
        total = 0
        for path in files(ds.id, ".kml", ".kmz"):
            for f in read_kml(path):
                if f.geom is None or f.geom.geom_type != "Point":
                    continue
                total += 1
                w = self.ward_of(f.geom)
                if not w:
                    continue
                counts[w] += 1
                sp = pick(f.props, "Species", "species", "TreeName", "Tree Name", "Botanical Name", "Common Name")
                if sp:
                    species[w][sp] += 1
        for w, c in counts.items():
            self.g.set_metric(w, "trees", c, "2025-07", ds.id)
            area = json.loads(self.g.node(w)["props"]).get("area_km2") or 0
            if area:
                self.g.set_metric(w, "trees_per_km2", c / area, "2025-07", ds.id)
            if species[w]:
                top = [s for s, _ in species[w].most_common(5)]
                row = self.g.node(w)
                props = json.loads(row["props"])
                props["top_tree_species"] = top
                self.g.db.execute("UPDATE nodes SET props=? WHERE id=?", (json.dumps(props), w))
        return f"{total} trees, {sum(counts.values())} placed in wards"

    def grievances(self, ds: Dataset):
        by_name = self.ward_by_name()
        tot = collections.Counter()
        cat = collections.Counter()
        unmatched = collections.Counter()
        for path in files(ds.id, ".csv", ".gz"):
            for row in read_csv(path):
                ward = pick(row, "Ward Name", "ward_name", "Ward", "WardName")
                date = pick(row, "Grievance Date", "Complaint Date", "Date", "grievance_date", "created_date")
                ym = year_month(date)
                year = ym[:4]
                category = pick(row, "Category", "Grievance Category", "category", default="Other")
                wid = by_name.get(norm(ward))
                if not wid:
                    unmatched[ward] += 1
                    continue
                tot[(wid, year)] += 1
                cat[(wid, category, ym)] += 1
        for (w, y), c in tot.items():
            self.g.set_metric(w, "grievances", c, y, ds.id)
        for (w, k, ym), c in cat.items():
            self.g.set_metric(w, f"grievances:{k}", c, ym, ds.id)
        um = sum(unmatched.values())
        extra = f"; {um} rows had ward names not in the current map (e.g. {', '.join(list(unmatched)[:3])})" if um else ""
        return f"{sum(tot.values())} grievances matched{extra}"

    def crashes(self, ds: Dataset):
        stations = {r["norm_name"]: r["id"] for r in self.g.nodes("traffic_police_station")}
        matched = missed = 0
        for path in files(ds.id, ".csv"):
            year = next((y for y in ("2024", "2023", "2022") if y in path.name), "")
            for row in read_csv(path):
                st = pick(row, "Police Station", "Traffic Police Station", "Station", "PS Name", "station")
                sid = stations.get(norm(st)) or stations.get(norm(st + " traffic"))
                if not sid:
                    missed += 1
                    continue
                for metric, cols in (("crashes_total", ("Total Crashes", "Total Accidents", "Accidents")),
                                     ("crashes_fatal", ("Fatal Crashes", "Fatal Accidents", "Fatal")),
                                     ("crash_deaths", ("Killed", "Deaths", "Fatalities"))):
                    v = pick(row, *cols)
                    if v.replace(",", "").isdigit():
                        self.g.set_metric(sid, metric, float(v.replace(",", "")), year, ds.id)
                matched += 1
        return f"{matched} station rows matched, {missed} unmatched"

    def aqi(self, ds: Dataset):
        n = 0
        for path in files(ds.id, ".json"):
            recs = json.loads(path.read_text()).get("records", [])
            for r in recs:
                try:
                    pt = Point(float(r.get("longitude")), float(r.get("latitude")))
                except (TypeError, ValueError):
                    continue
                sid = f"aqi_station:{slug(r.get('station', ''))}"
                if not self.g.node(sid):
                    self.g.add_node(sid, "aqi_station", r.get("station", ""), pt,
                                    {"last_update": r.get("last_update")}, ds.id)
                    w = self.ward_of(pt)
                    if w:
                        self.g.add_edge(sid, w, "LOCATED_IN", dataset=ds.id)
                    n += 1
                v = r.get("avg_value") or r.get("pollutant_avg")
                try:
                    self.g.set_metric(sid, f"aqi:{r.get('pollutant_id')}", float(v),
                                      r.get("last_update", ""), ds.id)
                except (TypeError, ValueError):
                    pass
        return f"{n} stations"


ORDER = ["wards_2025", "corporations", "zones", "drains", "police", "police_outposts",
         "traffic_police", "schools", "phc", "trees", "grievances", "crashes", "aqi"]


def build(db_path: str | Path, only: set[str] | None = None) -> dict[str, str]:
    g = Graph(db_path)
    b = Builder(g)
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    by_loader = {d.load: d for d in CATALOG if d.load}
    for loader in ORDER:
        ds = by_loader.get(loader)
        if ds is None or (only and ds.id not in only):
            continue
        if not (RAW / ds.id).exists():
            b.report[ds.id] = "skipped (not downloaded)"
            continue
        if loader != "wards_2025" and not g.nodes("ward"):
            b.report[ds.id] = "skipped (load wards first)"
            continue
        try:
            b.report[ds.id] = getattr(b, loader)(ds)
            g.record_dataset(ds, provenance(ds.id), now)
            g.commit()
        except Exception as e:
            g.db.rollback()
            b.report[ds.id] = f"FAILED: {type(e).__name__}: {e}"
    # Catalogue entries are always recorded so the MCP can describe them.
    for d in CATALOG:
        if not g.db.execute("SELECT 1 FROM datasets WHERE id=?", (d.id,)).fetchone():
            g.db.execute("INSERT INTO datasets VALUES (?,?,?,?,?,?,?)",
                         (d.id, d.title, d.publisher, d.licence, "", None, d.notes))
    g.commit()
    g.close()
    return b.report


def main(argv):
    db = os.environ.get("OPENGNN_DB", str(DATA / "bengaluru.db"))
    report = build(db, set(argv) or None)
    for k, v in report.items():
        print(f"{k:28s} {v}")
    print(f"\nGraph written to {db}")
    return 1 if any(v.startswith("FAILED") for v in report.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
