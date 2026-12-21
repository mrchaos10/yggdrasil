"""GNN tests on SYNTHETIC fixtures only. Wards, adjacency, metrics and events are generated here
(names start with SYNTH-). Nothing in this file is real-world data or a real-world result."""

import json
import math

import numpy as np
import pytest

torch = pytest.importorskip("torch")

from shapely.geometry import box  # noqa: E402

from ygg import benchmark, gnn  # noqa: E402
from ygg.store import Graph  # noqa: E402


def make_synthetic_db(path, seed: int = 0, side: int = 4, start: str = "2022-01", end: str = "2024-06"):
    """side x side grid of SYNTH wards with 4-neighbour adjacency and random monsoon-shaped events."""
    rng = np.random.default_rng(seed)
    g = Graph(path)
    n = side * side
    ids = [f"ward:synth{i:02d}" for i in range(n)]
    for i, wid in enumerate(ids):
        x, y = i % side, i // side
        g.add_node(wid, "ward", f"SYNTH-W{i:02d}", box(77.0 + x * 0.01, 12.0 + y * 0.01,
                                                      77.01 + x * 0.01, 12.01 + y * 0.01))
        g.set_metric(wid, "drain_length_m_major", float(rng.uniform(0, 3000)), "2022", "synthetic")
        g.set_metric(wid, "count_school", float(rng.integers(0, 8)), "", "synthetic")
        g.set_metric(wid, "population_density_per_km2", float(rng.uniform(2000, 30000)), "2011", "synthetic")
        if i != 0:  # ward 0 deliberately lacks tree density: must become 0 plus a missing flag
            g.set_metric(wid, "trees_per_km2", float(rng.uniform(0, 300)), "2025-07", "synthetic")
        for y_ in ("2022", "2023", "2024"):
            g.set_metric(wid, "grievances", float(rng.integers(0, 40)), y_, "synthetic")
    for i, a in enumerate(ids):
        x, y = i % side, i // side
        for dx, dy in ((1, 0), (0, 1)):
            nx, ny = x + dx, y + dy
            if nx < side and ny < side:
                b = ids[ny * side + nx]
                g.add_edge(a, b, "ADJACENT_TO", {"shared_boundary_m": 100}, "synthetic")
                g.add_edge(b, a, "ADJACENT_TO", {"shared_boundary_m": 100}, "synthetic")
    months = gnn.month_range(start, end)
    for p in months:
        m = int(p[5:7])
        monsoon = 0.25 if m in (6, 7, 8, 9) else 0.02
        for i, wid in enumerate(ids):
            drain = 0.5 if i % 3 == 0 else 0.0
            if rng.random() < min(0.9, monsoon + drain * monsoon * 2):
                date = f"{p}-{int(rng.integers(1, 28)):02d}"
                eid = f"event:waterlogging:synth{i:02d}:{date}"
                g.add_node(eid, "event", f"SYNTH event {eid}", None,
                           {"event_type": "waterlogging", "date": date, "label_weight": 0.8,
                            "synthetic": True}, "synthetic")
                g.add_edge(eid, wid, "OCCURRED_IN", {"date": date}, "synthetic")
    g.commit()
    return g


@pytest.fixture()
def db(tmp_path):
    g = make_synthetic_db(tmp_path / "synthetic.db")
    yield g
    g.close()


def test_export_shapes(db):
    exp = gnn.export_graph(db.db)
    n = len(exp.wards)
    assert n == 16
    assert exp.features.shape == (n, len(exp.feature_names))   # z-scores then missing masks
    assert exp.adj_norm.shape == (n, n) and exp.adj_raw.shape == (n, n)
    assert np.allclose(exp.adj_norm.sum(axis=1), 1.0)           # row-normalised
    assert np.all(np.diag(exp.adj_raw) == 0) and np.allclose(exp.adj_raw, exp.adj_raw.T)
    assert np.isfinite(exp.features).all()
    assert exp.adj_raw.sum() == 2 * 24                            # 4x4 grid: 24 undirected pairs


