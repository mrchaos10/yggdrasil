"""KSNDMC rainfall and weather loaders on verbatim real rows (tests/fixtures/ksndmc_*_sample.json).

The sample holds real Bengaluru rows plus one row from another district, which must not be loaded.
The source has no coordinates, so nodes carry no geometry and no spatial edges.
"""

import json
import shutil
from pathlib import Path

import ygg.build as build
from ygg.build import Builder
from ygg.catalog import by_id, CATALOG
from ygg.store import Graph

FIXTURES = Path(__file__).parent / "fixtures"


def _load(tmp_path, monkeypatch, ds_id, src):
    raw = tmp_path / "raw"
    monkeypatch.setattr(build, "RAW", raw)
    d = raw / ds_id
    d.mkdir(parents=True)
    shutil.copy(FIXTURES / src, d / f"{ds_id}_sample.json")
    g = Graph(tmp_path / "g.db")
    b = Builder(g)
    report = getattr(b, ds_id)(by_id(ds_id))
    g.commit()
    return g, report


def test_catalog_entries_for_ksndmc_datasets():
    for ds_id in ("ksndmc_rainfall", "ksndmc_weather"):
        d = by_id(ds_id)
        assert d.publisher == "Karnataka State Natural Disaster Monitoring Centre"
        assert d.licence == "not stated on site"
        assert d.load == ds_id
    assert sum(1 for d in CATALOG if d.id in ("ksndmc_rainfall", "ksndmc_weather")) == 2


def test_rainfall_loader_one_gauge_node_per_id_with_daily_rain(tmp_path, monkeypatch):
    sample = json.loads((FIXTURES / "ksndmc_rainfall_sample.json").read_text(encoding="utf-8"))
    inside = [r for r in sample if "BENGALURU" in r["DISTRICT"]]
    g, report = _load(tmp_path, monkeypatch, "ksndmc_rainfall", "ksndmc_rainfall_sample.json")
    gauges = g.nodes("rain_gauge")
    assert len(gauges) == len({r["RAINGAUGE"] for r in inside})
    assert "1 outside Bengaluru not loaded" in report
    row = inside[0]
    node = g.node(f"rain_gauge:{row['RAINGAUGE']}")
    assert node["lon"] is None and node["wkt"] is None  # no geometry
    props = json.loads(node["props"])
    assert props["district"] == row["DISTRICT"] and props["taluk"] == row["TALUKNAME"]
    assert props["hobli"] == row["HOBLINAME"]
    m = g.db.execute("SELECT value, period FROM metrics WHERE node_id=? AND metric='rain_mm'",
                     (node["id"],)).fetchone()
    assert (m["value"], m["period"]) == (row["RAIN"], "2026-12-21")
    assert g.db.execute("SELECT COUNT(*) FROM edges").fetchone()[0] == 0  # nothing linked spatially


def test_weather_loader_tmax_tmin_per_station_and_day(tmp_path, monkeypatch):
    sample = json.loads((FIXTURES / "ksndmc_weather_sample.json").read_text(encoding="utf-8"))
    inside = [r for r in sample if "BENGALURU" in r["DISTRICT"]]
    g, report = _load(tmp_path, monkeypatch, "ksndmc_weather", "ksndmc_weather_sample.json")
    stations = g.nodes("weather_station")
    assert len(stations) == len({r["STATION_NAME"] for r in inside})
    assert "1 outside Bengaluru not loaded" in report
    row = inside[0]
    slug = "weather_station:" + row["STATION_NAME"].lower()
    node = g.node(slug)
    assert node is not None and node["lon"] is None
    vals = {(m["metric"], m["period"]): m["value"] for m in g.db.execute(
        "SELECT metric, period, value FROM metrics WHERE node_id=?", (slug,))}
    assert vals[("tmax", "2026-12-21")] == row["MAXTEMP"]
    assert vals[("tmin", "2026-12-21")] == row["MINTEMP"]
