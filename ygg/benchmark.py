"""Benchmark predictions against news-derived event labels, with guards against over-tuning.

Predictions are rows (ward_id, period 'YYYY-MM', score in [0,1]) for one event type.

Rules this module enforces
  * Time split: tune on `tune_periods`, report on `test_periods`; the test set is scored
    once and its digest is recorded so repeated peeking is visible in the log.
  * Spatial hold-out: metrics per zone/corporation, plus a held-out-zone split helper.
  * Calibration (Brier, ECE) next to ranking quality (weighted AUC, precision@k).
  * A persistence baseline (same ward had an event in the previous year's same month).
    A model that does not beat it should not ship.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from .events import ward_month_labels


@dataclass
class Row:
    ward_id: str
    period: str
    score: float
    label: float  # label weight; 0 = no event observed
    group: str = ""


def weighted_auc(rows: list[Row]) -> float | None:
    """AUC where positives count with their label weight (Mann-Whitney with ties)."""
    pos = [(r.score, r.label) for r in rows if r.label > 0]
    neg = [r.score for r in rows if r.label == 0]
    if not pos or not neg:
        return None
    neg.sort()
    import bisect
    num = den = 0.0
    for s, w in pos:
        lo = bisect.bisect_left(neg, s)
        hi = bisect.bisect_right(neg, s)
        num += w * (lo + 0.5 * (hi - lo))
        den += w * len(neg)
    return num / den


def brier(rows: list[Row]) -> float:
    return sum((r.score - (1.0 if r.label > 0 else 0.0)) ** 2 for r in rows) / max(len(rows), 1)


def calibration(rows: list[Row], bins: int = 10) -> tuple[float, list[dict]]:
    buckets: dict[int, list[Row]] = defaultdict(list)
    for r in rows:
        buckets[min(int(r.score * bins), bins - 1)].append(r)
    table, ece, n = [], 0.0, len(rows)
    for b in range(bins):
        rs = buckets.get(b, [])
        if not rs:
            continue
        mean_p = sum(r.score for r in rs) / len(rs)
        rate = sum(1 for r in rs if r.label > 0) / len(rs)
        ece += len(rs) / n * abs(mean_p - rate)
        table.append({"bin": f"{b / bins:.1f}-{(b + 1) / bins:.1f}", "n": len(rs),
                      "mean_predicted": round(mean_p, 3), "observed_rate": round(rate, 3)})
    return ece, table


def precision_at_k(rows: list[Row], k: int) -> float | None:
    if not rows:
        return None
    top = sorted(rows, key=lambda r: -r.score)[:k]
    return sum(1 for r in top if r.label > 0) / len(top)


def persistence_baseline(rows: list[Row], labels: dict[tuple[str, str], float]) -> list[Row]:
    out = []
    for r in rows:
        y, m = r.period.split("-")
        prev = labels.get((r.ward_id, f"{int(y) - 1}-{m}"), 0.0)
        out.append(Row(r.ward_id, r.period, 1.0 if prev > 0 else 0.0, r.label, r.group))
    return out


def metrics(rows: list[Row], k: int = 10) -> dict:
    ece, table = calibration(rows)
    auc = weighted_auc(rows)
    return {"n": len(rows), "positives": sum(1 for r in rows if r.label > 0),
            "auc_weighted": None if auc is None else round(auc, 4),
            "brier": round(brier(rows), 4), "ece": round(ece, 4),
            f"precision_at_{k}": precision_at_k(rows, k), "calibration": table}


def ward_groups(con: sqlite3.Connection, level: str = "zone") -> dict[str, str]:
    return {r[0]: r[1] for r in con.execute(
        "SELECT e.src, n.name FROM edges e JOIN nodes n ON n.id=e.dst "
        "WHERE e.rel='LOCATED_IN' AND n.type=? AND e.src LIKE 'ward:%'", (level,))}


def zone_holdout(con: sqlite3.Connection, held_out: list[str], level: str = "zone") -> tuple[set, set]:
    """Split ward ids into (train, test) by holding out entire zones/corporations."""
    groups = ward_groups(con, level)
    test = {w for w, g in groups.items() if g in held_out}
    return set(groups) - test, test


def evaluate(con: sqlite3.Connection, etype: str, predictions: list[tuple[str, str, float]],
             test_periods: set[str], group_level: str = "zone", log: Path | None = None) -> dict:
    labels = ward_month_labels(con, etype)
    groups = ward_groups(con, group_level)
    rows = [Row(w, p, max(0.0, min(1.0, s)), labels.get((w, p), 0.0), groups.get(w, "unassigned"))
            for w, p, s in predictions if p in test_periods]
    if not rows:
        return {"error": "no predictions fall in the test periods"}
    base = persistence_baseline(rows, labels)
    per_group = {}
    for gname in sorted({r.group for r in rows}):
        sub = [r for r in rows if r.group == gname]
        m = metrics(sub)
        m.pop("calibration")
        per_group[gname] = m
    model_m, base_m = metrics(rows), metrics(base)
    worst = min((v["auc_weighted"] for v in per_group.values() if v["auc_weighted"] is not None), default=None)
    verdict = []
    if model_m["auc_weighted"] is not None and base_m["auc_weighted"] is not None \
            and model_m["auc_weighted"] <= base_m["auc_weighted"]:
        verdict.append("does not beat the persistence baseline")
    if model_m["ece"] > 0.1:
        verdict.append("poorly calibrated (ECE > 0.10)")
    if worst is not None and model_m["auc_weighted"] is not None and model_m["auc_weighted"] - worst > 0.15:
        verdict.append(f"uneven across {group_level}s (worst AUC {worst:.2f})")
    report = {
        "event_type": etype, "test_periods": sorted(test_periods), "model": model_m,
        "persistence_baseline": base_m, f"by_{group_level}": per_group,
        "ship": not verdict, "issues": verdict,
        "disclaimer": "Curated by AI from public data. Take it with a pinch of salt; "
                      "follow IMD, KSNDMC and GBA for official warnings.",
    }
    if log:
        digest = hashlib.sha256(json.dumps(sorted(test_periods)).encode()).hexdigest()[:12]
        log.parent.mkdir(parents=True, exist_ok=True)
        prior = [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []
        views = 1 + sum(1 for p in prior if p.get("test_digest") == digest and p.get("event_type") == etype)
        report["test_set_views"] = views
        if views > 3:
            report["issues"].append(f"test set scored {views} times; results may be over-tuned")
            report["ship"] = False
        with log.open("a") as f:
            f.write(json.dumps({"at": dt.datetime.now().isoformat(timespec="seconds"), "event_type": etype,
                                "test_digest": digest, "auc": model_m["auc_weighted"]}) + "\n")
    return report
