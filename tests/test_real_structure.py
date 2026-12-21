"""Ward, corporation and zone linking and ADJACENT_TO on a trimmed copy of the real GBA KML.

tests/fixtures/gba_*_real_sample.kml hold verbatim Placemarks copied from the Dec 2025
GBA releases: 14 wards in a connected cluster (North and East corporations, including
two wards that share ward_id 1 under different corporations), 2 corporations, 3 zones.
"""

import json
import shutil
from pathlib import Path

import pytest

import ygg.build as build
from ygg.build import Builder
from ygg.catalog import by_id
from ygg.store import Graph

FIXTURES = Path(__file__).parent / "fixtures"
N_WARDS = 14
CLUSTER_PAIRS = 28  # ADJACENT_TO pairs among the 14 wards (from the full 369-ward build)


def _stage(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    monkeypatch.setattr(build, "RAW", raw)
    for ds_id, src, name in (
            ("gba_wards_2025", "gba_wards_real_sample.kml", "ward_369_final.kml"),
            ("gba_corporations_2025", "gba_corporations_real_sample.kml", "gba_corporation_boundary.kml"),
            ("gba_zones_2025", "gba_zones_real_sample.kml", "gba_zone_boundary.kml")):
        d = raw / ds_id
        d.mkdir(parents=True)
        shutil.copy(FIXTURES / src, d / name)


def _load(tmp_path, monkeypatch, *, strip_names=False):
    _stage(tmp_path, monkeypatch)
    g = Graph(tmp_path / "g.db")
    b = Builder(g)
    report = {"wards": b.wards_2025(by_id("gba_wards_2025"))}
    if strip_names:  # force the geometry fallback: drop the wards' own corporation and zone names
        g.db.execute("UPDATE nodes SET props=json_remove(props,'$.Corporation','$.zone_name') WHERE type='ward'")
    report["corporations"] = b.corporations(by_id("gba_corporations_2025"))
    report["zones"] = b.zones(by_id("gba_zones_2025"))
    g.commit()
    return g, report


def _links(g, rel_target_type):
    return g.db.execute(
        "SELECT e.src, e.dst, json_extract(e.props,'$.method') AS m FROM edges e "
        "JOIN nodes n ON n.id=e.dst WHERE e.rel='LOCATED_IN' AND n.type=?", (rel_target_type,)).fetchall()


def test_ward_ids_unique_and_kannada_names_kept(tmp_path, monkeypatch):
    g, _ = _load(tmp_path, monkeypatch)
    ids = [r["id"] for r in g.nodes("ward")]
    assert len(ids) == len(set(ids)) == N_WARDS
    # ward_id 1 exists in both North and East; the node ids must not collide.
    assert {"ward:north-1", "ward:east-1"} <= set(ids)
    assert g.node("ward:north-2")["name"] == "Aerocity"
    assert "ಏರೋಸಿಟಿ" in g.node("ward:north-2")["props"]  # ward_name_kn kept verbatim


def test_every_ward_links_to_exactly_one_corporation_and_one_zone(tmp_path, monkeypatch):
    g, report = _load(tmp_path, monkeypatch)
    for target in ("corporation", "zone"):
        links = _links(g, target)
        per_ward = {}
        for src, _, _ in links:
            per_ward[src] = per_ward.get(src, 0) + 1
        assert len(per_ward) == N_WARDS, (target, report)
        assert set(per_ward.values()) == {1}, (target, report)
    assert f"{N_WARDS}/{N_WARDS} wards linked (by name {N_WARDS}" in report["corporations"]
    assert f"{N_WARDS}/{N_WARDS} wards linked (by name {N_WARDS}" in report["zones"]


def test_zone_nodes_are_zones_not_corporations(tmp_path, monkeypatch):
    g, _ = _load(tmp_path, monkeypatch)
    zone_names = {r["name"] for r in g.nodes("zone")}
    assert zone_names == {"North Zone 1", "North Zone 2", "East Zone 2"}, zone_names
    assert not zone_names & {"North", "East", "West", "South", "Central"}
    zone_of = dict(g.db.execute(
        "SELECT e.src, n.name FROM edges e JOIN nodes n ON n.id=e.dst "
        "WHERE e.rel='LOCATED_IN' AND n.type='zone'").fetchall())
    assert zone_of["ward:north-2"] == "North Zone 2"  # Aerocity: Yelahanka zone (Zone2)


def test_adjacency_is_found_on_real_polygons_with_no_isolated_wards(tmp_path, monkeypatch):
    g, report = _load(tmp_path, monkeypatch)
    pairs = g.db.execute("SELECT COUNT(*) FROM edges WHERE rel='ADJACENT_TO'").fetchone()[0] // 2
    assert pairs == CLUSTER_PAIRS, report
    isolated = g.db.execute(
        "SELECT COUNT(*) FROM nodes n WHERE type='ward' AND NOT EXISTS "
        "(SELECT 1 FROM edges e WHERE e.src=n.id AND e.rel='ADJACENT_TO')").fetchone()[0]
    assert isolated == 0
    shared = [r[0] for r in g.db.execute(
        "SELECT json_extract(props,'$.shared_boundary_m') FROM edges WHERE rel='ADJACENT_TO'")]
    assert min(shared) >= 10 and max(shared) > 300
    # Symmetric: both directions are stored with the same length.
    rows = {(a, b): s for a, b, s in g.db.execute(
        "SELECT src, dst, json_extract(props,'$.shared_boundary_m') FROM edges WHERE rel='ADJACENT_TO'")}
    assert all(rows[(b, a)] == s for (a, b), s in rows.items())


def test_population_is_a_2011_metric_and_density_is_derived(tmp_path, monkeypatch):
    g, _ = _load(tmp_path, monkeypatch)
    pop = g.db.execute(
        "SELECT value, period FROM metrics WHERE node_id='ward:north-2' AND metric='population'").fetchone()
    assert (pop["value"], pop["period"]) == (20655, "2011")
    dens = g.db.execute(
        "SELECT value FROM metrics WHERE node_id='ward:north-2' AND metric='population_density_per_km2'").fetchone()
    area = json.loads(g.node("ward:north-2")["props"])["area_km2"]
    assert dens[0] == pytest.approx(20655 / area, rel=1e-3)


def test_geometry_fallback_when_names_are_missing(tmp_path, monkeypatch):
    g, report = _load(tmp_path, monkeypatch, strip_names=True)
    methods = {m for _, _, m in _links(g, "corporation")}
    assert methods == {"point"}, report
    assert len(_links(g, "corporation")) == N_WARDS
    assert {m for _, _, m in _links(g, "zone")} == {"point"}, report
    assert "unmatched" not in report["zones"]


def test_ward_number_lookup_resolves_only_when_unique(tmp_path, monkeypatch):
    import ygg.server as server
    g, _ = _load(tmp_path, monkeypatch)
    assert server._resolve_ward(g.db, "2")["id"] == "ward:north-2"  # ward_no 2 is unique in this cluster
    assert server._resolve_ward(g.db, "1") is None  # ward 1 exists in North and East
    assert server._resolve_ward(g.db, "ward:east-1")["name"] == "K Narayanapura"
