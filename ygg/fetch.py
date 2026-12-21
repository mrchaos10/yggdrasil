"""Download government datasets into data/raw/.

OpenCity runs CKAN, so resource URLs are resolved through the standard CKAN
action API instead of being hard-coded (OpenCity moves files between hosts).
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

from .catalog import CATALOG, Dataset

OPENCITY_API = "https://data.opencity.in/api/3/action/"
DATAGOVIN_API = "https://api.data.gov.in/resource/"
UA = {"User-Agent": "yggdrasil-graph/0.1 (+open data research)"}

RAW = Path(os.environ.get("YGG_DATA", "data")) / "raw"


def _get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def _download(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    req = urllib.request.Request(url, headers=UA)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(req, timeout=300) as r, open(tmp, "wb") as f:
        while chunk := r.read(1 << 20):
            f.write(chunk)
    tmp.rename(dest)
    return dest


def ckan_package(ds: Dataset) -> dict:
    if ds.ref:
        try:
            res = _get_json(OPENCITY_API + "package_show?id=" + urllib.parse.quote(ds.ref))
            if res.get("success"):
                return res["result"]
        except Exception:  # slug renamed or removed: fall back to search
            pass
    q = ds.search or ds.title
    res = _get_json(OPENCITY_API + "package_search?rows=5&q=" + urllib.parse.quote(q))
    hits = res.get("result", {}).get("results", [])
    if not hits:
        raise LookupError(f"OpenCity has no dataset matching {q!r}")
    return hits[0]


def fetch_opencity(ds: Dataset) -> list[Path]:
    pkg = ckan_package(ds)
    pattern = re.compile(ds.resource_match) if ds.resource_match else None
    out = []
    for res in pkg.get("resources", []):
        name = res.get("name") or ""
        if pattern and not pattern.search(name):
            continue
        url = res.get("url")
        if not url:
            continue
        ext = Path(urllib.parse.urlparse(url).path).suffix.lower() or "." + (res.get("format") or "bin").lower()
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name)[:80] or res.get("id", "resource")
        out.append(_download(url, RAW / ds.id / f"{safe}{ext}"))
        # Record provenance next to the file.
        meta = RAW / ds.id / f"{safe}.source.json"
        meta.write_text(json.dumps({
            "dataset": pkg.get("name"), "title": pkg.get("title"), "resource": name,
            "url": url, "source": pkg.get("source") or pkg.get("author"),
            "license": pkg.get("license_title"), "modified": res.get("last_modified"),
        }, indent=2))
    if not out:
        names = [r.get("name") for r in pkg.get("resources", [])]
        raise LookupError(f"No resource in {pkg.get('name')} matched {ds.resource_match!r}; have {names}")
    return out


def get_datagovin_key() -> str:
    """DATAGOVIN_API_KEY, or DATAGOVIN_API_KEY_B64 (base64 of the key; obfuscation, not encryption)."""
    key = os.environ.get("DATAGOVIN_API_KEY", "").strip()
    if key:
        return key
    b64 = os.environ.get("DATAGOVIN_API_KEY_B64", "").strip()
    if b64:
        import base64
        try:
            return base64.b64decode(b64, validate=True).decode("utf-8").strip()
        except Exception:
            raise RuntimeError("DATAGOVIN_API_KEY_B64 is not valid base64") from None
    return ""


def fetch_datagovin(ds: Dataset, filters: dict[str, str] | None = None) -> list[Path]:
    key = get_datagovin_key()
    if not key:
        raise RuntimeError("Set DATAGOVIN_API_KEY or DATAGOVIN_API_KEY_B64 (free key from your data.gov.in account page)")
    params = {"api-key": key, "format": "json", "limit": "1000"}
    for k, v in (filters or {}).items():
        params[f"filters[{k}]"] = v
    rows, offset = [], 0
    while True:
        params["offset"] = str(offset)
        page = _get_json(DATAGOVIN_API + ds.ref + "?" + urllib.parse.urlencode(params))
        batch = page.get("records", [])
        rows.extend(batch)
        if len(batch) < 1000:
            break
        offset += 1000
    # Timestamped snapshots: run hourly (cron) to build the history forecasting models need.
    stamp = __import__("datetime").datetime.now().strftime("%Y%m%dT%H%M")
    dest = RAW / ds.id / f"records-{stamp}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps({"source": page.get("source"), "title": page.get("title"),
                                "updated": page.get("updated_date"), "records": rows}))
    return [dest]


# Per-dataset API filters. cpcb_aqi_india has no filter (all stations); add
# state-wise filters here if the national file gets too large to pull in one go.
DATAGOVIN_FILTERS = {
    "cpcb_aqi": {"state": "Karnataka", "city": "Bengaluru"},
    "cpcb_aqi_india": {},
}


def fetch(ds: Dataset) -> list[Path]:
    if ds.host == "opencity":
        return fetch_opencity(ds)
    if ds.host == "datagovin":
        return fetch_datagovin(ds, DATAGOVIN_FILTERS.get(ds.id))
    raise ValueError(f"{ds.id}: host {ds.host!r} has no automatic downloader yet")


def manual_page(ds: Dataset) -> str:
    """Browser page where a person can download the dataset by hand."""
    if ds.host == "opencity":
        if ds.ref:
            return f"https://data.opencity.in/dataset/{ds.ref}"
        return f"https://data.opencity.in/dataset/?q={urllib.parse.quote(ds.search or ds.title)}"
    return ""


def manual_hint(ds: Dataset) -> str:
    """One-line instruction for downloading a dataset by hand (used by print_links and ygg.run_all)."""
    if ds.host == "opencity":
        pick = f" (file name matching: {ds.resource_match})" if ds.resource_match else ""
        return f"download in a browser from {manual_page(ds)} and save into {RAW / ds.id}/{pick}"
    if ds.host == "datagovin":
        return f"export DATAGOVIN_API_KEY=... then python -m ygg.fetch {ds.id}"
    return f"no automatic route; save files into {RAW / ds.id}/"


def print_links() -> None:
    """Manual route: OpenCity shows a browser check to scripts, so download in a browser."""
    print("Download these in your browser and save each file into the folder shown.\n")
    for ds in CATALOG:
        if not ds.load:
            continue
        if ds.host == "opencity":
            pick = f"  file name matching: {ds.resource_match}" if ds.resource_match else ""
            print(f"[{ds.id}] {ds.title}\n  page: {manual_page(ds)}\n  save to: {RAW / ds.id}/{pick}\n")
        elif ds.host == "datagovin":
            print(f"[{ds.id}] {ds.title}\n  automatic: export DATAGOVIN_API_KEY=... then "
                  f"python -m ygg.fetch {ds.id}\n")


def main(argv: list[str]) -> int:
    if "--links" in argv:
        print_links()
        return 0
    wanted = set(argv) or {d.id for d in CATALOG if d.load}
    failed = 0
    for ds in CATALOG:
        if ds.id not in wanted:
            continue
        try:
            files = fetch(ds)
            print(f"ok   {ds.id}: {', '.join(p.name for p in files)}")
        except Exception as e:  # keep going; report at the end
            failed += 1
            print(f"FAIL {ds.id}: {e}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
