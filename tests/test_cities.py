"""India registry, city-aware news queries, projection defaults, catalogue scope."""

import math

from shapely.geometry import Point

from ygg.catalog import CATALOG, by_id
from ygg.cities import CITIES, STATES, default_city, get_city
from ygg.events import GDELT_QUERIES, city_place_clause, gdelt_queries
from ygg.store import LAT0, LON0, Graph, to_metres


def test_registry_ids_unique_and_within_india():
    ids = [c.id for c in CITIES]
    assert len(ids) == len(set(ids))
    assert len(CITIES) >= 26
    for c in CITIES:
        assert 6 <= c.lat0 <= 37, c.id
        assert 68 <= c.lon0 <= 98, c.id
        assert c.state in {s.name for s in STATES}, c.id
        assert c.news_terms and c.news_terms[0] == c.name, c.id


def test_states_and_uts_counts():
    assert len(STATES) == 36
    assert sum(1 for s in STATES if s.kind == "state") == 28
    assert sum(1 for s in STATES if s.kind == "ut") == 8
    assert len({s.name for s in STATES}) == 36


def test_bengaluru_is_default_and_matches_projection_centre():
    c = default_city()
    assert c.id == "bengaluru"
    assert (c.lat0, c.lon0) == (LAT0, LON0) == (12.97, 77.59)
    assert get_city("delhi").name == "Delhi"


def test_news_query_contains_every_term_for_every_city():
    for c in CITIES:
        for etype, q in gdelt_queries(c).items():
            for term in c.news_terms:
                assert (f'"{term}"' if " " in term else term) in q, (c.id, etype, term)


def test_bengaluru_news_queries_unchanged():
    # Byte-identical to the original hard-coded strings.
    assert GDELT_QUERIES == {
        "waterlogging": '(Bengaluru OR Bangalore) (waterlogging OR flood OR flooded OR inundated)',
        "tree_fall": '(Bengaluru OR Bangalore) ("tree fall" OR uprooted OR "tree fell")',
        "air_quality": '(Bengaluru OR Bangalore) ("air quality" OR AQI OR pollution)',
        "heat": '(Bengaluru OR Bangalore) (heatwave OR "heat wave" OR hottest)',
        "water_shortage": '(Bengaluru OR Bangalore) ("water crisis" OR "water shortage" OR tanker)',
    }
    assert gdelt_queries() == GDELT_QUERIES


def test_single_term_city_place_clause():
    assert city_place_clause(get_city("delhi")) == "(Delhi OR \"New Delhi\")"
    assert city_place_clause(get_city("coimbatore")) == "Coimbatore"


def test_projection_default_unchanged():
    from shapely.geometry import box

    g = box(77.60, 12.96, 77.62, 12.98)
    default = to_metres(g)
    explicit = to_metres(g, LAT0, LON0)
    assert default.equals_exact(explicit, 1e-9)
    # Hand-computed reference: 0.01 deg lon at 12.97N ~ 1,086 m; 0.01 deg lat ~ 1,105 m.
    x0, y0, x1, y1 = default.bounds
    assert math.isclose(x1 - x0, 0.02 * 111_320 * math.cos(math.radians(12.97)), rel_tol=1e-9)
    assert math.isclose(y1 - y0, 0.02 * 110_540, rel_tol=1e-9)


def test_projection_other_city_centre_is_centred_on_that_city():
    delhi = get_city("delhi")
    p = to_metres(Point(delhi.lon0, delhi.lat0), delhi.lat0, delhi.lon0)
    assert p.x == 0 and p.y == 0


def test_add_city_nodes_idempotent(tmp_path):
    g = Graph(tmp_path / "registry.db")
    g.add_city_nodes()
    g.add_city_nodes()
    count = lambda sql: g.db.execute(sql).fetchone()[0]
    assert count("SELECT COUNT(*) FROM nodes WHERE type='city'") == len(CITIES)
    assert count("SELECT COUNT(*) FROM nodes WHERE type='state'") == len(STATES)
    assert count("SELECT COUNT(*) FROM edges WHERE rel='LOCATED_IN' AND src LIKE 'city:%'") == len(CITIES)
    # Every city LOCATED_IN an existing state node.
    dangling = count("SELECT COUNT(*) FROM edges e LEFT JOIN nodes n ON n.id=e.dst "
                     "WHERE e.rel='LOCATED_IN' AND n.id IS NULL")
    assert dangling == 0
    row = g.node("city:bengaluru")
    assert row["dataset"] == "registry"
    assert '"kind": "registry"' in row["props"] or '"kind":"registry"' in row["props"]
    ds = g.db.execute("SELECT publisher FROM datasets WHERE id='registry'").fetchone()
    assert ds is not None and "not a government" in ds[0]
    g.close()


def test_catalog_scope_defaults_and_india_entries():
    assert by_id("gba_wards_2025").scope == "bengaluru"
    assert by_id("stormwater_drains").scope == "bengaluru"
    assert by_id("cwc_reservoirs").scope == "india"
    india = [d for d in CATALOG if d.scope == "india"]
    ids = {d.id for d in india}
    for want in ["cpcb_aqi_india", "imd_district_rainfall", "census_2011_district_town",
                 "udise_plus_national", "nfhs_district_factsheets", "lgd_directory",
                 "bhuvan_admin_boundaries", "india_wris_groundwater", "morth_road_accidents",
                 "amrut_smart_cities", "cwc_reservoirs"]:
        assert want in ids, want
    loaders = {"cpcb_aqi_india": "aqi_india", "lgd_directory": "lgd_states",
               "census_2011_district_town": "census_districts", "udise_plus_national": "udise_states",
               "morth_road_accidents": "morth_states"}
    for d in india:
        assert d.load == loaders.get(d.id, ""), d.id  # the rest are catalogue only, no loader yet
    assert by_id("cpcb_aqi_india").load == "aqi_india"
    assert by_id("cpcb_aqi").load == "aqi"
    assert len({d.id for d in CATALOG}) == len(CATALOG)


def test_fetch_filter_for_india_aqi_has_no_city_filter():
    from ygg.fetch import DATAGOVIN_FILTERS

    assert DATAGOVIN_FILTERS["cpcb_aqi_india"] == {}
    assert DATAGOVIN_FILTERS["cpcb_aqi"] == {"state": "Karnataka", "city": "Bengaluru"}
