"""Parsers for the national government files held in data/raw/ (no graph writes here).

Each parser returns plain Python data and raises ValueError when the file does not have the
structure it expects, so a changed release fails loudly instead of loading wrong numbers.
Totals published in the source are used as checks on every parsed table.
"""

from __future__ import annotations

import re
from pathlib import Path

# ---------------- Census 2011 Primary Census Abstract (state and district) ----------------

# Source column -> metric name. Only the TRU == "Total" rows feed these; see census_rows().
CENSUS_COUNT_COLS = {
    "TOT_P": "population",
    "TOT_M": "population_male",
    "TOT_F": "population_female",
    "P_06": "population_0_6",
    "P_SC": "population_sc",
    "P_ST": "population_st",
    "No_HH": "households",
    "P_LIT": "literates",
    "M_LIT": "literates_male",
    "F_LIT": "literates_female",
    "TOT_WORK_P": "workers",
    "TOT_WORK_M": "workers_male",
    "TOT_WORK_F": "workers_female",
    "MAINWORK_P": "main_workers",
    "MARGWORK_P": "marginal_workers",
    "NON_WORK_P": "non_workers",
}
CENSUS_REQUIRED = ("State", "District", "Subdistt", "Town/Village", "Ward", "EB", "Level", "Name", "TRU", "TOT_P")


def _int(v) -> int:
    if v is None or str(v).strip() == "":
        raise ValueError("empty numeric cell")
    return int(str(v).strip().replace(",", ""))


def read_census_pca(path: str | Path) -> list[dict]:
    """Rows of the PCA workbook (Sheet1) as dicts keyed by header name."""
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb["Sheet1"] if "Sheet1" in wb.sheetnames else wb.worksheets[0]
        rows = ws.iter_rows(values_only=True)
        header = [str(h).strip() if h is not None else "" for h in next(rows)]
        missing = [c for c in CENSUS_REQUIRED + tuple(CENSUS_COUNT_COLS) if c not in header]
        if missing:
            raise ValueError(f"census workbook lacks columns: {missing}")
        return [dict(zip(header, r)) for r in rows if r and any(c is not None for c in r)]
    finally:
        wb.close()


def census_rows(rows: list[dict]) -> dict:
    """Split PCA rows into state totals and district totals (Total rows only, plus rural/urban population).

    Level 'STATE' rows are state totals, 'DISTRICT' rows are district totals (sub-district, town and
    ward rows are absent from this file; a non-zero sub-district/town/ward code raises). Level 'India'
    is the national total and is returned separately. TRU 'Rural' and 'Urban' rows are not used
    for counts (they would double count); only their TOT_P becomes population_rural / population_urban.
    """
    states: dict[str, dict] = {}
    districts: dict[tuple[str, str], dict] = {}
    india = None
    rural_urban: dict[tuple[str, str, str], int] = {}
    for r in rows:
        level = str(r["Level"]).strip()
        tru = str(r["TRU"]).strip()
        sc = str(r["State"]).strip().zfill(2)
        if level == "India":
            if tru == "Total":
                india = {m: _int(r[c]) for c, m in CENSUS_COUNT_COLS.items()}
            continue
        if level not in ("STATE", "DISTRICT"):
            raise ValueError(f"unexpected census Level {level!r}")
        dc = str(r["District"]).strip().zfill(3)
        if level == "DISTRICT" and any(str(r[c]).strip(" 0") for c in ("Subdistt", "Town/Village", "Ward", "EB")):
            raise ValueError("sub-district/town/ward rows are not supported by this loader")
        name = " ".join(str(r["Name"] or "").split())
        if tru in ("Rural", "Urban"):
            key = (sc, dc if level == "DISTRICT" else "", tru)
            rural_urban[key] = _int(r["TOT_P"])
            continue
        if tru != "Total":
            raise ValueError(f"unexpected TRU {tru!r}")
        metrics = {m: _int(r[c]) for c, m in CENSUS_COUNT_COLS.items()}
        if metrics["population"] != metrics["population_male"] + metrics["population_female"]:
            raise ValueError(f"census totals do not add up for {level} {sc}-{dc} {name}")
        if level == "STATE":
            states[sc] = {"name": name, "metrics": metrics}
        else:
            districts[(sc, dc)] = {"state_code": sc, "district_code": dc, "name": name, "metrics": metrics}
    for (sc, dc, tru), v in rural_urban.items():
        if tru == "Rural" or tru == "Urban":
            target = districts.get((sc, dc)) if dc else states.get(sc)
            if target is None:
                raise ValueError(f"rural/urban row without a Total row: {sc} {dc}")
            target["metrics"][f"population_{tru.lower()}"] = v
    for label, entries in (("state", states.values()), ("district", districts.values())):
        for d in entries:
            m = d["metrics"]
            if m.get("population_rural") is not None and m["population_rural"] + m["population_urban"] != m["population"]:
                raise ValueError(f"rural+urban != total for {label} {d['name']}")
    return {"states": states, "districts": list(districts.values()), "india": india}


