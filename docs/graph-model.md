# Yggdrasil graph model

## At a glance

Node types, relations and counts from the 2026-12-21 build (`data/bengaluru.db`). Dashed items have a loader but no data in this build.

```mermaid
graph LR
  state["state: 36"]
  district["district: 640"]
  city["city: 27"]
  aqi["aqi_station: 572"]
  ward["ward: 369"]
  corporation["corporation: 5"]
  zone["zone: 10"]
  rain["rain_gauge: 401 (no edges, no coordinates)"]
  weather["weather_station: 53 (no edges, no coordinates)"]
  drain["drain: 0 (no data yet)"]
  event["event: 0 (no data yet)"]
  school["school: 0 (no data yet)"]
  police["police_station: 0 (no data yet)"]
  health["health_centre: 0 (no data yet)"]
  district -->|"LOCATED_IN 640"| state
  city -->|"LOCATED_IN 27"| state
  city -->|"LOCATED_IN 21"| district
  aqi -->|"LOCATED_IN 380"| state
  aqi -->|"LOCATED_IN 192"| city
  aqi -->|"LOCATED_IN 8"| ward
  ward -->|"LOCATED_IN 369"| corporation
  ward -->|"LOCATED_IN 369"| zone
  ward -->|"ADJACENT_TO 1,090 pairs"| ward
  drain -.->|"CROSSES"| ward
  event -.->|"OCCURRED_IN"| ward
  school -.->|"LOCATED_IN"| ward
  police -.->|"LOCATED_IN"| ward
  health -.->|"LOCATED_IN"| ward
```

Interactive view: [`docs/graph.html`](graph.html) has a Schema tab (this diagram, with metrics, units and source datasets per type) and a Bengaluru wards tab (369 wards, 1,090 adjacency pairs, coloured by corporation, with search, zoom and neighbour highlighting). GitHub shows HTML files as source code, so download the file or open it locally in a browser. It is regenerated with `python tools/make_graph_html.py`.

This document describes the SQLite property graph written by `python -m ygg.build` (default output `data/bengaluru.db`, or the path in `YGG_DB`). It covers node types, edge types, id conventions, metric names with units, periods and sources, the counts from a fresh build, and the status of every dataset in the catalogue.

Counts below come from a fresh build on 2026-12-21 into a new temporary database (`YGG_DB` pointed at a new file), using the 2026-12-21 raw files in `data/raw/`.

## Summary of this build

- 2113 nodes, 4186 edges, 17915 metric values, 45 dataset records (provenance rows).
- Catalogue: 44 datasets. Loaded into the graph: 11. Not held and not fetched in this pass: 4. Not obtainable (blocked or empty): 29.
- National files now modelled: Census 2011 state and district tables, LGD state codes, MoRTH road accidents (latest year, state level), UDISE+ 2024-25 (state level).
- Optional dependencies for the national loaders: `pip install -e .[national]` (openpyxl for the Census workbook, pypdf for the MoRTH and UDISE PDFs). The Bengaluru loaders need only the base install.

## Node types

