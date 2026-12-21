"""National files: LGD state codes, Census 2011 districts, MoRTH and UDISE+ state tables.

Fixtures are real-structure extracts:
- census_pca_sample.xlsx: verbatim header and India/STATE/DISTRICT rows (Total, Rural, Urban) for
  Karnataka (four districts, one with a trailing space in the name), Daman & Diu, Dadra & Nagar Haveli
  and Delhi, copied from the 2011 Primary Census Abstract.
- morth_ra2025_tables_5_1_5_6.txt and udise_2024_25_table_2_2.txt: the published tables as extracted
  text (all 36 States/UTs), so the parsers see the same line structure as the full PDFs.
- lgd_states_uts.csv: the complete LGD state and UT list (36 rows).
"""

import json
import shutil
from pathlib import Path

import pytest

import ygg.build as build
from ygg import sources
from ygg.build import Builder
from ygg.catalog import by_id
from ygg.cities import STATES
from ygg.store import Graph

FIX = Path(__file__).parent / "fixtures"
STATE_NAMES = [s.name for s in STATES]
CENSUS = FIX / "census_pca_sample.xlsx"


def _read(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


def _stage(tmp_path, monkeypatch, *, census=True, lgd=True, morth=False, udise=False):
    raw = tmp_path / "raw"
    monkeypatch.setattr(build, "RAW", raw)
    if census:
        (raw / "census_2011_district_town").mkdir(parents=True)
        shutil.copy(CENSUS, raw / "census_2011_district_town" / "PCA_2011_india_state_district.xlsx")
    if lgd:
        (raw / "lgd_directory").mkdir(parents=True)
        shutil.copy(FIX / "lgd_states_uts.csv", raw / "lgd_directory" / "lgd_states_uts.csv")
    if morth:
        (raw / "morth_road_accidents").mkdir(parents=True)
        (raw / "morth_road_accidents" / "RA2025.pdf").write_bytes(b"%PDF-1.4 placeholder")
    if udise:
        (raw / "udise_plus_national").mkdir(parents=True)
        (raw / "udise_plus_national" / "UDISE_2024_25_booklet_existing.pdf").write_bytes(b"%PDF-1.4 placeholder")
    return raw


def _graph(tmp_path, name="g.db") -> Graph:
    g = Graph(tmp_path / name)
    g.add_city_nodes()
    return g


# ---------------- Census parser ----------------

def test_census_uses_total_rows_and_keeps_rural_urban_as_population_split():
    c = sources.census_rows(sources.read_census_pca(CENSUS))
    kar = c["states"]["29"]["metrics"]
    assert kar["population"] == 61095297
    assert kar["population_rural"] + kar["population_urban"] == kar["population"]
    bangalore = next(d for d in c["districts"] if d["state_code"] == "29" and d["district_code"] == "572")
    assert bangalore["name"] == "Bangalore"
    assert bangalore["metrics"]["population"] == 9621551  # the Total row only, not Total + Rural + Urban
    assert bangalore["metrics"]["population_urban"] == 8749944
    assert {d["name"] for d in c["districts"]} == {"Bangalore", "Bangalore Rural", "Mysore", "Bagalkot"}
    assert c["india"]["population"] == 1210854977


def test_census_rejects_sub_district_rows(tmp_path):
    rows = sources.read_census_pca(CENSUS)
    for r in rows:
        if r["Level"] == "DISTRICT":
            r["Subdistt"] = "00001"
    with pytest.raises(ValueError, match="sub-district"):
        sources.census_rows(rows)


def test_census_rejects_totals_that_do_not_add_up():
    rows = sources.read_census_pca(CENSUS)
    for r in rows:
        if r["Level"] == "DISTRICT" and r["District"] == "572" and r["TRU"] == "Total":
            r["TOT_M"] += 1
    with pytest.raises(ValueError, match="do not add up"):
        sources.census_rows(rows)


# ---------------- LGD and registry ----------------

def test_lgd_states_attach_codes_to_registry_nodes(tmp_path, monkeypatch):
    _stage(tmp_path, monkeypatch)
    g = _graph(tmp_path)
    report = Builder(g).lgd_states(by_id("lgd_directory"))
    assert report == "36 state/UT rows matched to registry states, 0 created"
    kar = json.loads(g.node("state:karnataka")["props"])
    assert kar["lgd_state_code"] == "29" and kar["census2011_code"] == "29"
    assert kar["kind"] == "registry"  # registry props are kept
    dnhdd = json.loads(g.node("state:dadra-and-nagar-haveli-and-daman-and-diu")["props"])
    assert dnhdd["lgd_state_code"] == "38" and "census2011_code" not in dnhdd  # LGD leaves the census code blank
    telangana = json.loads(g.node("state:telangana")["props"])
    assert telangana["lgd_state_code"] == "36" and "census2011_code" not in telangana  # 2011 code is '00'


def test_registry_rerun_keeps_loaded_props_and_counts(tmp_path, monkeypatch):
    _stage(tmp_path, monkeypatch)
    g = _graph(tmp_path)
    Builder(g).lgd_states(by_id("lgd_directory"))
    before = g.db.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
    g.add_city_nodes()  # the registry is re-applied, as build() does on every run
    g.commit()
    assert g.db.execute("SELECT COUNT(*) FROM nodes").fetchone()[0] == before
    assert json.loads(g.node("state:karnataka")["props"])["lgd_state_code"] == "29"


# ---------------- Census loader ----------------

def test_census_loader_districts_states_metrics_and_city_links(tmp_path, monkeypatch):
    _stage(tmp_path, monkeypatch)
    g = _graph(tmp_path)
    b = Builder(g)

    def dst_of(src, like):
        return [r[0] for r in g.db.execute("SELECT dst FROM edges WHERE src=? AND rel='LOCATED_IN' AND dst LIKE ?",
                                           (src, like))]

    b.lgd_states(by_id("lgd_directory"))
    report = b.census_districts(by_id("census_2011_district_town"))
    assert "4 districts LOCATED_IN a state" in report
    assert g.db.execute("SELECT COUNT(*) FROM nodes WHERE type='district'").fetchone()[0] == 4
    assert dst_of("district:29-572", "%") == ["state:karnataka"]

    def metric(node, name, period="2011"):
        return g.db.execute("SELECT value FROM metrics WHERE node_id=? AND metric=? AND period=?",
                            (node, name, period)).fetchone()[0]

    assert metric("district:29-572", "population") == 9621551
    literates, pop7 = 7512276, 9621551 - 1052837  # population aged 7 and over = total - 0-6
    assert metric("district:29-572", "literacy_rate_7plus_pct") == round(100 * literates / pop7, 2)
    assert metric("state:karnataka", "population") == 61095297
    # Daman & Diu (25) and Dadra & Nagar Haveli (26) are one UT in LGD: their counts are summed.
    assert metric("state:dadra-and-nagar-haveli-and-daman-and-diu", "population") == 243247 + 343709

    # City registry entries are placed in the same-named district of their state.
    assert dst_of("city:bengaluru", "district:%") == ["district:29-572"]
    assert dst_of("city:mysuru", "district:%") == ["district:29-577"]
    assert dst_of("city:delhi", "district:%") == []
    assert dst_of("city:delhi", "%") == ["state:delhi"]


def test_census_loader_is_repeatable(tmp_path, monkeypatch):
    _stage(tmp_path, monkeypatch)
    g = _graph(tmp_path)
    b = Builder(g)
    b.lgd_states(by_id("lgd_directory"))
    b.census_districts(by_id("census_2011_district_town"))
    first = [g.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("nodes", "edges", "metrics")]
    b.census_districts(by_id("census_2011_district_town"))
    again = [g.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("nodes", "edges", "metrics")]
    assert first == again


# ---------------- MoRTH and UDISE parsers ----------------

def test_morth_tables_parse_all_states_and_match_published_totals():
    out = sources.parse_morth_state_tables(_read("morth_ra2025_tables_5_1_5_6.txt"), STATE_NAMES)
    assert out["year"] == "2025" and out["years"] == [2021, 2022, 2023, 2024, 2025]
    assert len(out["accidents"]) == len(out["deaths"]) == 36
    assert out["accidents_total"] == 503945 and out["deaths_total"] == 184769
    assert out["accidents"]["Karnataka"] == 43141 and out["deaths"]["Karnataka"] == 12343
    assert out["accidents"]["Dadra and Nagar Haveli and Daman and Diu"] == 153  # name wraps over lines in Table 5.6
    assert out["deaths"]["Dadra and Nagar Haveli and Daman and Diu"] == 108
    assert out["accidents"]["Ladakh"] == 369 and out["deaths"]["Lakshadweep"] == 1


def test_morth_parser_rejects_a_changed_value():
    text = _read("morth_ra2025_tables_5_1_5_6.txt")
    assert text.count("43,141 79") == 1
    with pytest.raises(ValueError, match="published total"):
        sources.parse_morth_state_tables(text.replace("43,141 79", "43,142 79"), STATE_NAMES)


def test_udise_table_parses_and_sums_to_india_row():
    out = sources.parse_udise_state_table(_read("udise_2024_25_table_2_2.txt"), STATE_NAMES)
    assert out["india"]["schools"] == 1471473
    assert len(out["states"]) == 36
    kar = out["states"]["Karnataka"]
    assert (kar["schools"], kar["enrolments"], kar["teachers"], kar["pupil_teacher_ratio"]) == (74859, 11780251, 452602, 26)
    assert out["states"]["Dadra and Nagar Haveli and Daman and Diu"]["schools"] == 433  # wrapped name


def test_udise_parser_rejects_a_changed_value():
    text = _read("udise_2024_25_table_2_2.txt")
    assert text.count("74859 11780251") == 1
    with pytest.raises(ValueError, match="sum"):
        sources.parse_udise_state_table(text.replace("74859 11780251", "74860 11780251"), STATE_NAMES)


# ---------------- Loaders end to end (PDF text supplied from the fixtures) ----------------

def test_build_loads_national_files_and_is_repeatable(tmp_path, monkeypatch):
    _stage(tmp_path, monkeypatch, morth=True, udise=True)
    texts = {"morth": _read("morth_ra2025_tables_5_1_5_6.txt"), "udise": _read("udise_2024_25_table_2_2.txt")}
    monkeypatch.setattr(build, "pdf_text", lambda path: texts["morth" if "morth" in str(path) else "udise"])
    only = {"lgd_directory", "census_2011_district_town", "udise_plus_national", "morth_road_accidents"}
    db = tmp_path / "out.db"
    report = build.build(db, only)
    assert all(not v.startswith("FAILED") for v in report.values()), report
    g = Graph(db)
    assert g.db.execute("SELECT value FROM metrics WHERE node_id='state:karnataka' AND metric='road_accidents' "
                        "AND period='2025'").fetchone()[0] == 43141
    assert g.db.execute("SELECT value FROM metrics WHERE node_id='state:karnataka' AND metric='schools' "
                        "AND period='2024-25'").fetchone()[0] == 74859
    assert g.db.execute("SELECT COUNT(*) FROM datasets WHERE id IN (?,?,?,?)",
                        ("lgd_directory", "census_2011_district_town", "udise_plus_national",
                         "morth_road_accidents")).fetchone()[0] == 4
    counts = [g.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("nodes", "edges", "metrics")]
    g.close()
    build.build(db, only)  # a second run replaces rows in place and adds nothing
    g = Graph(db)
    assert [g.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("nodes", "edges", "metrics")] == counts
    g.close()
