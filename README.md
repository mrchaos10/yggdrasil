# Yggdrasil

In Norse myth, Yggdrasil is the world tree whose roots and branches connect every realm.
This Yggdrasil connects a city's open data — wards, water, trees, roads, safety, civic complaints and
news events — into one graph, served over MCP and built for graph-neural-network early warnings.
It starts with Bengaluru.

A knowledge graph of Bengaluru built **only from government-published open data**, exposed as an
MCP server so anyone (or any AI assistant) can ask questions like:

- "Which ward and corporation is 12.97, 77.61 in, and where is the nearest police station?"
- "Profile Domlur ward: population, drains, trees, civic complaints by year."
- "Rank wards by trees per km²." / "Which wards have the most stormwater-drain complaints?"

> **Disclaimer:** curated with AI assistance from public government datasets. Data can be outdated,
> incomplete or mis-joined. Take it with a pinch of salt and check the original source before
> relying on it. Nothing here is an official notice or warning.

## Data policy

- Original publisher must be a government body (GBA/BBMP, KSRSAC, Karnataka State Police,
  Bengaluru Traffic Police, CPCB, Ministry of Education, …).
- Copies on [OpenCity](https://data.opencity.in) are used only when their source names a government body.
- Research/NGO maps and community GitHub extracts are excluded (see `EXCLUDED` in `ygg/catalog.py`).
- Places and public facilities only. **No data about individuals**, no person nodes.

Every dataset's publisher, licence and download URL is stored in the `datasets` table
(`list_datasets` tool), and each downloaded file has a `*.source.json` provenance record.

## Datasets

`ygg/catalog.py` lists 30+ government datasets for Bengaluru. Loaded into the graph today:

| Dataset | Publisher | Becomes |
|---|---|---|
| GBA wards (369), 2025 delimitation | Greater Bengaluru Authority | `ward` nodes, population, area, `ADJACENT_TO` edges |
| Five corporations / 10 zones | GBA | `corporation`, `zone` nodes; wards `LOCATED_IN` |
| Stormwater drains (primary/secondary/tertiary) | BBMP | `drain` nodes; `CROSSES` ward with length |
| Police stations / outposts / traffic police stations | KSRSAC, Karnataka State Police, BTP | point nodes in wards |
| Tree census (Jul 2025) | BBMP Forest Cell | trees and trees/km² per ward, top species |
| Sahaaya grievances 2020–2025 | BBMP | grievances per ward per year and category |
| Station-wise road crashes | Bengaluru Traffic Police | crash metrics on traffic police stations |
| UDISE+ school profiles | Ministry of Education | `school` nodes (where coordinates exist) |
| Urban public health centres | BBMP / Health Dept | `health_centre` nodes |
| Real-time AQI stations | CPCB via data.gov.in | `aqi_station` nodes, hourly pollutant readings |

The rest of the catalogue (budgets, property tax, toilets, slums, rainfall, groundwater reports,
BESCOM EV, aviation, CTTP…) is listed for discovery and needs a loader to join the graph.

## Graph model

```
(tree census, grievances)--metrics-->(ward)--LOCATED_IN-->(zone)--LOCATED_IN-->(corporation)
(police_station|school|health_centre|aqi_station)--LOCATED_IN-->(ward)
(drain)--CROSSES {length_m}-->(ward)
(ward)--ADJACENT_TO {shared_boundary_m}-->(ward)
```

Stored in SQLite (`nodes`, `edges`, `metrics`, `datasets`), geometry as WKT in WGS84.
Metrics carry a `period` (e.g. `population/2011`, `trees/2025-07`, `grievances/2023`).

## Run it

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e .

python -m ygg.fetch                  # download loaded datasets from OpenCity / data.gov.in
export DATAGOVIN_API_KEY=...              # optional: free key from data.gov.in for CPCB AQI
python -m ygg.fetch cpcb_aqi         # run hourly (cron) to build AQI history
python -m ygg.build                  # builds data/bengaluru.db and prints a load report
python -m pytest -q                       # synthetic end-to-end test
```

If `fetch` reports `HTTP Error 403` for OpenCity datasets, the portal is showing a browser
check to scripts. Run `python -m ygg.fetch --links`, download each file in your browser
and save it into the folder printed next to it, then run `build` as usual.

The build report says how many rows matched and which ward names did not (government files
rename columns and wards between releases; loaders accept several column spellings).

### Use it from Claude

Claude Desktop (`claude_desktop_config.json`) or Claude Code (`claude mcp add`):

```json
{
  "mcpServers": {
    "yggdrasil": {
      "command": "python",
      "args": ["-m", "ygg.server"],
      "env": { "YGG_DB": "/absolute/path/to/data/bengaluru.db" }
    }
  }
}
```

`python -m ygg.server --http` serves the same tools over streamable HTTP.

### Tools

| Tool | What it does |
|---|---|
| `list_datasets(theme)` | Catalogue with publisher, licence, source URL, loaded or not |
| `find(query, type)` | Search places and facilities by name |
| `locate(lat, lon)` | Ward, zone, corporation and nearest police / traffic police / health centre |
| `ward_profile(ward)` | Everything about a ward by name or number |
| `nearby(lat, lon, radius_m, type)` | Features within a radius, nearest first |
| `neighbors(node_id, rel)` | Raw graph edges in and out of a node |
| `rank_wards(metric, period)` | Rank wards by any ward metric |
| `events(ward, event_type, since)` | News-derived incidents with evidence links and corroboration |
| `sql(query)` | Read-only SELECT over the tables |

## News events and benchmarking

`ygg.events` turns news into labelled events that predictions are scored against:

1. **Collect** headline metadata (title, URL, date, outlet) from the free GDELT news API
   (throttled to its one-request-per-5-seconds limit) and optional RSS feeds. Article text is never stored.
2. **Extract** the event type (waterlogging, tree fall, air quality, heat, water shortage) from a
   keyword lexicon and the ward from the ward-name gazetteer (longest name wins: "HSR Layout" beats "Layout").
3. **Deduplicate**: stories about the same type and ward within two days become one `event` node
   with every article as evidence (`OCCURRED_IN` → ward).
4. **Corroborate** with official records in the same ward and month (e.g. BBMP stormwater-drain grievances).
5. **Weight** each label: more independent outlets and official corroboration raise it; wards the media
   cover heavily are down-weighted so models don't learn "floods happen where journalists live".

```bash
python -m ygg.events 365      # last 365 days of news -> event nodes in the graph
```

`ygg.benchmark.evaluate()` scores predictions (ward, month, probability) against those labels:
weighted AUC, Brier score, calibration (ECE), precision@k, results **per zone**, and a persistence
baseline ("flooded the same month last year"). It refuses to recommend shipping a model that
doesn't beat the baseline, is badly calibrated, is uneven across zones, or whose test set has been
scored more than three times (each scoring is logged, so tuning on the test set shows up).
`zone_holdout()` holds out whole zones for spatial validation.

## Storage

The graph is a property graph in **SQLite**: `nodes` (with WKT geometry and a bounding box),
`edges`, `metrics` (value per node, metric and period) and `datasets` (provenance). It is one file,
needs no server, and the MCP server opens it read-only. For larger cities or heavier graph queries
the same tables map directly onto PostgreSQL + PostGIS + Apache AGE (openCypher). For model
training the ward graph is exported to PyTorch Geometric tensors.

## Roadmap: predictions with a graph neural network

The graph is the base for models on the ward graph (`ADJACENT_TO`, `CROSSES`) and the station graph.
Planned, in order of how well the public data supports them:

1. **Ward waterlogging risk** — node classification on wards. Features: drain length by class,
   population density, tree cover, neighbours' features; labels: monsoon-month stormwater-drain
   grievances. Output: relative risk per ward, not a flood forecast.
2. **AQI next-24h forecast per CPCB station** — spatio-temporal GNN over stations linked by distance,
   trained on the hourly snapshots collected by `fetch cpcb_aqi` plus weather.
3. **Heat exposure index per ward** — tree density, population density, built-up area; combined
   with IMD heatwave warnings to show which wards are most exposed, rather than predicting heatwaves.

Out of scope: tsunami or earthquake prediction (Bengaluru is inland; official warnings come from
INCOIS and NCS) and any official-sounding alert. Model outputs will always carry the AI disclaimer
above and point to IMD, KSNDMC and GBA for real warnings.

## Licence

Code: MIT. Data: each dataset keeps its publisher's licence (see `list_datasets`).
