"""Run the whole Yggdrasil pipeline as far as the local data allows.

    python -m ygg.run_all [--city bengaluru] [--cutoff YYYY-MM] [--skip-fetch]

Stages, each reported as done, skipped (with reason) or blocked (needs the user):
  1. status  table of catalogue datasets in data/raw/<id>/, with page and save folder for missing ones
  2. fetch   automatic download of each missing dataset; failures become "needs manual download"
  3. build   ygg.build, only when the ward file (gba_wards_2025) is present
  4. events  ygg.events over the last 365 days, only when the graph has wards (respects GDELT throttle)
  5. gnn     ygg.gnn train, only when event nodes exist; cutoff defaults to 3 months before the latest event

Exit code 1 when any stage is blocked, otherwise 0. CPU only: CUDA is hidden from torch.
Bot checks and TLS errors are reported, never bypassed. The only key used is DATAGOVIN_API_KEY
from the environment, and its value is never printed.
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib
import json
import os
import re
import sqlite3
import ssl
import sys
import urllib.error
from dataclasses import dataclass
from pathlib import Path

from . import build, events, fetch
from .catalog import CATALOG, Dataset
from .cities import default_city, get_city

WARD_DATASET = "gba_wards_2025"
KEY_VAR = "DATAGOVIN_API_KEY"
EVENT_WINDOW_DAYS = 365
CUTOFF_LAG_MONTHS = 3
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


@dataclass
class Stage:
    name: str
    status: str  # "done", "skipped" or "blocked"
    detail: str = ""


# ---------------- paths and presence ----------------

def data_dir() -> Path:
    return build.DATA


def raw_dir() -> Path:
    return fetch.RAW


def db_path() -> Path:
    return Path(os.environ.get("YGG_DB", str(data_dir() / "bengaluru.db")))


def data_files(ds_id: str) -> list[Path]:
    """Real data files for a dataset (partial downloads and provenance sidecars don't count)."""
    d = raw_dir() / ds_id
    if not d.is_dir():
        return []
    return sorted(p for p in d.iterdir()
                  if p.is_file() and not p.name.endswith((".part", ".source.json")))


def key_status() -> str:
    return "set" if fetch.get_datagovin_key() else "not set"  # never print the value itself


def loader_datasets() -> list[Dataset]:
    return [d for d in CATALOG if d.load]


def print_status(datasets: list[Dataset]) -> list[Dataset]:
    """Print the status table. Returns the missing datasets."""
    print("Dataset status (data/raw/<id>/)")
    print(f"  {'id':24s} {'state':9s} files")
    missing = []
    for ds in datasets:
        files = data_files(ds.id)
        state = "present" if files else "missing"
        print(f"  {ds.id:24s} {state:9s} {len(files)}")
        if not files:
            missing.append(ds)
    print(f"\n{KEY_VAR}: {key_status()}")
    for ds in missing:
        print(f"\n[{ds.id}] {ds.title}")
        if ds.host == "opencity":
            print(f"  page:      {fetch.manual_page(ds)}")
            if ds.resource_match:
                print(f"  file name: matching {ds.resource_match}")
        else:
            print("  page:      (no page; see catalogue notes)")
            print(f"  automatic: {fetch.manual_hint(ds)}")
        print(f"  save to:   {raw_dir() / ds.id}/")
    print()
    return missing


# ---------------- fetch ----------------

def classify_error(ds: Dataset, e: Exception) -> str:
    if isinstance(e, urllib.error.HTTPError):
        if e.code == 403:
            return "HTTP 403 (site refuses scripted access, likely a bot check)"
        return f"HTTP {e.code}"
    reason = getattr(e, "reason", None)
    if isinstance(e, ssl.SSLError) or isinstance(reason, ssl.SSLError):
        return f"TLS error ({reason or e})"
    if ds.host == "datagovin" and not fetch.get_datagovin_key():
        return f"missing {KEY_VAR}"
    return f"{type(e).__name__}: {e}"


def fetch_missing(missing: list[Dataset]) -> list[tuple[Dataset, str]]:
    """Try the automatic route for each missing dataset. Returns those that still need a manual download."""
    manual = []
    for ds in missing:
        if ds.host == "datagovin" and not fetch.get_datagovin_key():
            print(f"needs manual download  {ds.id}: missing {KEY_VAR}")
            manual.append((ds, f"missing {KEY_VAR}"))
            continue
        try:
            files = fetch.fetch(ds)
            print(f"ok   {ds.id}: {', '.join(p.name for p in files)}")
        except Exception as e:  # report and keep going
            reason = classify_error(ds, e)
            print(f"needs manual download  {ds.id}: {reason}")
            manual.append((ds, reason))
    return manual


def stage_fetch(missing: list[Dataset], skip: bool) -> Stage:
    if skip:
        if not missing:
            return Stage("fetch", "skipped", "--skip-fetch; nothing missing")
        names = ", ".join(ds.id for ds in missing)
        return Stage("fetch", "blocked", f"--skip-fetch; still needs manual download: {names}")
    manual = fetch_missing(missing)
    if not manual:
        return Stage("fetch", "done", "all catalogue datasets with a loader are present")
    names = "; ".join(f"{ds.id} ({reason})" for ds, reason in manual)
    return Stage("fetch", "blocked", f"needs manual download: {names}")


# ---------------- build ----------------

def stage_build(city_id: str) -> Stage:
    if city_id != default_city().id:
        return Stage("build", "skipped", f"only Bengaluru has ward-level loaders (city {city_id!r})")
    if not data_files(WARD_DATASET):
        return Stage("build", "skipped", f"{WARD_DATASET} not in data/raw (needs manual download)")
    db = db_path()
    db.parent.mkdir(parents=True, exist_ok=True)
    try:
        report = build.build(str(db), None)
    except Exception as e:
        return Stage("build", "blocked", f"build failed: {type(e).__name__}: {e}")
    for k, v in report.items():
        print(f"  {k:28s} {v}")
    failed = [k for k, v in report.items() if v.startswith("FAILED")]
    if failed:
        return Stage("build", "blocked", f"loaders failed: {', '.join(failed)}")
    return Stage("build", "done", f"graph written to {db}")


# ---------------- events ----------------

def _graph_counts(db: Path) -> tuple[int, int, str | None]:
    """(ward nodes, event nodes, latest event date) of the graph at db."""
    con = sqlite3.connect(str(db))
    try:
        wards = con.execute("SELECT COUNT(*) FROM nodes WHERE type='ward'").fetchone()[0]
        n_events = con.execute("SELECT COUNT(*) FROM nodes WHERE type='event'").fetchone()[0]
        latest = con.execute("SELECT MAX(json_extract(props,'$.date')) FROM nodes WHERE type='event'").fetchone()[0]
    finally:
        con.close()
    return wards, n_events, latest


def stage_events(city_id: str, today: dt.date | None = None) -> Stage:
    if city_id != default_city().id:
        return Stage("events", "skipped", f"news events need ward-level data (city {city_id!r})")
    db = db_path()
    if not db.exists():
        return Stage("events", "skipped", "no graph yet (build did not run)")
    wards, _, _ = _graph_counts(db)
    if wards == 0:
        return Stage("events", "skipped", "graph has no ward nodes")
    end = today or dt.date.today()
    start = end - dt.timedelta(days=EVENT_WINDOW_DAYS)
    cache = raw_dir() / "news" / f"articles-{start}-{end}.json"
    try:
        result = events.run(str(db), start, end, cache=cache, city=get_city(city_id))
    except Exception as e:  # GDELT down, 429 after retries, no network: skip, do not crash
        return Stage("events", "skipped", f"news collection failed ({type(e).__name__}: {e}); rerun later")
    print(json.dumps(result, indent=2))
    return Stage("events", "done", f"{result['articles']} articles, {result['events']} events")


# ---------------- gnn ----------------

def default_cutoff(latest_date: str) -> str:
    """Cutoff month: CUTOFF_LAG_MONTHS before the month of the latest event (YYYY-MM)."""
    y, m = int(latest_date[:4]), int(latest_date[5:7])
    idx = y * 12 + (m - 1) - CUTOFF_LAG_MONTHS
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def stage_gnn(city_id: str, cutoff: str | None) -> Stage:
    if city_id != default_city().id:
        return Stage("gnn", "skipped", f"no event graph for city {city_id!r}")
    db = db_path()
    if not db.exists():
        return Stage("gnn", "skipped", "no graph yet (build did not run)")
    wards, n_events, latest = _graph_counts(db)
    if wards == 0:
        return Stage("gnn", "skipped", "graph has no ward nodes")
    if n_events == 0 or not latest:
        return Stage("gnn", "skipped", "no event nodes in the graph (events stage produced none)")
    cutoff = cutoff or default_cutoff(latest)

    os.environ["CUDA_VISIBLE_DEVICES"] = "-1"  # CPU only: the GTX 1650 has thermal issues
    try:
        benchmark = importlib.import_module(".benchmark", __package__)
        gnn = importlib.import_module(".gnn", __package__)
    except ImportError as e:
        return Stage("gnn", "skipped", f"PyTorch not available ({e}); install with pip install -e .[gnn]")

    con = sqlite3.connect(str(db))
    try:
        tm = gnn.train(con, cutoff, gnn.DEFAULT_EVENT, seed=0)
        preds = gnn.predict(tm)
        report = benchmark.evaluate(con, gnn.DEFAULT_EVENT, preds, set(tm.test_periods),
                                    log=data_dir() / "benchmark_log.jsonl")
    except Exception as e:
        return Stage("gnn", "blocked", f"training not possible for cutoff {cutoff}: {type(e).__name__}: {e}")
    finally:
        con.close()
    print(json.dumps({"training": tm.summary, "evaluation": report, "disclaimer": gnn.DISCLAIMER},
                     indent=2, default=str))
    return Stage("gnn", "done", f"cutoff {cutoff}, test months {tm.test_periods[0]} to {tm.test_periods[-1]}")


# ---------------- entry point ----------------

def _month(value: str) -> str:
    if not MONTH_RE.match(value):
        raise argparse.ArgumentTypeError("expected YYYY-MM")
    return value


def run(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python -m ygg.run_all",
                                 description="Status, fetch, build, events and GNN training, as far as data allows.")
    ap.add_argument("--city", default=default_city().id, help="city id (default bengaluru)")
    ap.add_argument("--cutoff", type=_month, default=None,
                    help="first test month YYYY-MM (default: 3 months before the latest event)")
    ap.add_argument("--skip-fetch", action="store_true", help="do not try automatic downloads")
    args = ap.parse_args(argv)
    try:
        get_city(args.city)
    except KeyError as e:
        print(e, file=sys.stderr)
        return 2

    print(f"Yggdrasil run_all: city={args.city}, data={data_dir()}\n")
    datasets = loader_datasets()
    missing = print_status(datasets)

    stages = [stage_fetch(missing, args.skip_fetch),
              stage_build(args.city),
              stage_events(args.city),
              stage_gnn(args.city, args.cutoff)]

    print("\nSummary")
    for s in stages:
        print(f"  {s.name:8s} {s.status:8s} {s.detail}")
    return 1 if any(s.status == "blocked" for s in stages) else 0


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # titles may contain non-ASCII on Windows consoles
    return run(sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    raise SystemExit(main())