| node type | id convention | created by | properties and notes |
|---|---|---|---|
| `state` | `state:<slug of state or UT name>`, e.g. `state:karnataka`, `state:dadra-and-nagar-haveli-and-daman-and-diu` | registry (`ygg/cities.py`), then `lgd_directory` | 28 states and 8 UTs. Props: `kind` ("registry"), `lgd_state_code`, `lgd_name`, `state_or_ut`, `state_name_local`, and `census2001_code` / `census2011_code` where LGD gives them (blank or "00" are left out). Telangana and Ladakh have no 2011 census code (2011 tables put them inside Andhra Pradesh and Jammu & Kashmir). |
| `district` | `district:<census state code>-<census district code>`, e.g. `district:29-572` | `census_2011_district_town` | 640 districts from the 2011 Primary Census Abstract (2011 boundaries). Name as printed by the Census (e.g. `Bangalore` for district 572, which is Bengaluru Urban in 2011 boundaries). Props: `census_state_code`, `census_district_code`. |
| `city` | `city:<registry id>`, e.g. `city:bengaluru` | registry | 27 registry cities (curated names and approximate centres; not a government dataset). |
| `ward` | `ward:<corporation slug>-<ward no>` (or `ward:<no>` / `ward:<slug of name>` if fields are missing) | `gba_wards_2025` | 369 GBA wards (Dec 2025 delimitation). Props include the KML fields, `area_km2`, `ward_no`. |
| `corporation` | `corporation:<slug>` | `gba_corporations_2025` | 5 GBA corporations. |
| `zone` | `zone:<corporation slug>-<zone slug>` | `gba_zones_2025` | 10 GBA zones. |
| `drain` | `drain:<class>:<slug><i>` | `stormwater_drains` (not held) | Loader exists; no data in this build. |
| `police_station`, `police_outpost`, `traffic_police_station`, `school`, `health_centre` | `<type>:<slug of name>-<i>` | `police_stations`, `police_outposts`, `traffic_police_stations`, `udise_2024_25`, `public_health_centres` (not held) | Loaders exist; the source files are OpenCity-only and not held, so none are in this build. |
| `aqi_station` | `aqi_station:<slug of station name>` | `cpcb_aqi`, `cpcb_aqi_india` | CPCB real-time stations. Props: `state`, `city`, `last_update`, `latest_period`. |
| `rain_gauge` | `rain_gauge:<gauge id>` | `ksndmc_rainfall` | KSNDMC rain gauges in Bengaluru districts. No coordinates in the source, so no geometry. |
| `weather_station` | `weather_station:<slug of station name>` (`-<district>` if the same name occurs in two districts) | `ksndmc_weather` | KSNDMC stations in Bengaluru districts. No coordinates. |

Current build node counts:

| node type | count |
|---|---|
| district | 640 |
| aqi_station | 572 |
| rain_gauge | 401 |
| ward | 369 |
| weather_station | 53 |
| state | 36 |
| city | 27 |
| zone | 10 |
| corporation | 5 |
| **total** | 2113 |

## Edge types

Every edge has `src`, `dst`, `rel`, optional `props` (JSON) and the `dataset` that wrote it.

| relation | from to | props | meaning |
|---|---|---|---|
| `LOCATED_IN` | `district` to `state` | none | Census district in its state or UT (2011 boundaries). |
| `LOCATED_IN` | `city` to `state` | none | Registry city in its state (all 27 cities). |
| `LOCATED_IN` | `city` to `district` | `method`="name" | Registry city placed in the Census district with the same name in the same state (or a listed alias). 21 of 27 cities match: Bengaluru (Census "Bangalore"), Mysuru ("Mysore") and Ahmedabad ("Ahmadabad") by alias; Mumbai, Chennai, Kolkata, Pune, Jaipur, Lucknow, Nagpur, Indore, Bhopal, Patna, Surat, Visakhapatnam, Thiruvananthapuram, Coimbatore, Chandigarh, Ranchi, Dehradun, Raipur by exact name. Six do not and keep only the state edge: Delhi (its Census districts are North West, New Delhi, etc.), Hyderabad (2011 Census district under Andhra Pradesh; Telangana is not separate in 2011), Kanpur (Census "Kanpur Nagar"), Kochi (Census "Ernakulam"), Guwahati (Census "Kamrup Metropolitan"), Bhubaneswar (Census "Khordha"). The names were not guessed. |
| `LOCATED_IN` | `ward` to `corporation` / `zone` | `method` (name, point, overlap) | Ward belongs to a corporation and a zone. |
| `LOCATED_IN` | `aqi_station` to `city` / `state` / `ward` | none | Station linked to a registry city (by name), else the state, else a ward (Bengaluru stations, once wards exist). |
| `LOCATED_IN` | point nodes to `ward` | none | Points placed in a ward by containment (loaders exist; no data in this build). |
| `ADJACENT_TO` | `ward` to `ward` | `shared_boundary_m` | Wards whose boundaries touch within 15 m (both directions stored). |
| `CROSSES` | `drain` to `ward` | `length_m` | Drain segment crossing a ward (loader exists; no data in this build). |

Current build edge counts (by source type, relation and target type):

| from | relation | to | count |
|---|---|---|---|
| ward | ADJACENT_TO | ward | 2180 |
| district | LOCATED_IN | state | 640 |
| aqi_station | LOCATED_IN | state | 380 |
| ward | LOCATED_IN | corporation | 369 |
| ward | LOCATED_IN | zone | 369 |
| aqi_station | LOCATED_IN | city | 192 |
| city | LOCATED_IN | state | 27 |
| city | LOCATED_IN | district | 21 |
| aqi_station | LOCATED_IN | ward | 8 |
|  | **total** |  | 4186 |

