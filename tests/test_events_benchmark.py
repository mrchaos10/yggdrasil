import datetime as dt
import json

from opengnn.benchmark import Row, calibration, evaluate, weighted_auc, zone_holdout
from opengnn.events import (Article, Gazetteer, classify, dedupe, extract, label_weight,
                            parse_gdelt, store_events, coverage)
from opengnn.store import Graph
from shapely.geometry import box

GDELT_SAMPLE = json.dumps({"articles": [
    {"url": "https://a.example/1", "title": "Heavy rain leaves HSR Layout waterlogged, traffic crawls",
     "seendate": "20251014T081500Z", "domain": "a.example", "language": "English"},
    {"url": "https://b.example/2", "title": "HSR Layout residents wade through knee-deep water",
     "seendate": "20251015T060000Z", "domain": "b.example", "language": "English"},
    {"url": "https://a.example/1", "title": "duplicate url", "seendate": "20251014T090000Z", "domain": "a.example"},
    {"url": "https://c.example/3", "title": "Tree uprooted on Domlur service road",
     "seendate": "20251020T100000Z", "domain": "c.example"},
    {"url": "https://d.example/4", "title": "Layout plans approved for new park", "seendate": "20251021T100000Z",
     "domain": "d.example"},
    {"url": "https://e.example/5", "title": "HSR Layout flooded again", "seendate": "20251101T100000Z",
     "domain": "e.example"},
]})


def test_extract_and_dedupe():
    arts = parse_gdelt(GDELT_SAMPLE)
    assert len(arts) == 6 and arts[0].published == dt.date(2025, 10, 14)
    assert classify("Tree uprooted on road") == "tree_fall"
    assert classify("Layout plans approved") is None
    gaz = Gazetteer([("ward:174", "HSR Layout"), ("ward:16", "Domlur"), ("ward:9", "Layout")])
    assert gaz.find("HSR Layout waterlogged") == ["ward:174"]  # longer name wins over 'Layout'
    events = dedupe(extract(arts, gaz))
    hsr = sorted((e for e in events if e.ward_id == "ward:174"), key=lambda e: e.date)
    # 14 and 15 Oct merge (same window, duplicate URL dropped); 1 Nov is a separate event.
    assert [len(e.articles) for e in hsr] == [2, 1]
    assert hsr[0].outlets == {"a.example", "b.example"}
    assert any(e.type == "tree_fall" and e.ward_id == "ward:16" for e in events)


def test_label_weight_penalises_heavy_coverage():
    quiet = label_weight(2, ward_coverage=4, corroborated=False, median_coverage=4)
    loud = label_weight(2, ward_coverage=64, corroborated=False, median_coverage=4)
    corroborated = label_weight(1, ward_coverage=64, corroborated=True, median_coverage=4)
    assert loud < quiet
    assert corroborated > loud


def test_store_and_corroborate(tmp_path):
    g = Graph(tmp_path / "g.db")
    g.add_node("ward:174", "ward", "HSR Layout", box(77.63, 12.90, 77.66, 12.93))
    g.set_metric("ward:174", "grievances:Storm Water Drain", 7, "2025-10")
    arts = parse_gdelt(GDELT_SAMPLE)
    gaz = Gazetteer([("ward:174", "HSR Layout")])
    n = store_events(g, dedupe(extract(arts, gaz)), coverage(arts, gaz))
    assert n == 2
    rows = g.db.execute("SELECT id, props FROM nodes WHERE type='event' ORDER BY id").fetchall()
    props = {r[0]: json.loads(r[1]) for r in rows}
    assert props["event:waterlogging:174:2025-10-14"]["official_corroboration"] is True
    assert props["event:waterlogging:174:2025-11-01"]["official_corroboration"] is False
    assert props["event:waterlogging:174:2025-10-14"]["evidence"][0]["url"].startswith("https://")


def test_metrics_and_guards(tmp_path):
    rows = [Row("w1", "2025-10", 0.9, 1.0), Row("w2", "2025-10", 0.8, 0.0), Row("w3", "2025-10", 0.1, 0.0),
            Row("w4", "2025-10", 0.7, 0.5)]
    assert abs(weighted_auc(rows) - (1.0 * 1.0 + 0.5 * 0.5) / 1.5) < 1e-9
    ece, table = calibration(rows)
    assert 0 <= ece <= 1 and sum(t["n"] for t in table) == 4

    g = Graph(tmp_path / "g.db")
    for i, zone in ((1, "East"), (2, "East"), (3, "West"), (4, "West")):
        g.add_node(f"ward:{i}", "ward", f"W{i}", box(77.6 + i * 0.01, 12.9, 77.61 + i * 0.01, 12.91))
        g.add_node(f"zone:{zone}", "zone", zone, box(77.5, 12.8, 77.8, 13.0))
        g.add_edge(f"ward:{i}", f"zone:{zone}", "LOCATED_IN")
    # Events: ward 1 floods in Oct 2024 and Oct 2025; ward 3 only in 2025.
    for w, d in (("ward:1", "2024-10-10"), ("ward:1", "2025-10-12"), ("ward:3", "2025-10-03")):
        eid = f"event:waterlogging:{w}:{d}"
        g.add_node(eid, "event", eid, None, {"event_type": "waterlogging", "date": d, "label_weight": 1.0})
        g.add_edge(eid, w, "OCCURRED_IN")
    g.commit()
    train, test = zone_holdout(g.db, ["West"])
    assert test == {"ward:3", "ward:4"} and train == {"ward:1", "ward:2"}

    preds = [("ward:1", "2025-10", 0.9), ("ward:2", "2025-10", 0.2), ("ward:3", "2025-10", 0.8),
             ("ward:4", "2025-10", 0.1)]
    log = tmp_path / "log.jsonl"
    rep = evaluate(g.db, "waterlogging", preds, {"2025-10"}, log=log)
    assert rep["model"]["auc_weighted"] == 1.0
    assert rep["persistence_baseline"]["auc_weighted"] < 1.0   # baseline misses ward 3
    assert set(rep["by_zone"]) == {"East", "West"}
    assert "pinch of salt" in rep["disclaimer"]
    for _ in range(3):
        rep = evaluate(g.db, "waterlogging", preds, {"2025-10"}, log=log)
    assert rep["test_set_views"] == 4 and rep["ship"] is False
    assert any("over-tuned" in i for i in rep["issues"])
