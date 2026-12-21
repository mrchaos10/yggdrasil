"""CPCB air-quality loaders against trimmed copies of the real data.gov.in rows.

tests/fixtures/*.json are verbatim real records (filtered to a few stations).
Records written inside a test are labelled as synthetic where they are.
"""

import json
import shutil
from pathlib import Path

from shapely.geometry import box

import ygg.build as build
from ygg.build import Builder, aqi_period
from ygg.catalog import by_id
from ygg.store import Graph

FIXTURES = Path(__file__).parent / "fixtures"


def _stage(tmp_path, monkeypatch, ds_id, *files):
    """Copy fixture files into tmp_path/raw/<ds_id>/ and point the builder at that tree."""
    raw = tmp_path / "raw"
    monkeypatch.setattr(build, "RAW", raw)
    d = raw / ds_id
    d.mkdir(parents=True, exist_ok=True)
    for src, name in files:
        shutil.copy(FIXTURES / src, d / name)
    return d


def _graph(tmp_path):
    g = Graph(tmp_path / "g.db")
    g.add_city_nodes()
    return g


def test_aqi_period_parses_cpcb_timestamp_to_snapshot_hour():
    assert aqi_period("21-12-2026 19:00:00") == "2026-12-21T19"
    assert aqi_period("2026-12-21 07:30:00") == "2026-12-21T07"
    assert aqi_period("not a date") == ""


def test_bengaluru_loader_one_node_per_station_and_na_skipped(tmp_path, monkeypatch):
    _stage(tmp_path, monkeypatch, "cpcb_aqi", ("cpcb_aqi_bengaluru_sample.json", "records-real.json"))
    g = _graph(tmp_path)
    ds = by_id("cpcb_aqi")
    msg = Builder(g).aqi(ds)
    g.commit()

    stations = g.db.execute("SELECT id, name, props FROM nodes WHERE type='aqi_station' ORDER BY id").fetchall()
    assert len(stations) == 2  # Hebbal plus one real station that has NA readings
    assert "2 stations" in msg and "1 NA skipped" in msg
    hebbal = g.node("aqi_station:hebbal-bengaluru-kspcb")
    assert hebbal is not None and hebbal["name"] == "Hebbal, Bengaluru - KSPCB"
    assert hebbal["lat"] is not None and 12.9 < hebbal["lat"] < 13.2
    props = json.loads(hebbal["props"])
    assert props["city"] == "Bengaluru" and props["latest_period"] == "2026-12-21T19"

    # 14 real rows, one NA avg, so 13 metrics; one period (the snapshot hour).
    n = g.db.execute("SELECT COUNT(*) FROM metrics WHERE metric LIKE 'aqi:%'").fetchone()[0]
    assert n == 13
    periods = {r[0] for r in g.db.execute("SELECT DISTINCT period FROM metrics WHERE metric LIKE 'aqi:%'")}
    assert periods == {"2026-12-21T19"}
    g.close()


def test_bengaluru_loader_handles_multiple_snapshots(tmp_path, monkeypatch):
    """Synthetic second snapshot: the real file's timestamp moved one hour later."""
    src = json.loads((FIXTURES / "cpcb_aqi_bengaluru_sample.json").read_text(encoding="utf-8"))
    for r in src["records"]:
        r["last_update"] = "21-12-2026 20:00:00"
    later = tmp_path / "later.json"
    later.write_text(json.dumps(src), encoding="utf-8")
    _stage(tmp_path, monkeypatch, "cpcb_aqi",
           ("cpcb_aqi_bengaluru_sample.json", "records-real.json"))
    shutil.copy(later, tmp_path / "raw" / "cpcb_aqi" / "records-later.json")

    g = _graph(tmp_path)
    Builder(g).aqi(by_id("cpcb_aqi"))
    g.commit()
    periods = {r[0] for r in g.db.execute("SELECT DISTINCT period FROM metrics WHERE metric LIKE 'aqi:%'")}
    assert periods == {"2026-12-21T19", "2026-12-21T20"}
    assert g.db.execute("SELECT COUNT(*) FROM nodes WHERE type='aqi_station'").fetchone()[0] == 2  # not duplicated
    hebbal = g.node("aqi_station:hebbal-bengaluru-kspcb")
    assert json.loads(hebbal["props"])["latest_period"] == "2026-12-21T20"
    g.close()