## Metrics

Metrics are rows in `metrics(node_id, metric, period, value, dataset)`. `period` is the reference period; the same metric can exist for several periods. Counts are persons unless the unit says otherwise.

| metric | node types | unit | period | source and definition |
|---|---|---|---|---|
| `population`, `population_male`, `population_female` | state, district, ward | persons | `2011` | Census 2011 PCA, rows with TRU = Total. Ward population comes from the GBA ward KML (2011). |
| `population_0_6`, `population_sc`, `population_st` | state, district | persons | `2011` | Census 2011 PCA, TRU = Total (P_06, P_SC, P_ST). |
| `population_rural`, `population_urban` | state, district | persons | `2011` | Census 2011 PCA, TRU = Rural and Urban rows (their TOT_P). Checked to sum to the total. |
| `literates`, `literates_male`, `literates_female` | state, district | persons | `2011` | Census 2011 PCA (P_LIT, M_LIT, F_LIT). |
| `literacy_rate_7plus_pct` | state, district | percent | `2011` | Derived: literates / (population - population_0_6) x 100, rounded to 2 decimals. Same base as the Census definition (population aged 7 and over). |
| `households` | state, district | households | `2011` | Census 2011 PCA, No_HH. |
| `workers`, `workers_male`, `workers_female` | state, district | persons | `2011` | Census 2011 PCA, TOT_WORK_P / M / F (main + marginal). |
| `main_workers`, `marginal_workers`, `non_workers` | state, district | persons | `2011` | Census 2011 PCA, MAINWORK_P, MARGWORK_P, NON_WORK_P. |
| `population_density_per_km2` | ward | persons per km2 | `2011` | Ward population / polygon area (metric projection). |
| `road_accidents` | state | road accidents (count) | `2025` | MoRTH Road Accidents in India 2025, RA2025.pdf, Table 5.1 (calendar year). |
| `road_accident_deaths` | state | persons killed (count) | `2025` | MoRTH RA2025.pdf, Table 5.6 (calendar year). |
| `schools`, `school_enrolments`, `school_teachers` | state | count | `2024-25` | UDISE+ 2024-25 booklet, Table 2.2 (schools, enrolments, teachers). Academic year. |
| `pupil_teacher_ratio` | state | pupils per teacher | `2024-25` | UDISE+ Table 2.2, as published. |
| `schools_zero_enrolment` | state | count | `2024-25` | UDISE+ Table 2.2 (schools with zero enrolment). |
| `aqi:<pollutant>` (CO, NH3, NO2, OZONE, PM10, PM2.5, SO2) | aqi_station | pollutant average as published by CPCB | `YYYY-MM-DDTHH` (snapshot hour) | CPCB real-time feed (data.gov.in). The feed has no unit field; CPCB publishes most pollutants in ug/m3 and CO in mg/m3. Not checked against the feed. |
| `rain_mm` | rain_gauge | mm | `YYYY-MM-DD` | KSNDMC daily rainfall. |
| `tmax`, `tmin` | weather_station | degrees Celsius (assumed) | `YYYY-MM-DD` | KSNDMC daily weather (MAXTEMP, MINTEMP). The feed has no unit field; Celsius is assumed from the values, not checked. |
| `trees`, `trees_per_km2` | ward | count, per km2 | `2025-07` | BBMP tree census (loader exists; not held in this build). |
| `count_<type>` | ward | count | `""` | Points of a type per ward (loaders exist; not held). |
| `drain_length_m_<class>` | ward | metres | `2022` | Drain length per ward (loader exists; not held). |
| `grievances`, `grievances:<category>` | ward | count | year, year-month | BBMP grievances (loader exists; not held). |
| `crashes_total`, `crashes_fatal`, `crash_deaths` | traffic_police_station | count | year | Bengaluru road crashes (loader exists; not held). |

Current build metric counts (metric, period, number of values):