def test_missing_values_zero_and_flagged(db):
    exp = gnn.export_graph(db.db)
    j = exp.feature_names.index("trees_per_km2")
    k = exp.feature_names.index("trees_per_km2__missing")
    i0 = exp.wards.index("ward:synth00")
    assert exp.features[i0, j] == 0.0 and exp.features[i0, k] == 1.0
    others = [i for i in range(len(exp.wards)) if i != i0]
    assert np.all(exp.features[others, k] == 0.0)


def test_no_future_leakage(db):
    period = "2023-06"
    ctx = gnn.build_context(db.db)
    before = gnn.period_features(ctx, period)
    # Remove every event on or after the period: labels >= P must not influence features for P.
    ids = [r[0] for r in db.db.execute(
        "SELECT id FROM nodes WHERE type='event' AND json_extract(props,'$.date') >= ?", (period,))]
    assert ids, "fixture should contain later events"
    for eid in ids:
        db.db.execute("DELETE FROM edges WHERE src=?", (eid,))
        db.db.execute("DELETE FROM nodes WHERE id=?", (eid,))
    db.commit()
    after = gnn.period_features(gnn.build_context(db.db), period)
    assert np.array_equal(before, after)
    # Sanity: labels from before P (the 12-month lag) do feed the features.
    lag_col = gnn.PERIOD_FEATURES.index("label_lag12") - len(gnn.PERIOD_FEATURES)
    assert np.any(after[:, lag_col] != 0)


def test_lag_is_strictly_before_period():
    assert gnn.shift_month("2024-01", -12) == "2023-01" < "2024-01"
    assert gnn.month_range("2023-11", "2024-02") == ["2023-11", "2023-12", "2024-01", "2024-02"]


def test_shapes_and_seeded_determinism(db):
    kwargs = dict(cutoff="2024-01", max_epochs=5, patience=5)
    a = gnn.train(db.db, seed=7, **kwargs)
    b = gnn.train(db.db, seed=7, **kwargs)
    pa, pb = gnn.predict(a), gnn.predict(b)
    assert len(pa) == 16 * len(a.test_periods) and all(p >= "2024-01" for _, p, _ in pa)
    assert all(0.0 <= s <= 1.0 for _, _, s in pa)
    assert [t[:2] for t in pa] == [t[:2] for t in pb]
    assert np.allclose([t[2] for t in pa], [t[2] for t in pb])
    assert a.summary["disclaimer"] == gnn.DISCLAIMER and a.summary["device"] == "cpu"
    assert a.summary["fit_periods"][1] < a.summary["val_periods"][0]   # validation is after fit, both before cutoff
    assert a.summary["val_periods"][1] < "2024-01"


def test_evaluate_integration(db, tmp_path):
    tm = gnn.train(db.db, cutoff="2024-01", max_epochs=5, patience=5)
    preds = gnn.predict(tm)
    log = tmp_path / "benchmark_log.jsonl"
    rep = benchmark.evaluate(db.db, "waterlogging", preds, set(tm.test_periods), log=log)
    assert "model" in rep and "persistence_baseline" in rep
    assert "pinch of salt" in rep["disclaimer"]
    assert rep["model"]["n"] == 16 * len(tm.test_periods)
    assert json.loads(log.read_text().splitlines()[0])["event_type"] == "waterlogging"


def test_cli_refuses_empty_db(tmp_path, capsys):
    empty = tmp_path / "empty.db"
    Graph(empty).close()   # schema only: no wards, no events
    rc = gnn.main(["train", "--db", str(empty), "--cutoff", "2024-01", "--log", str(tmp_path / "l.jsonl")])
    assert rc == 2
    assert "no event nodes" in capsys.readouterr().err
    assert not (tmp_path / "l.jsonl").exists()


def test_cli_refuses_missing_db(tmp_path, capsys):
    rc = gnn.main(["train", "--db", str(tmp_path / "nope.db"), "--cutoff", "2024-01"])
    assert rc == 2 and "does not exist" in capsys.readouterr().err


def test_cli_train_on_synthetic(db, tmp_path, capsys):
    db.close()
    rc = gnn.main(["train", "--db", str(tmp_path / "synthetic.db"), "--cutoff", "2024-01",
                   "--log", str(tmp_path / "log.jsonl")])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["disclaimer"] == gnn.DISCLAIMER
    assert out["evaluation"]["event_type"] == "waterlogging"
    assert (tmp_path / "log.jsonl").exists()
