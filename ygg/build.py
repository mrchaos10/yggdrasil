"""Build the Bengaluru graph from files in data/raw/ (run fetch first).

Each loader is defensive about column names: government files rename columns
between releases, so loaders look for several candidate names and report
what they could not use instead of failing.
"""

from __future__ import annotations

import collections
import csv
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

from shapely.geometry import Point
from shapely.ops import unary_union
from shapely.strtree import STRtree
from shapely.validation import make_valid

from .catalog import CATALOG, Dataset
from .readers import read_csv, read_kml, pick
from .store import Graph, norm, slug, to_metres
from .sources import (census_rows, parse_morth_state_tables, parse_udise_state_table, pdf_text,
                      read_census_pca, state_key)
from .cities import CITIES

DATA = Path(os.environ.get("YGG_DATA", "data"))
RAW = DATA / "raw"

WARD_NAME = ("Ward Name", "ward_name", "WARD_NAME", "Ward_Name", "name", "Name", "ward")
WARD_NO = ("Ward No", "ward_no", "WARD_NO", "Ward_No", "Ward Number", "ward_id", "WardNo", "KGISWardNo")
POP = ("TOT_P", "Population", "population", "POP_TOTAL", "Total Population", "pop")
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


ADJ_TOL_M = 15.0  # digitising gap tolerance between neighbouring ward polygons
ADJ_MIN_SHARED_M = 10.0  # shorter contacts (corner touches) are not adjacency
_ISO_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _polygonal(geom):
    """Make the geometry valid and keep only its polygonal parts (None if nothing is left)."""
    if geom is None or geom.is_empty:
        return None
    g = geom if geom.is_valid else make_valid(geom)
    if g.geom_type in ("Polygon", "MultiPolygon"):
        return g
    parts = [p for p in getattr(g, "geoms", []) if p.geom_type in ("Polygon", "MultiPolygon")]
    return unary_union(parts) if parts else None