| metric | period | values |
|---|---|---|
| aqi:CO | 2026-12-21T19 | 539 |
| aqi:NH3 | 2026-12-21T19 | 467 |
| aqi:NO2 | 2026-12-21T19 | 523 |
| aqi:OZONE | 2026-12-21T19 | 542 |
| aqi:PM10 | 2026-12-21T19 | 525 |
| aqi:PM2.5 | 2026-12-21T19 | 521 |
| aqi:SO2 | 2026-12-21T19 | 495 |
| households | 2011 | 674 |
| literacy_rate_7plus_pct | 2011 | 674 |
| literates | 2011 | 674 |
| literates_female | 2011 | 674 |
| literates_male | 2011 | 674 |
| main_workers | 2011 | 674 |
| marginal_workers | 2011 | 674 |
| non_workers | 2011 | 674 |
| population | 2011 | 1043 |
| population_0_6 | 2011 | 674 |
| population_density_per_km2 | 2011 | 369 |
| population_female | 2011 | 674 |
| population_male | 2011 | 674 |
| population_rural | 2011 | 674 |
| population_sc | 2011 | 674 |
| population_st | 2011 | 674 |
| population_urban | 2011 | 674 |
| pupil_teacher_ratio | 2024-25 | 36 |
| rain_mm | 2026-12-21 | 401 |
| road_accident_deaths | 2025 | 36 |
| road_accidents | 2025 | 36 |
| school_enrolments | 2024-25 | 36 |
| school_teachers | 2024-25 | 36 |
| schools | 2024-25 | 36 |
| schools_zero_enrolment | 2024-25 | 36 |
| tmax | 2026-12-21 | 53 |
| tmin | 2026-12-21 | 53 |
| workers | 2011 | 674 |
| workers_female | 2011 | 674 |
| workers_male | 2011 | 674 |
| **total** |  | 17915 |

## Ids, provenance and re-runs

- Ids are stable across builds. Registry nodes (states, cities) are upserted: props added by later loaders (LGD codes) are kept when the registry is applied again.
- `nodes.dataset` and `edges.dataset` record the loader that wrote the row (`registry` for the curated registry). The `datasets` table holds one row per catalogue dataset with title, publisher, licence, source URL from the `.source.json` sidecar, and load time.
- Re-running the build replaces rows with the same ids. Rebuilding into a new file is the clean way to check a change.

## How the national files are read

- **LGD (`lgd_directory`)**: `lgd_states_uts.csv`, 36 rows. Matched to registry states by name (a leading "The" is ignored). All 36 match; none created.
- **Census 2011 (`census_2011_district_town`)**: `PCA_2011_india_state_district.xlsx`, sheet Sheet1, 2,028 data rows: India 3 (national total), STATE 105 (35 states/UTs x 3 TRU), DISTRICT 1,920 (640 districts x 3 TRU). Used: TRU = Total for counts, TRU = Rural and Urban only for `population_rural` and `population_urban`. Sub-district, town and ward rows are not in this file; the loader refuses a file that has them. Census state codes 25 (Daman & Diu) and 26 (Dadra & Nagar Haveli) are summed into the one LGD UT node. 34 state nodes receive census metrics (Telangana and Ladakh do not, see above). All 640 districts are linked to a state. Checked: every district row adds up (male + female = persons; rural + urban = total for states and districts).
- **MoRTH (`morth_road_accidents`)**: the latest report in `data/raw` (RA2025.pdf, by year in the name). Table 5.1 (accidents, 2021-2025) and Table 5.6 (persons killed, 2021-2025). The loader keeps only the latest year (2025). All 36 States/UTs are required; the state values must sum to the all-India totals printed in the table (503,945 accidents and 184,769 deaths in 2025), or the loader fails. RA2023.pdf is not loaded: its 2023 figures are the 2023 column of RA2025 Tables 5.1 and 5.6.
- **UDISE+ (`udise_plus_national`)**: the 2024-25 booklet, Table 2.2 (state-wise highlights). The 36 State/UT rows must sum to the India row for schools, enrolments and teachers, or the loader fails. Bengaluru school profiles are a separate dataset (`udise_2024_25`) and are not held.

Spot checks against the source text (2026-12-21 build):

