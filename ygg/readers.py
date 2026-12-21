"""Format readers: KML/KMZ to features, CSV to rows. No third-party KML library."""

from __future__ import annotations

import csv
import gzip
import html
import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator
import xml.etree.ElementTree as ET

from shapely.geometry import LineString, MultiLineString, MultiPoint, MultiPolygon, Point, Polygon
from shapely.geometry.base import BaseGeometry


@dataclass
class Feature:
    name: str
    props: dict[str, str] = field(default_factory=dict)
    geom: BaseGeometry | None = None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _coords(text: str) -> list[tuple[float, float]]:
    pts = []
    for tok in (text or "").split():
        parts = tok.split(",")
        if len(parts) >= 2:
            try:
                pts.append((float(parts[0]), float(parts[1])))
            except ValueError:
                continue
    return pts


def _children(el, name):
    return [c for c in el.iter() if _local(c.tag) == name]


def _geom(el) -> BaseGeometry | None:
    tag = _local(el.tag)
    if tag == "Point":
        c = _children(el, "coordinates")
        pts = _coords(c[0].text) if c else []
        return Point(pts[0]) if pts else None
    if tag == "LineString":
        c = _children(el, "coordinates")
        pts = _coords(c[0].text) if c else []
        return LineString(pts) if len(pts) >= 2 else None
    if tag == "Polygon":
        outer = [b for b in el.iter() if _local(b.tag) == "outerBoundaryIs"]
        inner = [b for b in el.iter() if _local(b.tag) == "innerBoundaryIs"]
        shell = _coords(_children(outer[0], "coordinates")[0].text) if outer else []
        holes = [_coords(_children(i, "coordinates")[0].text) for i in inner if _children(i, "coordinates")]
        if len(shell) < 3:
            return None
        p = Polygon(shell, [h for h in holes if len(h) >= 3])
        return p if p.is_valid else p.buffer(0)
    if tag == "MultiGeometry":
        parts = [g for g in (_geom(c) for c in el if _local(c.tag) in
                             {"Point", "LineString", "Polygon", "MultiGeometry"}) if g is not None]
        if not parts:
            return None
        if all(isinstance(g, (Polygon, MultiPolygon)) for g in parts):
            polys = []
            for g in parts:
                polys.extend(g.geoms if isinstance(g, MultiPolygon) else [g])
            return MultiPolygon(polys)
        if all(isinstance(g, LineString) for g in parts):
            return MultiLineString(parts)
        if all(isinstance(g, Point) for g in parts):
            return MultiPoint(parts)
        return parts[0]
    return None


_TD = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.I | re.S)
_TAGS = re.compile(r"<[^>]+>")


def _description_props(desc: str) -> dict[str, str]:
    """Many exported KMLs store attributes as an HTML table in <description>."""
    cells = [html.unescape(_TAGS.sub("", c)).strip() for c in _TD.findall(desc or "")]
    props = {}
    for i in range(0, len(cells) - 1, 2):
        if cells[i]:
            props[cells[i]] = cells[i + 1]
    return props


def read_kml(path: Path) -> Iterator[Feature]:
    data = path.read_bytes()
    if path.suffix.lower() == ".kmz" or data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            inner = next(n for n in z.namelist() if n.lower().endswith(".kml"))
            data = z.read(inner)
    for _, el in ET.iterparse(io.BytesIO(data), events=("end",)):
        if _local(el.tag) != "Placemark":
            continue
        name, props, geom = "", {}, None
        for c in el:
            t = _local(c.tag)
            if t == "name":
                name = (c.text or "").strip()
            elif t == "description":
                props.update(_description_props(c.text or ""))
            elif t == "ExtendedData":
                for d in c.iter():
                    lt = _local(d.tag)
                    if lt == "Data":
                        v = [x for x in d if _local(x.tag) == "value"]
                        props[d.get("name", "")] = (v[0].text or "").strip() if v else ""
                    elif lt == "SimpleData":
                        props[d.get("name", "")] = (d.text or "").strip()
            elif t in {"Point", "LineString", "Polygon", "MultiGeometry"}:
                geom = _geom(c)
        yield Feature(name or props.get("Name") or props.get("name") or "", props, geom)
        el.clear()


def read_csv(path: Path) -> Iterator[dict[str, str]]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8-sig", errors="replace", newline="") as f:
        yield from csv.DictReader(f)


def pick(row: dict, *candidates: str, default: str = "") -> str:
    """Return the first matching column, ignoring case, spaces and underscores."""
    norm = {re.sub(r"[\s_]+", "", k or "").lower(): v for k, v in row.items()}
    for c in candidates:
        v = norm.get(re.sub(r"[\s_]+", "", c).lower())
        if v not in (None, ""):
            return str(v).strip()
    return default