# ---------------- MoRTH Road Accidents in India (PDF text) ----------------

_NUM = re.compile(r"^-?(\d{1,3}(,\d{2,3})+|\d+)(\.\d+)?$|^(\*|NA)$")


def _is_num(tok: str) -> bool:
    return bool(_NUM.match(tok))


def _key(name: str) -> str:
    s = name.lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9]+", "", s)
    return s[3:] if s.startswith("the") else s


def state_key(name: str) -> str:
    """Name key used to match state/UT names across the MoRTH, UDISE and registry sources."""
    return _key(name)


def _n(tok: str) -> int:
    return int(tok.replace(",", ""))


def parse_state_rows(lines: list[str], registry_names: list[str]) -> tuple[dict[int, tuple[str, list[int]]], list[int] | None]:
    """Rows 'S.No Name v1..v5 ...' from a state table; returns ({serial: (name, [v1..v5])}, total or None).

    The numeric tail of a line holds the five year values followed by change and rank columns (not
    used). A name may wrap over several lines, and the numbers may sit on a line of their own, so text
    is buffered until a numeric tail arrives. The serial is the integer before the name. Only names in
    registry_names are accepted, which rejects header and footer lines. A numbers-only line whose first
    five values carry thousands separators is the all-India total.
    """
    known = {state_key(n): n for n in registry_names}
    rows: dict[int, tuple[str, list[int]]] = {}
    total: list[int] | None = None
    buf: list[str] = []
    for line in lines:
        toks = line.split()
        if not toks:
            continue
        i = len(toks)
        while i > 0 and _is_num(toks[i - 1]):
            i -= 1
        head, tail = toks[:i], toks[i:]
        if len(tail) < 5:  # text, a wrapped serial such as '31', or a page footer
            buf.extend(toks)
            continue
        if not head and total is None and len(tail) in (6, 7) and all("," in t for t in tail[:5]):
            total = [_n(t) for t in tail[:5]]
            buf = []
            continue
        text, buf = buf + head, []
        for j, t in enumerate(text):  # serial = the integer whose following text is a known state name
            if t.isdigit() and 1 <= int(t) <= 99:
                k = known.get(state_key(" ".join(text[j + 1:])))
                if k is not None:
                    rows[int(t)] = (k, [_n(v) for v in tail[:5]])
                    break
    return rows, total


def _table_lines(text: str, start: str, end: str) -> list[str]:
    """Lines between the last match of `start` and the next `end` (the table body follows the contents page)."""
    found = None
    for m1 in re.finditer(start, text):
        m2 = re.search(end, text[m1.end():])
        if m2:
            found = (m1.end(), m2.start())
    if found is None:
        raise ValueError(f"table not found: {start}")
    return text[found[0]: found[0] + found[1]].splitlines()