| value in graph | source line |
|---|---|
| `state:karnataka` `road_accidents` 2025 = 43,141 | RA2025 Table 5.1 (PDF page 111): `11 Karnataka 34,647 39,762 43,440 43,062 43,141 79 0.2 4 5 5 5 5` |
| `state:karnataka` `road_accident_deaths` 2025 = 12,343 | RA2025 Table 5.6 (PDF page 115 to 117): `11 Karnataka 10,038 11,702 12,321 12,390 12,343 -0.4 6 5 5 5 5` |
| `state:karnataka` `schools` 2024-25 = 74,859; `school_enrolments` = 11,780,251 | UDISE+ 2024-25 Table 2.2 (PDF page 32): `Karnataka 74859 11780251 452602 26 6 157 270 308 7349 223142` |
| `district:29-572` `population` 2011 = 9,621,551 | Census PCA workbook, row State 29, District 572, Name Bangalore, TRU Total, TOT_P |

## Catalogue status

Every dataset in `ygg/catalog.py` is listed below with one of these statuses:

- **loaded**: a loader reads the file and writes nodes, edges or metrics.
- **held, not modelled**: the file is in `data/raw/` but no loader reads it yet (see the list after the table).
- **not obtainable**: blocked or empty. The reason is given.
- **not held**: not in `data/raw/` and not fetched in this pass. This is not a blocker in itself; it is listed so the table covers the whole catalogue.

| catalogue id | dataset | scope | status | detail |
|---|---|---|---|---|
| gba_wards_2025 | GBA wards (369), final delimitation Nov-Dec 2025 | bengaluru | loaded | loaded: wards (KML), population per ward (2011). population_by_ac PDFs held, not modelled |
| gba_corporations_2025 | GBA five corporations and 10 zones (2025) | bengaluru | loaded | loaded: corporations |
| gba_zones_2025 | GBA zones 2025 (each corporation split into 2 zones) | bengaluru | loaded | loaded: zones |
| gba_ward_reservations_2026 | GBA ward-wise reservations 2026 | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| stormwater_drains | Stormwater drains (primary, secondary, tertiary) 2022 | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| groundwater_outlook_2025 | Groundwater outlook of Bengaluru (Apr 2025 projections) | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| karnataka_groundwater_2024 | Dynamic ground water resources of Karnataka 2024 | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| cwc_reservoirs | Daily reservoir levels (CWC) | india | not obtainable | blocked: needs a data.gov.in API key (DATAGOVIN_API_KEY not set here) |
| tree_census | BBMP tree census (≈6.8 lakh trees, Jul 2025) | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| cpcb_aqi | Real-time National Air Quality Index stations (Bengaluru) | bengaluru | loaded | loaded: aqi_station nodes (Bengaluru), aqi:<pollutant> metrics |
| forest_tree_cutting_notices | Forest Department public notices for tree felling | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| police_stations | Police station locations, Bengaluru Urban | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| police_outposts | Police outpost locations, Bengaluru Urban | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| traffic_police_stations | Traffic police station locations, Bengaluru Urban | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| road_crashes | Road crashes by traffic police station (2018-2024) | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| traffic_violations | Traffic violation cases and fines (2011-2023) | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| karnataka_crime | Karnataka crime data 2024/2025 (aggregate statistics) | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| bbmp_grievances | BBMP Sahaaya grievances 2020-2025 (ward level) | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| bbmp_budget | BBMP budgets 2016-17 to 2025-26 | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| bbmp_property_tax | BBMP property tax collections FY2016-2019 | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| bbmp_toilets | BBMP public toilets | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| udise_2024_25 | UDISE+ school profiles and facilities, Bengaluru Urban 2024-25 | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| bbmp_schools | BBMP-run schools | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| public_health_centres | Urban public health centres (UPHCs), Bengaluru Urban | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| births_deaths | Annual births and deaths, Bengaluru Urban 2001-2022 | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| slums | Slums in Bengaluru Urban | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| bmtc_bmrcl_gtfs | BMTC bus and Namma Metro GTFS | bengaluru | not obtainable | no official download URL published yet (catalogue note) |
| vahan_rto | RTO-wise vehicle registrations (Bengaluru RTOs) | bengaluru | not obtainable | dashboard only, no bulk download |
| aviation_traffic | Bengaluru airport traffic since 2015 | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| ctttp | Comprehensive Traffic and Transportation Plan for Bengaluru | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| bescom_ev | BESCOM EV chargers and consumption 2020-23 | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| karnataka_rainfall | Annual rainfall by district, taluk and hobli | bengaluru | not obtainable | blocked: OpenCity returns 403 (Cloudflare bot check); not bypassed |
| ksndmc_rainfall | KSNDMC daily rainfall by taluk/hobli rain gauge (Karnataka) | bengaluru | loaded | loaded: rain_gauge nodes (Bengaluru districts), rain_mm per day |
| ksndmc_weather | KSNDMC daily weather by station (temperature, humidity, wind) | bengaluru | loaded | loaded: weather_station nodes (Bengaluru districts), tmax/tmin per day |
| cpcb_aqi_india | Real-time National Air Quality Index, all stations (CPCB) | india | loaded | loaded: aqi_station nodes (all India), linked to registry cities or states |
| imd_district_rainfall | IMD district-wise rainfall | india | not held | not in data/raw/; not fetched in this pass (no key needed for this source per the project owner, not attempted here) |
| census_2011_district_town | Census 2011 district and town tables (Primary Census Abstract) | india | loaded | loaded: district nodes, state metrics, city links (2011) |
| udise_plus_national | UDISE+ school profiles, national | india | loaded | loaded: state metrics schools, enrolments, teachers (2024-25); the Bengaluru school profile (udise_2024_25) is not held |
| nfhs_district_factsheets | NFHS district fact sheets | india | not held | not in data/raw/; not fetched in this pass (no key needed for this source per the project owner, not attempted here) |
| lgd_directory | Local Government Directory: states, districts, sub-districts | india | loaded | loaded: lgd codes as props on state nodes |
| bhuvan_admin_boundaries | Administrative boundaries (states, districts) via Bhuvan | india | not held | not in data/raw/; not fetched in this pass (no key needed for this source per the project owner, not attempted here) |
| india_wris_groundwater | Ground water level and quality (India-WRIS) | india | not obtainable | held as an empty folder (no file downloaded); no loader |
| morth_road_accidents | Road accidents in India (annual MoRTH report) | india | loaded | loaded: state metrics road_accidents and road_accident_deaths (2025), from RA2025.pdf. RA2023.pdf held, not modelled (superseded; its 2023 figures are inside RA2025) |
| amrut_smart_cities | AMRUT and Smart Cities Mission city data | india | not held | not in data/raw/; not fetched in this pass (no key needed for this source per the project owner, not attempted here) |

