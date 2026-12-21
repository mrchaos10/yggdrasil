"""End-to-end test on small synthetic files shaped like the government KML/CSV releases."""

import asyncio
import importlib
import json
import os
from pathlib import Path


def _poly(x0, y0, x1, y1):
    return (f"<Polygon><outerBoundaryIs><LinearRing><coordinates>"
            f"{x0},{y0} {x1},{y0} {x1},{y1} {x0},{y1} {x0},{y0}</coordinates></LinearRing></outerBoundaryIs></Polygon>")


def _kml(placemarks: str) -> str:
    return f'<?xml version="1.0"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document>{placemarks}</Document></kml>'


def _write(root: Path, ds: str, name: str, text: str):
    d = root / "raw" / ds
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(text)


def make_fixtures(root: Path):
    # Two wards side by side; ExtendedData in one, HTML-table description in the other.
    wards = _kml(
        "<Placemark><name>Indiranagar</name><ExtendedData>"
        "<Data name='Ward No'><value>15</value></Data><Data name='Population'><value>30000</value></Data>"
        f"</ExtendedData>{_poly(77.60, 12.96, 77.62, 12.98)}</Placemark>"
        "<Placemark><name>Domlur</name><description><![CDATA[<table><tr><td>Ward No</td><td>16</td></tr>"
        "<tr><td>Population</td><td>25,000</td></tr></table>]]></description>"
        f"{_poly(77.62, 12.96, 77.64, 12.98)}</Placemark>")
    _write(root, "gba_wards_2025", "Final_Wards_Map_369.kml", wards)
    _write(root, "gba_corporations_2025", "corps.kml",
           _kml(f"<Placemark><name>Bengaluru East City Corporation</name>{_poly(77.59, 12.95, 77.65, 12.99)}</Placemark>"))
    _write(root, "stormwater_drains", "Primary_Stormwater_Drains_Map.kml",
           _kml("<Placemark><name>Koramangala Valley Drain</name><LineString><coordinates>"
                "77.605,12.97 77.635,12.97</coordinates></LineString></Placemark>"))
    _write(root, "police_stations", "Bengaluru_Urban_Police_Station_Locations.kml",
           _kml("<Placemark><name>Indiranagar Police Station</name><Point><coordinates>77.61,12.97</coordinates></Point></Placemark>"))
    _write(root, "traffic_police_stations", "traffic.kml",
           _kml("<Placemark><name>Jeevan Bhima Nagar Traffic</name><Point><coordinates>77.63,12.965</coordinates></Point></Placemark>"))
    trees = "".join(
        f"<Placemark><name>t{i}</name><ExtendedData><Data name='Species'><value>{'Pongamia pinnata' if i % 2 else 'Rain tree'}</value></Data>"
        f"</ExtendedData><Point><coordinates>{77.601 + i * 0.001},12.97</coordinates></Point></Placemark>" for i in range(30))
    _write(root, "tree_census", "BBMP_Tree_Census_Data_-_July_2025.kml", _kml(trees))
    _write(root, "bbmp_grievances", "BBMP_Grievances_2023.csv",
           "Category,Ward Name,Grievance Date\nRoad Maintenance,15 - Indiranagar,2023-03-01\n"
           "Storm Water Drain,Domlur,2023-06-11\nStorm Water Drain,Domlur,2024-01-02\nGarbage,Unknown Ward,2023-02-02\n")
    _write(root, "road_crashes", "Station-wise_Total_Crashes_2024.csv",
           "Police Station,Total Crashes,Fatal Crashes\nJeevan Bhima Nagar,120,9\n")


def test_build_and_tools(tmp_path, monkeypatch):
    make_fixtures(tmp_path)
    monkeypatch.setenv("BLRGRAPH_DATA", str(tmp_path))
    monkeypatch.setenv("BLRGRAPH_DB", str(tmp_path / "bengaluru.db"))
    import blrgraph.build as build
    import blrgraph.server as server
    importlib.reload(build)
    importlib.reload(server)

    report = build.build(tmp_path / "bengaluru.db")
    assert report["gba_wards_2025"] == "2 wards, 1 adjacent pairs", report
    assert not any(v.startswith("FAILED") for v in report.values()), report
    assert "30 trees" in report["tree_census"]
    assert "1 rows had ward names not in the current map" in report["bbmp_grievances"]

    loc = server.locate(12.97, 77.61)
    assert loc["ward"]["name"] == "Indiranagar"
    assert loc["corporation"]["name"] == "Bengaluru East City Corporation"
    assert loc["nearest_police_station"]["distance_m"] < 50

    prof = server.ward_profile("16")
    assert prof["ward"]["name"] == "Domlur"
    m = {(x["metric"], x["period"]): x["value"] for x in prof["metrics"]}
    assert m[("population", "2011")] == 25000
    assert m[("grievances", "2023")] == 1 and m[("grievances", "2024")] == 1
    assert prof["largest_drains"][0]["length_in_ward_m"] > 1000

    ranked = server.rank_wards("trees_per_km2")
    assert ranked["wards"][0]["name"] == "Indiranagar"
    assert "error" in server.rank_wards("nope")

    near = server.nearby(12.97, 77.61, 2000)
    assert near[0]["distance_m"] == 0 and near[0]["type"] == "drain"  # drain passes through the point
    assert any(n["type"] == "police_station" for n in near)
    assert server.nearby(12.97, 77.61, 2000, type="police_station")[0]["distance_m"] < 50

    tps = server.find("jeevan", "traffic_police_station")[0]
    crash = {x["metric"]: x["value"] for x in server.neighbors(tps["id"])["metrics"]}
    assert crash["crashes_total"] == 120

    assert "error" in server.sql("DELETE FROM nodes")
    assert server.sql("SELECT COUNT(*) AS n FROM nodes WHERE type='ward'")["rows"][0]["n"] == 2

    adj = server.neighbors("ward:15", "ADJACENT_TO")["out"]
    assert adj[0]["to"]["name"] == "Domlur" and adj[0]["props"]["shared_boundary_m"] > 2000

    cats = server.list_datasets("water")
    assert any(d["id"] == "stormwater_drains" and d["in_graph"] for d in cats["datasets"])

    # The tools are reachable through the MCP protocol layer too.
    tools = asyncio.run(server.mcp.list_tools())
    names = {t.name for t in tools}
    assert {"locate", "ward_profile", "nearby", "rank_wards", "sql", "list_datasets", "find", "neighbors"} <= names
    res = asyncio.run(server.mcp.call_tool("ward_profile", {"ward": "Indiranagar"}))
    assert "Indiranagar" in json.dumps(res, default=str)
