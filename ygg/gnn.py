"""Experimental graph neural network for ward-level waterlogging risk (plain PyTorch, CPU only).

Status: EXPERIMENTAL. Only validated on synthetic fixtures in tests/test_gnn.py. No real-world
results exist yet. A model must beat the persistence baseline in ygg.benchmark before it is shipped.

Design
  * Nodes are wards; edges are ADJACENT_TO (row-normalised, with self loops).
  * Static ward features come from metrics (drain length, counts, tree density, density),
    z-scored, with missing values set to 0 plus a missing-mask column.
  * Per (ward, month) inputs add: cyclical month (sin/cos), last year's label for the same
    month (own and neighbour mean), and last year's grievance total. Every label or
    grievance value used for period P is from a period strictly before P.
  * Two GCN layers (hidden 32, dropout), weighted BCE (positives weighted by event label_weight),
    temporal split (train periods < cutoff, test periods >= cutoff), early stopping on the last
    slice of the TRAIN periods, Platt scaling fitted on that same slice.
  * Runs on CPU only. The user's GPU (GTX 1650 Ti, 4 GB) has thermal issues, so CUDA is never used.

Every output dict carries DISCLAIMER.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import sqlite3
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

import numpy as np
import torch
import torch.nn.functional as F
from torch import nn

from . import benchmark
from .events import ward_month_labels

DISCLAIMER = "curated by AI so take it with a pinch of salt"
DEFAULT_EVENT = "waterlogging"
DEFAULT_LOG = Path("data") / "benchmark_log.jsonl"
PERIOD_FEATURES = ["month_sin", "month_cos", "label_lag12", "neighbour_label_lag12", "grievances_prev_year_log"]


# ---------------- periods ----------------

def shift_month(period: str, months: int) -> str:
    y, m = int(period[:4]), int(period[5:7])
    idx = y * 12 + (m - 1) + months
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def month_range(start: str, end: str) -> list[str]:
    out, cur = [], start
    while cur <= end:
        out.append(cur)
        cur = shift_month(cur, 1)
    return out


# ---------------- export ----------------

class GraphExport(NamedTuple):
    wards: list[str]          # ward node ids, sorted
    features: np.ndarray      # (N, F) static features: z-scored values then missing-mask columns
    feature_names: list[str]
    adj_norm: np.ndarray      # (N, N) row-normalised, self loops included
    adj_raw: np.ndarray       # (N, N) symmetric 0/1 ADJACENT_TO


def export_graph(con: sqlite3.Connection) -> GraphExport:
    wards = [r[0] for r in con.execute("SELECT id FROM nodes WHERE type='ward' ORDER BY id")]
    if not wards:
        raise ValueError("no ward nodes in the database; load wards first (python -m ygg.build)")
    idx = {w: i for i, w in enumerate(wards)}
    n = len(wards)

    # Raw static values: {feature: {ward_index: value}}
    raw: dict[str, dict[int, float]] = {}
    for node, metric, value in con.execute("SELECT node_id, metric, value FROM metrics WHERE node_id LIKE 'ward:%'"):
        if node not in idx or value is None:
            continue
        if metric.startswith("drain_length_m_"):
            key = "drain_length_m"
            raw.setdefault(key, {})
            raw[key][idx[node]] = raw[key].get(idx[node], 0.0) + float(value)
        elif metric.startswith("count_") or metric in ("trees_per_km2", "population_density_per_km2"):
            raw.setdefault(metric, {})[idx[node]] = float(value)
    names = sorted(raw)
    k = len(names)
    mat = np.full((n, k), np.nan)
    for j, name in enumerate(names):
        for i, v in raw[name].items():
            mat[i, j] = math.log1p(max(v, 0.0))
    missing = np.isnan(mat)
    z = np.zeros_like(mat)
    for j in range(k):
        col = mat[:, j]
        ok = ~missing[:, j]
        if ok.sum() == 0:
            continue
        mu = col[ok].mean()
        sd = col[ok].std()
        z[ok, j] = (col[ok] - mu) / (sd if sd > 0 else 1.0)
    features = np.hstack([z, missing.astype(float)])
    feature_names = names + [f"{nm}__missing" for nm in names]

    adj_raw = np.zeros((n, n))
    for src, dst in con.execute("SELECT src, dst FROM edges WHERE rel='ADJACENT_TO'"):
        if src in idx and dst in idx and src != dst:
            adj_raw[idx[src], idx[dst]] = 1.0
            adj_raw[idx[dst], idx[src]] = 1.0
    loop = adj_raw + np.eye(n)
    adj_norm = loop / loop.sum(axis=1, keepdims=True)
    return GraphExport(wards, features, feature_names, adj_norm, adj_raw)


# ---------------- per-period inputs ----------------

@dataclass
class Context:
    export: GraphExport
    labels: dict[tuple[str, str], float]
    grievances: dict[tuple[str, str], float]
    etype: str


def build_context(con: sqlite3.Connection, etype: str = DEFAULT_EVENT) -> Context:
    exp = export_graph(con)
    grievances = {(w, p): float(v) for w, p, v in con.execute(
        "SELECT node_id, period, value FROM metrics WHERE metric='grievances' AND node_id LIKE 'ward:%' "
        "AND value IS NOT NULL")}
    return Context(exp, ward_month_labels(con, etype), grievances, etype)


def period_features(ctx: Context, period: str) -> np.ndarray:
    """Inputs for one period. Uses only labels and grievances from periods strictly before `period`."""
    exp = ctx.export
    n = len(exp.wards)
    lag = shift_month(period, -12)                      # strictly before `period`
    own = np.array([ctx.labels.get((w, lag), 0.0) for w in exp.wards])
    deg = exp.adj_raw.sum(axis=1)
    nbr = np.where(deg > 0, exp.adj_raw @ own / np.maximum(deg, 1.0), 0.0)
    prev_year = str(int(period[:4]) - 1)                # whole year before `period`
    grv = np.array([math.log1p(ctx.grievances.get((w, prev_year), 0.0)) for w in exp.wards])
    m = int(period[5:7])
    sin, cos = math.sin(2 * math.pi * m / 12), math.cos(2 * math.pi * m / 12)
    cols = np.column_stack([np.full(n, sin), np.full(n, cos), own, nbr, grv])
    return np.hstack([exp.features, cols]).astype(np.float32)


# ---------------- model ----------------

class GCN(nn.Module):
    def __init__(self, d_in: int, hidden: int = 32, dropout: float = 0.3):
        super().__init__()
        self.lin1 = nn.Linear(d_in, hidden)
        self.lin2 = nn.Linear(hidden, 1)
        self.dropout = dropout

    def forward(self, X: torch.Tensor, A: torch.Tensor) -> torch.Tensor:
        H = F.relu(A @ self.lin1(X))
        H = F.dropout(H, self.dropout, self.training)
        return (A @ self.lin2(H)).squeeze(-1)          # logits, one per ward


def weighted_bce(logits: torch.Tensor, y: torch.Tensor, w: torch.Tensor) -> torch.Tensor:
    return (w * F.binary_cross_entropy_with_logits(logits, y, reduction="none")).sum() / w.sum()


@dataclass
class TrainedModel:
    model: GCN
    A: torch.Tensor
    ctx: Context
    platt_a: float
    platt_b: float
    calibrated: bool
    fit_periods: list[str]
    val_periods: list[str]
    test_periods: list[str]
    summary: dict = field(default_factory=dict)


def _configure_cpu(seed: int) -> None:
    # Keep the laptop cool: few threads, CPU only.
    torch.set_num_threads(min(4, max(1, (os.cpu_count() or 2) // 2)))
    torch.manual_seed(seed)
    np.random.seed(seed)


def train(con: sqlite3.Connection, cutoff: str, etype: str = DEFAULT_EVENT, seed: int = 0,
          hidden: int = 32, dropout: float = 0.3, lr: float = 0.01, weight_decay: float = 5e-4,
          max_epochs: int = 200, patience: int = 20, val_frac: float = 0.2) -> TrainedModel:
    _configure_cpu(seed)
    ctx = build_context(con, etype)
    if not ctx.labels:
        raise ValueError("no labelled events of this type in the database")
    months = sorted({p for _, p in ctx.labels})
    all_periods = month_range(months[0], months[-1])
    train_p = [p for p in all_periods if p < cutoff]
    test_p = [p for p in all_periods if p >= cutoff]
    if len(train_p) < 6 or not test_p:
        raise ValueError(f"need at least 6 train months before {cutoff} and some test months after it "
                         f"(got {len(train_p)} train, {len(test_p)} test)")
    n_val = max(1, round(len(train_p) * val_frac))
    fit_p, val_p = train_p[:-n_val], train_p[-n_val:]    # validation slice comes from TRAIN periods only

    wards = ctx.export.wards
    targets: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    cache: dict[str, torch.Tensor] = {}
    for p in train_p + test_p:
        y = np.array([1.0 if ctx.labels.get((w, p), 0.0) > 0 else 0.0 for w in wards], dtype=np.float32)
        wt = np.array([ctx.labels.get((w, p), 0.0) if yy else 1.0 for w, yy in zip(wards, y)], dtype=np.float32)
        targets[p] = (y, wt)
        cache[p] = torch.from_numpy(period_features(ctx, p))
    A = torch.from_numpy(ctx.export.adj_norm.astype(np.float32))

    def tensors(p):
        y, wt = targets[p]
        return torch.from_numpy(y), torch.from_numpy(wt)

    model = GCN(cache[train_p[0]].shape[1], hidden, dropout)
    opt = torch.optim.Adam(model.parameters(), lr=lr, weight_decay=weight_decay)
    rng = np.random.default_rng(seed)
    best, best_state, best_epoch, bad, history = math.inf, None, 0, 0, []
    for epoch in range(max_epochs):
        model.train()
        for i in rng.permutation(len(fit_p)):
            p = fit_p[i]
            y, wt = tensors(p)
            opt.zero_grad()
            loss = weighted_bce(model(cache[p], A), y, wt)
            loss.backward()
            opt.step()
        model.eval()
        with torch.no_grad():
            vl = float(np.mean([weighted_bce(model(cache[p], A), *tensors(p)).item() for p in val_p]))
        history.append(round(vl, 5))
        if vl < best - 1e-5:
            best, best_epoch, bad = vl, epoch, 0
            best_state = {k: v.clone() for k, v in model.state_dict().items()}
        else:
            bad += 1
            if bad >= patience:
                break
    model.load_state_dict(best_state)
    model.eval()

    # Platt scaling on the validation slice (unweighted: calibrate to P(any event)).
    with torch.no_grad():
        val_logits = torch.cat([model(cache[p], A) for p in val_p])
        val_y = torch.cat([tensors(p)[0] for p in val_p])
    a = torch.ones(1, requires_grad=True)
    b = torch.zeros(1, requires_grad=True)
    calibrated = bool(val_y.sum() > 0 and (val_y == 0).sum() > 0)
    if calibrated:
        opt2 = torch.optim.LBFGS([a, b], max_iter=100)

        def closure():
            opt2.zero_grad()
            l = F.binary_cross_entropy_with_logits(a * val_logits + b, val_y)
            l.backward()
            return l
        opt2.step(closure)
    summary = {
        "event_type": etype, "cutoff": cutoff, "seed": seed, "device": "cpu",
        "torch_threads": torch.get_num_threads(),
        "n_wards": len(wards), "n_features": cache[train_p[0]].shape[1],
        "fit_periods": [fit_p[0], fit_p[-1]], "val_periods": [val_p[0], val_p[-1]],
        "test_periods": [test_p[0], test_p[-1]],
        "epochs_run": len(history), "best_epoch": best_epoch, "best_val_loss": round(best, 5),
        "platt_a": round(float(a.item()), 4), "platt_b": round(float(b.item()), 4),
        "calibrated_on_val": calibrated, "val_loss_history": history,
        "disclaimer": DISCLAIMER,
    }
    return TrainedModel(model, A, ctx, float(a.item()), float(b.item()), calibrated,
                        fit_p, val_p, test_p, summary)


def predict(tm: TrainedModel, periods: list[str] | None = None) -> list[tuple[str, str, float]]:
    """(ward_id, period, calibrated score) triples; default periods are the test periods."""
    periods = periods if periods is not None else tm.test_periods
    tm.model.eval()
    out = []
    with torch.no_grad():
        for p in periods:
            logits = tm.model(torch.from_numpy(period_features(tm.ctx, p)), tm.A)
            probs = torch.sigmoid(tm.platt_a * logits + tm.platt_b).numpy()
            out.extend((w, p, float(s)) for w, s in zip(tm.ctx.export.wards, probs))
    return out


# ---------------- CLI ----------------

def main(argv: list[str]) -> int:
    """python -m ygg.gnn train --db PATH --cutoff YYYY-MM [--event waterlogging] [--seed 0]"""
    ap = argparse.ArgumentParser(prog="python -m ygg.gnn")
    sub = ap.add_subparsers(dest="cmd", required=True)
    tr = sub.add_parser("train", help="train on periods before the cutoff, score the rest once")
    tr.add_argument("--db", default=os.environ.get("YGG_DB", "data/bengaluru.db"))
    tr.add_argument("--cutoff", required=True, help="first test month, YYYY-MM")
    tr.add_argument("--event", default=DEFAULT_EVENT)
    tr.add_argument("--seed", type=int, default=0)
    tr.add_argument("--log", default=str(DEFAULT_LOG))
    args = ap.parse_args(argv)

    if not os.path.exists(args.db):
        print(f"refusing to run: database {args.db} does not exist (build it first with python -m ygg.build)",
              file=sys.stderr)
        return 2
    con = sqlite3.connect(args.db)
    try:
        n_events = con.execute("SELECT COUNT(*) FROM nodes WHERE type='event'").fetchone()[0]
        n_wards = con.execute("SELECT COUNT(*) FROM nodes WHERE type='ward'").fetchone()[0]
        if n_events == 0:
            print(f"refusing to run: {args.db} has no event nodes. Run python -m ygg.events first.",
                  file=sys.stderr)
            return 2
        if n_wards == 0:
            print(f"refusing to run: {args.db} has no ward nodes. Run python -m ygg.build first.",
                  file=sys.stderr)
            return 2
        tm = train(con, args.cutoff, args.event, args.seed)
        preds = predict(tm)
        test_periods = set(tm.test_periods)
        report = benchmark.evaluate(con, args.event, preds, test_periods, log=Path(args.log))
    finally:
        con.close()
    print(json.dumps({"training": tm.summary, "evaluation": report, "disclaimer": DISCLAIMER},
                     indent=2, default=str))
    return 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1:]))