Held in `data/raw/` but not modelled in this pass:

| file | reason |
|---|---|
| `gba_wards_2025/population_by_ac/` (33 PDFs, one per assembly constituency, ward-wise population) | Not parsed in this pass. The 2011 ward population is already loaded from the ward KML. The PDFs could be parsed to check it. |
| `morth_road_accidents/RA2023.pdf` | Superseded by RA2025 for 2023 and later; loader keeps the latest year only. |
| MoRTH RA2025 million-plus city tables (section 6) | City-level road accidents and deaths, including Bengaluru (5,459 accidents and 999 deaths in 2025, in the section 6 text). Not parsed in this pass: needs a city-table parser and verification. Candidate for the next step, on `city:bengaluru`. |
| `india_wris_groundwater/` | Empty folder. No file downloaded. |

Excluded by policy (recorded in `ygg/catalog.py`):

| excluded | reason |
|---|---|
| Lakes and streams map (ATREE) | Prepared by ATREE, a research NGO, not a government body. |
| Lost lakes from historic maps | Research reconstruction, not a government publication. |
| GitHub community extracts (GTFS, Vahan, Sahaaya) | User asked to rely on government-exposed data only. |
| Polling booth locations and electoral rolls | Out of scope; avoids any link to voters. |

### Not obtainable, stated plainly

- **Drains, police stations and outposts, traffic police stations, road crashes, schools (Bengaluru profiles), health centres, tree census, BBMP grievances**: these are OpenCity-hosted. OpenCity returns 403 (Cloudflare bot check) to this client. The project policy is not to bypass it, and this build does not. Their loaders exist, so they will load once the files are placed in `data/raw/<dataset>/` by hand.
- **data.gov.in datasets**: `cwc_reservoirs` needs a data.gov.in API key (`DATAGOVIN_API_KEY`) and has no loader or file. The CPCB feeds (`cpcb_aqi`, `cpcb_aqi_india`) are loaded from the files already in `data/raw/`; fetching them again needs the key.
- **Public datasets beyond this catalogue have not been surveyed.** The catalogue is the list the project set up; other government or open datasets for Bengaluru or India are not in the graph and have not been checked for availability or licence.