def _number(s) -> float | None:
    try:
        return float(str(s).replace(",", ""))
    except (TypeError, ValueError):
        return None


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
        seen: set[str] = set()
        no_pop = []
        for path in files(ds.id, ".kml", ".kmz"):
            for f in read_kml(path):
                geom = _polygonal(f.geom)
                if geom is None:
                    continue
                # ward_id is only unique within a corporation (1..~112 repeated across the five),
                # so the corporation is part of the node id.
                no = pick(f.props, *WARD_NO)
                corp = pick(f.props, "Corporation")
                name = f.props.get("ward_name") or pick(f.props, *WARD_NAME) or f.name
                if no and corp:
                    base = f"ward:{slug(corp)}-{slug(no)}"
                elif no:
                    base = f"ward:{no}"
                else:
                    base = f"ward:{slug(name)}"
                wid, suffix = base, 2
                while wid in seen:  # never silently merge two wards into one node
                    wid, suffix = f"{base}-{suffix}", suffix + 1
                seen.add(wid)
                area_km2 = to_metres(geom).area / 1e6
                props = {key: v for key, v in f.props.items() if v}
                props["area_km2"] = round(area_km2, 3)
                if no:
                    props["ward_no"] = no
                self.g.add_node(wid, "ward", name, geom, props, ds.id)
                pop = _number(pick(f.props, *POP))
                if pop is None:
                    no_pop.append(name)
                else:
                    self.g.set_metric(wid, "population", round(pop), "2011", ds.id)
                    if area_km2 > 0:
                        self.g.set_metric(wid, "population_density_per_km2", pop / area_km2, "2011", ds.id)
                n += 1
            if n:
                break  # first matching file is the authoritative map
        self._wards = None
        adj, isolated = self._adjacency(ds)
        msg = f"{n} wards, {adj} adjacent pairs"
        if no_pop:
            msg += f"; {len(no_pop)} without population"
        if isolated:
            msg += f"; {len(isolated)} isolated: {', '.join(isolated[:5])}"
        return msg

    def _adjacency(self, ds: Dataset) -> tuple[int, list[str]]:
        """ADJACENT_TO between wards whose polygons touch within ADJ_TOL_M.

        Digitised ward boundaries never share exact vertices, so a strict intersection
        finds almost nothing. Two wards are neighbours when a ward's boundary lies within
        the tolerance of the other ward; shared_boundary_m is that length, averaged over
        both directions. Corner-only contacts shorter than ADJ_MIN_SHARED_M are ignored.
        Returns (pairs, ward ids with no neighbour).
        """
        ids, geoms = [], []
        for r in self.g.nodes("ward"):
            g = self.g.geom(r)
            if g is not None and not g.is_empty:
                ids.append(r["id"])
                geoms.append(to_metres(g))
        tree = STRtree(geoms)
        bounds = [g.boundary for g in geoms]
        pairs: dict[tuple[int, int], float] = {}
        for i, g in enumerate(geoms):
            for j in tree.query(g.buffer(ADJ_TOL_M), predicate="intersects"):
                j = int(j)
                if j <= i:
                    continue
                shared = (bounds[i].intersection(geoms[j].buffer(ADJ_TOL_M)).length
                          + bounds[j].intersection(g.buffer(ADJ_TOL_M)).length) / 2
                if shared >= ADJ_MIN_SHARED_M:
                    pairs[(i, j)] = shared
        touching: set[int] = set()
        for (i, j), shared in pairs.items():
            touching.update((i, j))
            for a, b in ((ids[i], ids[j]), (ids[j], ids[i])):
                self.g.add_edge(a, b, "ADJACENT_TO", {"shared_boundary_m": round(shared)}, ds.id)
        isolated = [ids[i] for i in range(len(ids)) if i not in touching]
        return len(pairs), isolated

    def _areas(self, ds: Dataset, type_: str):
        """Corporations or zones. Every ward gets one LOCATED_IN edge to a corporation and one to a zone.

        Matching order: the ward's own name fields (Corporation; zone_name within its
        corporation), then the area containing the ward's representative point, then the
        area with the largest overlap. Wards matched by none of these are reported.
        """
        areas = []  # (node id, match key, metric geometry)
        n = 0
        for path in files(ds.id, ".kml", ".kmz"):
            for f in read_kml(path):
                geom = _polygonal(f.geom)
                if geom is None:
                    continue
                corp = f.props.get("Corporation") or f.props.get("Corporatio") or ""
                if type_ == "corporation":
                    name = corp or f.name
                    nid, key = f"corporation:{slug(name)}", norm(name)
                else:
                    zname = f.props.get("zone_name") or f.props.get("Zone") or f.name
                    name = f.props.get("new_zone") or zname
                    nid = f"zone:{slug(corp)}-{slug(zname)}" if corp else f"zone:{slug(zname)}"
                    key = (norm(corp), norm(zname))
                self.g.add_node(nid, type_, name, geom, {k: v for k, v in f.props.items() if v}, ds.id)
                areas.append((nid, key, to_metres(geom)))
                n += 1
        by_key = {}
        for nid, key, _ in areas:
            by_key.setdefault(key, nid)
        how = collections.Counter()
        unmatched = []
        wards = self.g.nodes("ward")
        for w in wards:
            wprops = json.loads(w["props"])
            wgeom = self.g.geom(w)
            if wgeom is None:
                unmatched.append(w["name"])
                continue
            wcorp = wprops.get("Corporation") or ""
            if type_ == "corporation":
                key = norm(wcorp)
            else:
                key = (norm(wcorp), norm(wprops.get("zone_name") or ""))
            nid = by_key.get(key) if key and key != ("", "") else None
            method = "name"
            if nid is None:
                mg = to_metres(wgeom)
                cand = [a for a in areas if a[2].intersects(mg)]
                inside = [a for a in cand if a[2].contains(mg.representative_point())]
                if inside:
                    nid, method = inside[0][0], "point"
                elif cand:
                    best = max(cand, key=lambda a: a[2].intersection(mg).area)
                    if best[2].intersection(mg).area > 0:
                        nid, method = best[0], "overlap"
            if nid is None:
                unmatched.append(w["name"])
                continue
            self.g.add_edge(w["id"], nid, "LOCATED_IN", {"method": method}, ds.id)
            how[method] += 1
        linked = sum(how.values())
        msg = (f"{n} {type_}s; {linked}/{len(wards)} wards linked "
               f"(by name {how['name']}, by point {how['point']}, by overlap {how['overlap']})")
        if unmatched:
            msg += f"; {len(unmatched)} unmatched: {', '.join(unmatched[:5])}"
        return msg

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

    # ---------- air quality (CPCB real-time feed, data.gov.in) ----------
    def _aqi_records(self, ds: Dataset):
        for path in files(ds.id, ".json"):
            if path.name.lower().endswith(".source.json"):
                continue
            for r in json.loads(path.read_text(encoding="utf-8")).get("records", []):
                yield r

    def _write_aqi(self, ds: Dataset, recs, place) -> collections.Counter:
        """One aqi_station node per station; metric aqi:<pollutant> per snapshot hour.

        place(record, point) returns the node id the station is LOCATED_IN (or None).
        Each snapshot is a separate period ('YYYY-MM-DDTHH'); 'NA' values are skipped.
        """
        stations: dict[str, dict] = {}
        c = collections.Counter()
        for r in recs:
            name = (r.get("station") or "").strip()
            period = aqi_period(r.get("last_update", ""))
            try:
                pt = Point(float(r["longitude"]), float(r["latitude"]))
            except (KeyError, TypeError, ValueError):
                c["bad_coords"] += 1
                continue
            if not name or not period:
                c["bad_row"] += 1
                continue
            sid = "aqi_station:" + aqi_slug(name)
            st = stations.get(sid)
            if st is None:
                st = stations[sid] = {"name": name, "pt": pt, "state": (r.get("state") or "").strip(),
                                      "city": (r.get("city") or "").strip(), "dst": place(r, pt),
                                      "latest": "", "last_update": ""}
            if period > st["latest"]:
                st["latest"], st["last_update"] = period, r.get("last_update", "")
            try:
                value = float(r.get("avg_value"))
            except (TypeError, ValueError):
                c["na_values"] += 1
                continue
            self.g.set_metric(sid, f"aqi:{r.get('pollutant_id')}", value, period, ds.id)
            c["metrics"] += 1
        for sid, st in stations.items():
            self.g.add_node(sid, "aqi_station", st["name"], st["pt"],
                            {"state": st["state"], "city": st["city"], "last_update": st["last_update"],
                             "latest_period": st["latest"]}, ds.id)
            if st["dst"] and self.g.node(st["dst"]):
                self.g.add_edge(sid, st["dst"], "LOCATED_IN", {}, ds.id)
        c["stations"] = len(stations)
        return c

    def aqi(self, ds: Dataset):
        """Bengaluru stations from the CPCB feed; wards are assigned when the ward map is loaded."""
        recs = [r for r in self._aqi_records(ds) if (r.get("city") or "").strip().lower() == "bengaluru"]
        c = self._write_aqi(ds, recs, lambda r, pt: self.ward_of(pt))
        return (f"{c['stations']} stations, {c['metrics']} readings, {c['na_values']} NA skipped, "
                f"{c['bad_coords'] + c['bad_row']} rows unusable")

    def aqi_india(self, ds: Dataset):
        """All-India CPCB stations. Linked to a registry city by name, else to the state, else unlinked."""
        from .cities import CITIES

        city_by_name: dict[str, str] = {}
        for city in CITIES:
            for term in (city.name, *city.news_terms):
                city_by_name.setdefault(norm(term), f"city:{city.id}")
        matched: set[str] = set()
        how = collections.Counter()

        def place(r, pt):
            key = norm(r.get("city") or "")
            if key and key in city_by_name:
                matched.add(city_by_name[key])
                how["city"] += 1
                return city_by_name[key]
            skey = norm(r.get("state") or "")
            row = self.g.db.execute("SELECT id FROM nodes WHERE type='state' AND norm_name=?",
                                    (skey,)).fetchone() if skey else None
            if row:
                how["state"] += 1
                return row["id"]
            how["unlinked"] += 1
            return None

        c = self._write_aqi(ds, self._aqi_records(ds), place)
        names = sorted(self.g.node(cid)["name"] for cid in matched)
        return (f"{c['stations']} stations ({how['city']} linked to {len(matched)} registry cities: "
                f"{', '.join(names) or 'none'}; {how['state']} to state only; {how['unlinked']} unlinked), "
                f"{c['metrics']} readings, {c['na_values']} NA skipped")

    # ---------- KSNDMC daily rain and weather (no coordinates in the source) ----------
    def _ksndmc_records(self, ds: Dataset):
        for path in files(ds.id, ".json"):
            if path.name.lower().endswith(".source.json"):
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            yield from (data if isinstance(data, list) else data.get("records", []))

    def ksndmc_rainfall(self, ds: Dataset):
        """One rain_gauge node per gauge id (Bengaluru districts only); metric rain_mm per day.

        Gauges have no coordinates in the source, so they carry no geometry and no spatial edges.
        """
        gauges: set[str] = set()
        c = collections.Counter()
        for r in self._ksndmc_records(ds):
            district = (r.get("DISTRICT") or "").strip()
            if "BENGALURU" not in district.upper():
                c["outside_bengaluru"] += 1
                continue
            gid = str(r.get("RAINGAUGE") or "").strip()
            day = (r.get("RAINDATE") or "").strip()[:10]
            if not gid or not _ISO_DAY.match(day):
                c["bad_row"] += 1
                continue
            nid = f"rain_gauge:{gid}"
            hobli = (r.get("HOBLINAME") or "").strip()
            if nid not in gauges:
                gauges.add(nid)
                self.g.add_node(nid, "rain_gauge", f"Rain gauge {gid} ({hobli})" if hobli else f"Rain gauge {gid}",
                                None, {"gauge_id": gid, "district": district,
                                       "taluk": (r.get("TALUKNAME") or "").strip(), "hobli": hobli},
                                ds.id)
            rain = _number(r.get("RAIN"))
            if rain is None:
                c["na_values"] += 1
                continue
            self.g.set_metric(nid, "rain_mm", rain, day, ds.id)
            c["readings"] += 1
        return (f"{len(gauges)} rain gauges, {c['readings']} daily readings, {c['na_values']} NA skipped, "
                f"{c['bad_row']} rows unusable, {c['outside_bengaluru']} outside Bengaluru not loaded")

    def ksndmc_weather(self, ds: Dataset):
        """One weather_station node per station name (Bengaluru districts only); metrics tmax / tmin per day."""
        stations: dict[str, str] = {}  # node id -> district
        c = collections.Counter()
        for r in self._ksndmc_records(ds):
            district = (r.get("DISTRICT") or "").strip()
            if "BENGALURU" not in district.upper():
                c["outside_bengaluru"] += 1
                continue
            name = (r.get("STATION_NAME") or "").strip()
            day = (r.get("RECORDED_DATE") or "").strip()[:10]
            if not name or not _ISO_DAY.match(day):
                c["bad_row"] += 1
                continue
            nid = f"weather_station:{slug(name)}"
            if stations.get(nid, district) != district:  # same name in two districts
                nid = f"weather_station:{slug(name)}-{slug(district)}"
            if nid not in stations:
                stations[nid] = district
                self.g.add_node(nid, "weather_station", name, None,
                                {"district": district, "taluk": (r.get("TALUKNAME") or "").strip()}, ds.id)
            for metric, col in (("tmax", "MAXTEMP"), ("tmin", "MINTEMP")):
                v = _number(r.get(col))
                if v is None:
                    c["na_values"] += 1
                else:
                    self.g.set_metric(nid, metric, v, day, ds.id)
                    c["readings"] += 1
        return (f"{len(stations)} weather stations, {c['readings']} temperature readings, "
                f"{c['na_values']} NA skipped, {c['bad_row']} rows unusable, "
                f"{c['outside_bengaluru']} outside Bengaluru not loaded")


    # ---------- national files: LGD states, Census 2011 districts, MoRTH and UDISE state tables ----------
    def _state_ids(self) -> dict[str, str]:
        """state_key(name) -> state node id, for every state/UT node in the graph."""
        return {state_key(r["name"]): r["id"] for r in self.g.db.execute(
            "SELECT id, name FROM nodes WHERE type='state'")}

    def _registry_state_names(self) -> list[str]:
        return [r["name"] for r in self.g.db.execute("SELECT name FROM nodes WHERE type='state'")]

    def lgd_states(self, ds: Dataset):
        """LGD state and UT codes as props on the state nodes (lgd_state_code, census2011_code, ...).

        Matches on name (leading 'The' ignored). Unmatched rows create a state node.
        """
        path = files(ds.id, ".csv")[0]
        ids = self._state_ids()
        matched = created = 0
        with open(path, encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                name = (row.get("state_name_en") or "").strip()
                code = (row.get("lgd_state_code") or "").strip()
                if not name or not code:
                    continue
                props = {"lgd_state_code": code, "lgd_name": name,
                         "state_or_ut": (row.get("state_or_ut") or "").strip(),
                         "state_name_local": (row.get("state_name_local") or "").strip(),
                         "census2001_code": (row.get("census2001_code") or "").strip(),
                         "census2011_code": (row.get("census2011_code") or "").strip()}
                if props["census2011_code"] in ("", "00"):  # '00' = not enumerated separately in Census 2011
                    props.pop("census2011_code")
                props = {k: v for k, v in props.items() if v and not (k == "census2001_code" and v == "00")}
                sid = ids.get(state_key(name))
                if sid is None:
                    sid = f"state:{slug(name)}"
                    self.g.add_node(sid, "state", name, None, {}, ds.id)
                    created += 1
                else:
                    matched += 1
                self.g.merge_props(sid, props)
        return f"{matched} state/UT rows matched to registry states, {created} created"

    def census_districts(self, ds: Dataset):
        """Census 2011 PCA: district nodes (type district) with population and literacy metrics (period 2011).

        Only TRU == Total rows give counts; rural and urban population come from the Rural/Urban rows.
        Literacy rate = literates / (population aged 7+) * 100, computed from the counts.
        The census state codes 25 (Daman & Diu) and 26 (Dadra & Nagar Haveli) both map to the single
        Dadra & Nagar Haveli and Daman & Diu node, whose counts are summed.
        """
        path = files(ds.id, ".xlsx")[0]
        data = census_rows(read_census_pca(path))
        code_to_state: dict[str, str] = {}
        for r in self.g.db.execute("SELECT id, props FROM nodes WHERE type='state'"):
            code = json.loads(r["props"]).get("census2011_code")
            if code:
                code_to_state[code] = r["id"]
        merged_ut = self._state_ids().get(state_key("Dadra and Nagar Haveli and Daman and Diu"))
        if merged_ut:  # 2011 Daman & Diu (25) and Dadra & Nagar Haveli (26); LGD lists them as one UT
            code_to_state["25"] = code_to_state["26"] = merged_ut
        period = "2011"
        unmapped = []
        sums: dict[str, dict[str, float]] = collections.defaultdict(lambda: collections.defaultdict(float))
        for sc, st in data["states"].items():
            sid = code_to_state.get(sc)
            if sid is None:
                unmapped.append(f"{sc} {st['name']}")
                continue
            for m, v in st["metrics"].items():
                sums[sid][m] += v
        for sid, m in sums.items():
            self._census_metrics(sid, m, period, ds.id)
        districts = 0
        for d in data["districts"]:
            sid = code_to_state.get(d["state_code"])
            if sid is None:
                unmapped.append(f"district {d['state_code']}-{d['district_code']} {d['name']}")
                continue
            did = f"district:{d['state_code']}-{d['district_code']}"
            self.g.add_node(did, "district", d["name"], None,
                            {"census_state_code": d["state_code"], "census_district_code": d["district_code"]},
                            ds.id)
            self.g.add_edge(did, sid, "LOCATED_IN", {}, ds.id)
            self._census_metrics(did, d["metrics"], period, ds.id)
            districts += 1
        placed, missing = self._place_cities_in_districts(ds)
        msg = (f"{len(sums)} states/UTs with census metrics, {districts} districts LOCATED_IN a state; "
               f"cities placed in a district: {', '.join(placed) or 'none'}")
        if missing:
            msg += f"; registry cities with no district of the same name: {', '.join(missing)}"
        if unmapped:
            msg += f"; unmapped: {', '.join(unmapped[:5])}"
        return msg

    def _census_metrics(self, node_id: str, m: dict, period: str, dataset: str) -> None:
        for k, v in m.items():
            if v is not None:
                self.g.set_metric(node_id, k, v, period, dataset)
        pop7 = m.get("population", 0) - m.get("population_0_6", 0)
        if m.get("literates") is not None and pop7 > 0:
            self.g.set_metric(node_id, "literacy_rate_7plus_pct", round(100 * m["literates"] / pop7, 2),
                              period, dataset)

    # Registry city names that the Census calls something else (the registry keeps the local name).
    CENSUS_CITY_ALIASES = {"bengaluru": ["Bangalore"], "mysuru": ["Mysore"], "ahmedabad": ["Ahmadabad"]}

    def _place_cities_in_districts(self, ds: Dataset) -> tuple[list[str], list[str]]:
        """LOCATED_IN city -> district when the city name (or a Census alias) equals a district name in the same state."""
        by_state: dict[str, dict[str, list[str]]] = collections.defaultdict(lambda: collections.defaultdict(list))
        for r in self.g.db.execute(
                "SELECT e.src AS did, e.dst AS sid, n.name AS name FROM edges e JOIN nodes n ON n.id=e.src "
                "WHERE n.type='district' AND e.rel='LOCATED_IN'"):
            by_state[r["sid"]][norm(r["name"])].append(r["did"])
        placed, missing = [], []
        for city in CITIES:
            sid = f"state:{slug(city.state)}"
            names = [city.name, *self.CENSUS_CITY_ALIASES.get(city.id, [])]
            hits = {d for n in names for d in by_state.get(sid, {}).get(norm(n), [])}
            if len(hits) == 1:
                did = hits.pop()
                self.g.add_edge(f"city:{city.id}", did, "LOCATED_IN", {"method": "name"}, ds.id)
                placed.append(f"{city.name} -> {self.g.node(did)['name']}")
            else:
                missing.append(city.name + (" (ambiguous)" if hits else ""))
        return placed, missing

    def morth_states(self, ds: Dataset):
        """State and UT road accidents and deaths for the latest report year (MoRTH RA PDF, Tables 5.1 and 5.6)."""
        pdfs = files(ds.id, ".pdf")
        latest = max(pdfs, key=lambda p: int(re.search(r"(20\d\d)", p.name).group(1)))
        out = parse_morth_state_tables(pdf_text(latest), self._registry_state_names())
        ids = self._state_ids()
        for name, v in out["accidents"].items():
            self.g.set_metric(ids[state_key(name)], "road_accidents", v, out["year"], ds.id)
        for name, v in out["deaths"].items():
            self.g.set_metric(ids[state_key(name)], "road_accident_deaths", v, out["year"], ds.id)
        skipped = [p.name for p in pdfs if p != latest]
        return (f"{len(out['accidents'])} states/UTs, year {out['year']} (totals {out['accidents_total']:,} "
                f"accidents, {out['deaths_total']:,} deaths); not loaded: {', '.join(skipped) or 'none'}")

    def udise_states(self, ds: Dataset):
        """UDISE+ 2024-25 Table 2.2: schools, enrolments, teachers per State/UT (period 2024-25)."""
        pdf = files(ds.id, ".pdf")[0]
        out = parse_udise_state_table(pdf_text(pdf), self._registry_state_names())
        ids = self._state_ids()
        period = "2024-25"
        for name, vals in out["states"].items():
            sid = ids[state_key(name)]
            for metric, col in (("schools", "schools"), ("school_enrolments", "enrolments"),
                                ("school_teachers", "teachers"), ("pupil_teacher_ratio", "pupil_teacher_ratio"),
                                ("schools_zero_enrolment", "schools_zero_enrolment")):
                self.g.set_metric(sid, metric, vals[col], period, ds.id)
        return f"{len(out['states'])} states/UTs; national total {out['india']['schools']:,} schools, " \
               f"{out['india']['enrolments']:,} enrolments (sums checked against the India row)"


def aqi_period(ts: str) -> str:
    """CPCB 'last_update' ('21-12-2026 19:00:00') -> snapshot hour '2026-12-21T19' ('' if unparseable)."""
    s = (ts or "").strip()
    for fmt in ("%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return dt.datetime.strptime(s, fmt).strftime("%Y-%m-%dT%H")
        except ValueError:
            continue
    return ""


def aqi_slug(name: str) -> str:
    """Untruncated slug, so long station names cannot collide."""
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")


# Loaders that do not need the ward map (they attach to wards only when it exists).
NO_WARD_LOADERS = {"aqi", "aqi_india", "ksndmc_rainfall", "ksndmc_weather",
                   "lgd_states", "census_districts", "morth_states", "udise_states"}

ORDER = ["lgd_states", "census_districts", "udise_states", "morth_states",
         "wards_2025", "corporations", "zones", "drains", "police", "police_outposts",
         "traffic_police", "schools", "phc", "trees", "grievances", "crashes", "aqi", "aqi_india",
         "ksndmc_rainfall", "ksndmc_weather"]


def build(db_path: str | Path, only: set[str] | None = None) -> dict[str, str]:
    g = Graph(db_path)
    b = Builder(g)
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    by_loader = {d.load: d for d in CATALOG if d.load}
    # Registry first: loaders such as aqi_india link stations to city and state nodes.
    g.add_city_nodes()
    for loader in ORDER:
        ds = by_loader.get(loader)
        if ds is None or (only and ds.id not in only):
            continue
        if not (RAW / ds.id).exists():
            b.report[ds.id] = "skipped (not downloaded)"
            continue
        if loader not in NO_WARD_LOADERS and loader != "wards_2025" and not g.nodes("ward"):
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
    db = os.environ.get("YGG_DB", str(DATA / "bengaluru.db"))
    report = build(db, set(argv) or None)
    for k, v in report.items():
        print(f"{k:28s} {v}")
    print(f"\nGraph written to {db}")
    return 1 if any(v.startswith("FAILED") for v in report.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
