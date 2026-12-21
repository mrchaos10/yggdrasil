"""Catalogue of government-published Bengaluru datasets.

Rule for inclusion: the original publisher must be a government body
(GBA/BBMP, BWSSB, BMTC, BMRCL, KSRSAC, Karnataka State Police, Bengaluru
Traffic Police, CPCB, Ministry of Education, Census, etc.). Copies hosted by
OpenCity (data.opencity.in) are accepted only when their source field names
a government body. Research/NGO datasets (e.g. ATREE lake maps) are listed
under EXCLUDED so the reason is recorded.

`load` marks datasets the graph builder currently ingests. The rest are
catalogued for discovery and can be wired in by adding a loader.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Dataset:
    id: str
    title: str
    publisher: str  # original government publisher
    host: str  # "opencity" (CKAN at data.opencity.in) or "datagovin"
    ref: str  # CKAN dataset slug, or data.gov.in resource id
    theme: str
    formats: str
    licence: str
    resource_match: str = ""  # regex matched against resource names (CKAN)
    load: str = ""  # loader name in build.py; empty = catalogue only
    notes: str = ""
    search: str = ""  # fallback CKAN search text if the slug changes
    scope: str = "bengaluru"  # "bengaluru" or "india" (national or multi-city source)


CATALOG: list[Dataset] = [
    # ---------------- Boundaries ----------------
    Dataset(
        "gba_wards_2025", "GBA wards (369), final delimitation Nov-Dec 2025",
        "Greater Bengaluru Authority / Urban Development Dept, GoK", "opencity",
        "gba-wards-delimitation-2025", "boundaries", "KML, PDF", "Public Domain",
        resource_match=r"(?i)final wards map.*(population|369)", load="wards_2025",
        notes="369 wards across 5 corporations; Dec 2025 map includes renamed wards and population.",
        search="GBA Wards Delimitation 2025"),
    Dataset(
        "gba_corporations_2025", "GBA five corporations and 10 zones (2025)",
        "Greater Bengaluru Authority / Government of Karnataka", "opencity",
        "greater-bengaluru-authority-corporations-delimitation-2025", "boundaries",
        "KML, PDF", "Public Domain",
        resource_match=r"(?i)five corporations.*(sept|final)|five corporations map", load="corporations",
        search="Greater Bengaluru Authority Corporations Delimitation 2025"),
    Dataset(
        "gba_zones_2025", "GBA zones 2025 (each corporation split into 2 zones)",
        "Greater Bengaluru Authority", "opencity",
        "greater-bengaluru-authority-corporations-delimitation-2025", "boundaries",
        "KML", "Public Domain", resource_match=r"(?i)GBA Zones 2025", load="zones"),
    Dataset(
        "gba_ward_reservations_2026", "GBA ward-wise reservations 2026",
        "Greater Bengaluru Authority / State Election Commission", "opencity",
        "gba-ward-wise-reservations-2026", "governance", "PDF/CSV", "Public Domain",
        search="GBA Ward-wise Reservations 2026"),

    # ---------------- Water ----------------
    Dataset(
        "stormwater_drains", "Stormwater drains (primary, secondary, tertiary) 2022",
        "BBMP (Stormwater Drains dept)", "opencity", "bengaluru-stormwater-drains-maps",
        "water", "KML, PDF", "Public Domain",
        resource_match=r"(?i)(primary|secondary|tertiary) stormwater drains map", load="drains",
        notes="Zone PDFs also available; KMLs are city-wide."),
    Dataset(
        "groundwater_outlook_2025", "Groundwater outlook of Bengaluru (Apr 2025 projections)",
        "BWSSB (report by IISc)", "opencity", "", "water", "PDF", "Public Domain",
        search="Groundwater Outlook of Bengaluru City"),
    Dataset(
        "karnataka_groundwater_2024", "Dynamic ground water resources of Karnataka 2024",
        "Central Ground Water Board / GoK", "opencity", "", "water", "PDF/CSV", "Public Domain",
        search="Dynamic Ground Water Resources of Karnataka 2024"),
    Dataset(
        "cwc_reservoirs", "Daily reservoir levels (CWC)", "Central Water Commission",
        "datagovin", "", "water", "API/CSV", "Open Government License - India",
        notes="Needs data.gov.in key; includes reservoirs supplying Bengaluru (KRS, Kabini, Harangi).",
        scope="india"),

    # ---------------- Environment ----------------
    Dataset(
        "tree_census", "BBMP tree census (≈6.8 lakh trees, Jul 2025)",
        "BBMP Forest Cell", "opencity", "bengaluru-tree-census-data", "environment",
        "KML/KMZ", "Public Domain", resource_match=r"(?i)BBMP Tree Census Data - July 2025",
        load="trees", notes="Large file; aggregated per ward (count and top species)."),
    Dataset(
        "cpcb_aqi", "Real-time National Air Quality Index stations (Bengaluru)",
        "Central Pollution Control Board", "datagovin",
        "3b01bcb8-0b14-4abf-b6f2-c1bfd384ba69", "environment", "API (JSON)",
        "Open Government License - India", load="aqi",
        notes="Set DATAGOVIN_API_KEY. Filtered to city=Bengaluru. Readings are hourly snapshots."),
    Dataset(
        "forest_tree_cutting_notices", "Forest Department public notices for tree felling",
        "Karnataka Forest Department", "opencity", "tree-cutting-bengaluru", "environment",
        "PDF", "Public Domain"),

    # ---------------- Safety ----------------
    Dataset(
        "police_stations", "Police station locations, Bengaluru Urban",
        "KSRSAC / Karnataka State Police", "opencity", "police-station-locations", "safety",
        "KML", "Public Domain", resource_match=r"(?i)^Bengaluru Urban Police Station Locations",
        load="police", notes="Publisher notes some locations are old."),
    Dataset(
        "police_outposts", "Police outpost locations, Bengaluru Urban",
        "KSRSAC / Karnataka State Police", "opencity", "police-station-locations", "safety",
        "KML", "Public Domain", resource_match=r"(?i)Bengaluru Urban Police Outpost", load="police_outposts"),
    Dataset(
        "traffic_police_stations", "Traffic police station locations, Bengaluru Urban",
        "KSRSAC / Bengaluru Traffic Police", "opencity",
        "traffic-police-station-locations-in-karnataka-and-bengaluru-urban", "safety", "KML",
        "Public Domain", resource_match=r"(?i)Bengaluru Urban Traffic Police Stations", load="traffic_police"),
    Dataset(
        "road_crashes", "Road crashes by traffic police station (2018-2024)",
        "Bengaluru Traffic Police", "opencity", "bengaluru-road-crashes-data", "safety",
        "CSV, PDF", "Public Domain", resource_match=r"(?i)2024", load="crashes",
        notes="Joined to traffic police station nodes by station name."),
    Dataset(
        "traffic_violations", "Traffic violation cases and fines (2011-2023)",
        "Bengaluru Traffic Police", "opencity", "bengaluru-traffic-violations-data", "safety",
        "CSV", "Public Domain"),
    Dataset(
        "karnataka_crime", "Karnataka crime data 2024/2025 (aggregate statistics)",
        "Karnataka State Police", "opencity", "", "safety", "PDF/CSV", "Public Domain",
        search="Karnataka Crime Data", notes="Aggregate counts only."),

    # ---------------- Civic services ----------------
    Dataset(
        "bbmp_grievances", "BBMP Sahaaya grievances 2020-2025 (ward level)",
        "BBMP (Sahaaya 2.0 portal)", "opencity", "bbmp-grievances-data", "civic",
        "CSV", "Public Domain", resource_match=r"(?i)BBMP Grievances 20\d\d", load="grievances",
        notes="Uses pre-2025 BBMP ward names; matched to wards by name, counts per category and year."),
    Dataset(
        "bbmp_budget", "BBMP budgets 2016-17 to 2025-26", "BBMP Finance", "opencity",
        "bbmp-budget", "civic", "CSV, PDF", "Public Domain"),
    Dataset(
        "bbmp_property_tax", "BBMP property tax collections FY2016-2019", "BBMP Revenue", "opencity",
        "bbmp-property-tax-collections", "civic", "CSV", "Public Domain"),
    Dataset(
        "bbmp_toilets", "BBMP public toilets", "BBMP", "opencity", "bbmp-toilets", "civic",
        "CSV/KML", "Public Domain", search="BBMP Toilets"),

    # ---------------- Education & health ----------------
    Dataset(
        "udise_2024_25", "UDISE+ school profiles and facilities, Bengaluru Urban 2024-25",
        "Ministry of Education (UDISE+)", "opencity", "bengaluru-urban-udise-2024-25", "education",
        "CSV", "Public Domain", resource_match=r"(?i)profile", load="schools",
        notes="Schools are placed by coordinates where the profile has them."),
    Dataset(
        "bbmp_schools", "BBMP-run schools", "BBMP Education", "opencity", "bengaluru-schools",
        "education", "CSV, KML", "Public Domain"),
    Dataset(
        "public_health_centres", "Urban public health centres (UPHCs), Bengaluru Urban",
        "BBMP Health / Dept of Health, GoK", "opencity", "", "health", "CSV, KML",
        "Public Domain", search="Bengaluru Urban - Public Health Centres", load="phc"),
    Dataset(
        "births_deaths", "Annual births and deaths, Bengaluru Urban 2001-2022",
        "Dept of Economics & Statistics, GoK", "opencity", "", "health", "CSV", "Public Domain",
        search="births and deaths Bengaluru Urban"),

    # ---------------- Housing ----------------
    Dataset(
        "slums", "Slums in Bengaluru Urban", "Karnataka Slum Development Board", "opencity", "",
        "housing", "CSV/KML", "Public Domain", search="Bengaluru Urban Slums",
        notes="Settlement-level only; never link to residents."),

    # ---------------- Mobility ----------------
    Dataset(
        "bmtc_bmrcl_gtfs", "BMTC bus and Namma Metro GTFS", "BMTC / BMRCL", "official", "",
        "mobility", "GTFS", "Per agency terms",
        notes="Agencies announced an open GTFS portal (June 2024); add the official URL when published."),
    Dataset(
        "vahan_rto", "RTO-wise vehicle registrations (Bengaluru RTOs)", "MoRTH Vahan dashboard",
        "official", "", "mobility", "Dashboard", "Public",
        notes="Official source is the Vahan dashboard (no bulk API)."),
    Dataset(
        "aviation_traffic", "Bengaluru airport traffic since 2015", "Airports Authority of India",
        "opencity", "", "mobility", "CSV", "Public Domain", search="Bengaluru Aviation Traffic Data"),
    Dataset(
        "ctttp", "Comprehensive Traffic and Transportation Plan for Bengaluru",
        "Directorate of Urban Land Transport, GoK", "opencity", "", "mobility", "PDF",
        "Public Domain", search="Comprehensive Traffic and Transportation Plan for Bengaluru"),

    # ---------------- Energy ----------------
    Dataset(
        "bescom_ev", "BESCOM EV chargers and consumption 2020-23", "BESCOM", "opencity", "",
        "energy", "CSV", "Public Domain", search="BESCOM EV"),

    # ---------------- Climate ----------------
    Dataset(
        "karnataka_rainfall", "Annual rainfall by district, taluk and hobli",
        "Karnataka State Natural Disaster Monitoring Centre", "opencity", "", "climate", "CSV",
        "Public Domain", search="Karnataka Annual Rainfall Districts Taluks Hoblis"),
    Dataset(
        "ksndmc_rainfall", "KSNDMC daily rainfall by taluk/hobli rain gauge (Karnataka)",
        "Karnataka State Natural Disaster Monitoring Centre", "official", "", "climate", "JSON",
        "not stated on site", load="ksndmc_rainfall",
        notes="Public AJAX endpoint behind the KSNDMC Daily Report page; no coordinates. "
              "Loaded for Bengaluru districts only, as rain_gauge nodes with daily rain_mm."),
    Dataset(
        "ksndmc_weather", "KSNDMC daily weather by station (temperature, humidity, wind)",
        "Karnataka State Natural Disaster Monitoring Centre", "official", "", "climate", "JSON",
        "not stated on site", load="ksndmc_weather",
        notes="Public endpoint behind the KSNDMC Daily Report page; station names only, no coordinates. "
              "Loaded for Bengaluru districts only, as weather_station nodes with daily tmax and tmin."),
]

# ---------------- India-wide (catalogue only, scope="india") ----------------
# These have no loader yet. No resource ids or URLs are invented: they are
# located by search text. licence is left as "check source" where not verified.
INDIA_CATALOG: list[Dataset] = [
    Dataset(
        "cpcb_aqi_india", "Real-time National Air Quality Index, all stations (CPCB)",
        "Central Pollution Control Board", "datagovin",
        "3b01bcb8-0b14-4abf-b6f2-c1bfd384ba69", "environment", "API (JSON)",
        "Open Government License - India", load="aqi_india", scope="india",
        notes="Same feed as cpcb_aqi but without the Bengaluru filter. Set DATAGOVIN_API_KEY. "
              "Loaded without wards: stations link to registry cities or states."),
    Dataset(
        "imd_district_rainfall", "IMD district-wise rainfall", "India Meteorological Department (MoES)",
        "official", "", "climate", "CSV/PDF", "Check source licence", scope="india",
        search="IMD district wise rainfall"),
    Dataset(
        "census_2011_district_town", "Census 2011 district and town tables (Primary Census Abstract)",
        "Office of the Registrar General and Census Commissioner, India", "official", "", "demographics",
        "PDF/XLS", "Check source licence", scope="india", load="census_districts", search="Census 2011 Primary Census Abstract"),
    Dataset(
        "udise_plus_national", "UDISE+ school profiles, national", "Ministry of Education (UDISE+)",
        "official", "", "education", "CSV/PDF", "Check source licence", scope="india", load="udise_states",
        search="UDISE+ school profile"),
    Dataset(
        "nfhs_district_factsheets", "NFHS district fact sheets", "Ministry of Health and Family Welfare (NFHS, implemented by IIPS)",
        "official", "", "health", "PDF/XLS", "Check source licence", scope="india",
        search="NFHS district fact sheets"),
    Dataset(
        "lgd_directory", "Local Government Directory: states, districts, sub-districts",
        "Ministry of Panchayati Raj (Local Government Directory)", "official", "", "boundaries",
        "CSV/XLS", "Check source licence", scope="india", load="lgd_states", search="Local Government Directory LGD"),
    Dataset(
        "bhuvan_admin_boundaries", "Administrative boundaries (states, districts) via Bhuvan",
        "ISRO Bhuvan / Survey of India", "official", "", "boundaries", "Shapefile/KML",
        "Check source licence", scope="india", search="Bhuvan administrative boundaries"),
    Dataset(
        "india_wris_groundwater", "Ground water level and quality (India-WRIS)",
        "Ministry of Jal Shakti (India-WRIS / Central Ground Water Board)", "official", "", "water",
        "CSV/Portal", "Check source licence", scope="india", search="India WRIS ground water level"),
    Dataset(
        "morth_road_accidents", "Road accidents in India (annual MoRTH report)",
        "Ministry of Road Transport and Highways", "official", "", "safety", "PDF/XLS",
        "Check source licence", scope="india", load="morth_states", search="Road Accidents in India MoRTH"),
    Dataset(
        "amrut_smart_cities", "AMRUT and Smart Cities Mission city data",
        "Ministry of Housing and Urban Affairs", "official", "", "civic", "Portal/PDF",
        "Check source licence", scope="india", search="AMRUT Smart Cities Mission city data"),
]

CATALOG += INDIA_CATALOG

EXCLUDED = [
    ("Lakes and streams map (ATREE)", "Prepared by ATREE, a research NGO, not a government body."),
    ("Lost lakes from historic maps", "Research reconstruction, not a government publication."),
    ("GitHub community extracts (GTFS, Vahan, Sahaaya)", "User asked to rely on government-exposed data only."),
    ("Polling booth locations and electoral rolls", "Out of scope; avoids any link to voters."),
]


def by_id(dataset_id: str) -> Dataset:
    for d in CATALOG:
        if d.id == dataset_id:
            return d
    raise KeyError(dataset_id)