def parse_morth_state_tables(text: str, registry_names: list[str]) -> dict:
    """Table 5.1 (accidents by State/UT) and Table 5.6 (persons killed) from RA2025, latest year.

    Returns {"year": "2025", "accidents": {state_name: int}, "deaths": {state_name: int}, "years": [...]}.
    Raises if fewer than 36 States/UTs are found or the state rows do not sum to the all-India total.
    """
    lines = _table_lines(text, r"Table 5\.1:\s+State / UT- wise distribution",
                         r"Table 5\.2:")
    header = next((ln for ln in lines if re.fullmatch(r"\s*(20\d\d\s+){4}20\d\d\s+(20\d\d\s+){4}20\d\d\s*", ln)), None)
    years = [int(y) for y in re.findall(r"20\d\d", header or "")][:5]
    if len(years) != 5 or years != list(range(years[0], years[0] + 5)):
        raise ValueError("could not read year header of Table 5.1")
    acc, acc_total = parse_state_rows(lines, registry_names)
    dlines = _table_lines(text, r"Table 5\.6:\s+State / UT- wise number of persons killed",
                          r"Table 5\.7:")
    dth, dth_total = parse_state_rows(dlines, registry_names)
    for label, rows, total in (("accidents", acc, acc_total), ("deaths", dth, dth_total)):
        if len(rows) != 36:
            raise ValueError(f"Table {label}: found {len(rows)} States/UTs, expected 36")
        if sorted(rows) != list(range(1, 37)):
            raise ValueError(f"Table {label}: serial numbers are not 1..36")
        if total is None:
            raise ValueError(f"Table {label}: all-India total not found")
        sums = [sum(v[1][i] for v in rows.values()) for i in range(5)]
        if sums != total:
            raise ValueError(f"Table {label}: states sum to {sums}, published total {total}")
    names_acc = {v[0]: v[1][4] for v in acc.values()}
    names_dth = {v[0]: v[1][4] for v in dth.values()}
    if set(names_acc) != set(names_dth):
        raise ValueError("state lists differ between Table 5.1 and Table 5.6")
    return {"year": str(years[4]), "years": years,
            "accidents": names_acc, "deaths": names_dth,
            "accidents_total": acc_total[4], "deaths_total": dth_total[4]}


# ---------------- UDISE+ 2024-25 booklet, Table 2.2 ----------------

def parse_udise_state_table(text: str, registry_names: list[str]) -> dict:
    """Table 2.2 (state-wise schools, enrolments, teachers, pupil-teacher ratio).

    Returns {"india": {...}, "states": {state_name: {...}}}. Each row has ten numeric columns:
    schools, enrolments, teachers, PTR, avg teachers/school, avg enrolment/school,
    schools with zero enrolment, teachers in zero-enrolment schools, single-teacher schools,
    enrolments in single-teacher schools. Raises unless the 36 states sum to the India row.
    """
    lines = _table_lines(text, r"Table 2\.2: State wise highlights", r"Source: UDISE\+ 2024-25")
    cols = ("schools", "enrolments", "teachers", "pupil_teacher_ratio", "teachers_per_school",
            "enrolments_per_school", "schools_zero_enrolment", "teachers_zero_enrolment",
            "schools_single_teacher", "enrolments_single_teacher")
    known = {state_key(n): n for n in registry_names}
    states: dict[str, dict] = {}
    india = None
    buf: list[str] = []
    for line in lines:
        toks = line.split()
        if not toks:
            continue
        i = len(toks)
        while i > 0 and _is_num(toks[i - 1]):
            i -= 1
        head, tail = toks[:i], toks[i:]
        if not tail:  # a name still wrapping onto the next line
            buf.extend(head)
            continue
        if len(tail) != 10:  # header, footnote or other text
            buf = []
            continue
        text, buf = buf + head, []
        # the row name is the longest trailing run of words that is a known state or 'India'
        name = next((" ".join(text[k:]) for k in range(len(text))
                     if state_key(" ".join(text[k:])) in known or state_key(" ".join(text[k:])) == "india"), "")
        vals = {c: _n(v) for c, v in zip(cols, tail)}
        if name == "India":
            india = vals
        elif state_key(name) in known:
            states[known[state_key(name)]] = vals
    if india is None:
        raise ValueError("UDISE Table 2.2: India row not found")
    if len(states) != 36:
        raise ValueError(f"UDISE Table 2.2: found {len(states)} States/UTs, expected 36")
    for c in ("schools", "enrolments", "teachers"):
        s = sum(v[c] for v in states.values())
        if s != india[c]:
            raise ValueError(f"UDISE Table 2.2: states sum to {s} {c}, India row {india[c]}")
    return {"india": india, "states": states}


# ---------------- PDF text helper ----------------

def pdf_text(path: str | Path, markers: tuple[str, ...] = ()) -> str:
    """Text of every page (or, with markers, only pages containing all markers). Page breaks become newlines."""
    import pypdf

    reader = pypdf.PdfReader(str(path))
    out = []
    for page in reader.pages:
        t = page.extract_text() or ""
        if not markers or all(m in t for m in markers):
            out.append(t)
    return "\n".join(out)