def test_bengaluru_loader_assigns_ward_when_wards_exist(tmp_path, monkeypatch):
    _stage(tmp_path, monkeypatch, "cpcb_aqi", ("cpcb_aqi_bengaluru_sample.json", "records-real.json"))
    g = _graph(tmp_path)
    # Synthetic ward polygon around the real Hebbal coordinates (test-only geometry).
    lon, lat = 77.59, 13.03
    g.add_node("ward:test-hebbal", "ward", "Test Ward", box(lon - 0.2, lat - 0.2, lon + 0.2, lat + 0.2), {}, "test")
    g.commit()
    Builder(g).aqi(by_id("cpcb_aqi"))
    g.commit()
    edges = g.db.execute("SELECT dst FROM edges WHERE src='aqi_station:hebbal-bengaluru-kspcb' "
                         "AND rel='LOCATED_IN'").fetchall()
    assert [e[0] for e in edges] == ["ward:test-hebbal"]
    g.close()


def test_india_loader_links_city_then_state_without_wards(tmp_path, monkeypatch):
    _stage(tmp_path, monkeypatch, "cpcb_aqi_india", ("cpcb_aqi_india_sample.json", "records-real.json"))
    g = _graph(tmp_path)
    msg = Builder(g).aqi_india(by_id("cpcb_aqi_india"))
    g.commit()

    def link(station_id):
        return [r[0] for r in g.db.execute(
            "SELECT dst FROM edges WHERE src=? AND rel='LOCATED_IN'", (station_id,))]

    assert link("aqi_station:hebbal-bengaluru-kspcb") == ["city:bengaluru"]
    assert link("aqi_station:hebbal-1st-stage-mysuru-kspcb") == ["city:mysuru"]
    assert link("aqi_station:vidayagiri-bagalkot-kspcb") == ["state:karnataka"]  # Bagalkot not in registry
    assert link("aqi_station:dangi-tola-rajgir-bspcb") == ["state:bihar"]
    assert g.db.execute("SELECT COUNT(*) FROM nodes WHERE type='aqi_station'").fetchone()[0] == 4
    assert "2 linked to 2 registry cities" in msg and "Bengaluru, Mysuru" in msg
    assert "2 to state only" in msg and "0 unlinked" in msg
    # No ward map, no ward edges.
    assert g.db.execute("SELECT COUNT(*) FROM edges WHERE rel='LOCATED_IN' AND dst LIKE 'ward:%'").fetchone()[0] == 0
    g.close()


def test_india_loader_unlinked_when_city_and_state_unknown(tmp_path, monkeypatch):
    """Synthetic: a real Rajgir row with city and state changed to values not in the registry."""
    src = json.loads((FIXTURES / "cpcb_aqi_india_sample.json").read_text(encoding="utf-8"))
    rec = next(r for r in src["records"] if r["city"] == "Rajgir")
    rec.update(city="Nowhereville", state="Atlantis", station="Unknown Test, Nowhereville - XX")
    src["records"] = [rec]
    d = _stage(tmp_path, monkeypatch, "cpcb_aqi_india")
    (d / "records-synthetic.json").write_text(json.dumps(src), encoding="utf-8")

    g = _graph(tmp_path)
    msg = Builder(g).aqi_india(by_id("cpcb_aqi_india"))
    g.commit()
    st = g.node("aqi_station:unknown-test-nowhereville-xx")
    assert st is not None
    assert g.db.execute("SELECT COUNT(*) FROM edges WHERE src=?", (st["id"],)).fetchone()[0] == 0
    assert "1 unlinked" in msg
    g.close()


def test_full_build_runs_both_aqi_loaders_without_wards(tmp_path, monkeypatch):
    _stage(tmp_path, monkeypatch, "cpcb_aqi", ("cpcb_aqi_bengaluru_sample.json", "records-real.json"))
    _stage(tmp_path, monkeypatch, "cpcb_aqi_india", ("cpcb_aqi_india_sample.json", "records-real.json"))
    report = build.build(tmp_path / "bengaluru.db")
    assert not any(v.startswith("FAILED") for v in report.values()), report
    assert report["cpcb_aqi"].startswith("2 stations")
    assert report["cpcb_aqi_india"].startswith("4 stations")
    assert "skipped (" not in report["cpcb_aqi"] and "skipped (" not in report["cpcb_aqi_india"]
