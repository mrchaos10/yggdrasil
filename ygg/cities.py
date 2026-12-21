"""Registry of Indian cities and states/union territories.

This is a curated list of names and approximate centre coordinates. It is NOT a
government dataset and carries no ward or administrative boundary data. Only
Bengaluru has ward-level government data loaded so far; the other cities are
registry entries waiting for government datasets (see catalog.py, scope="india").

Coordinates are approximate city-centre points chosen for the local metric
projection and for "nearest city" style lookups. They are not survey-grade.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class City:
    id: str
    name: str
    state: str  # must match a name in STATES
    lat0: float
    lon0: float
    news_terms: list[str] = field(default_factory=list)  # place names used in news search
    admin_unit: str = "ward"  # label for the local admin unit, e.g. ward, division, block


@dataclass(frozen=True)
class State:
    name: str
    kind: str  # "state" or "ut" (union territory)


BENGALURU_ID = "bengaluru"

CITIES: list[City] = [
    City("bengaluru", "Bengaluru", "Karnataka", 12.97, 77.59, ["Bengaluru", "Bangalore"], "ward"),
    City("delhi", "Delhi", "Delhi", 28.61, 77.21, ["Delhi", "New Delhi"], "ward"),
    City("mumbai", "Mumbai", "Maharashtra", 19.08, 72.88, ["Mumbai", "Bombay"], "ward"),
    City("chennai", "Chennai", "Tamil Nadu", 13.08, 80.27, ["Chennai", "Madras"], "ward"),
    City("kolkata", "Kolkata", "West Bengal", 22.57, 88.36, ["Kolkata", "Calcutta"], "ward"),
    City("hyderabad", "Hyderabad", "Telangana", 17.39, 78.49, ["Hyderabad"], "ward"),
    City("pune", "Pune", "Maharashtra", 18.52, 73.86, ["Pune"], "ward"),
    City("ahmedabad", "Ahmedabad", "Gujarat", 23.02, 72.57, ["Ahmedabad"], "ward"),
    City("jaipur", "Jaipur", "Rajasthan", 26.91, 75.79, ["Jaipur"], "ward"),
    City("lucknow", "Lucknow", "Uttar Pradesh", 26.85, 80.95, ["Lucknow"], "ward"),
    City("kanpur", "Kanpur", "Uttar Pradesh", 26.45, 80.33, ["Kanpur"], "ward"),
    City("nagpur", "Nagpur", "Maharashtra", 21.15, 79.09, ["Nagpur"], "ward"),
    City("indore", "Indore", "Madhya Pradesh", 22.72, 75.86, ["Indore"], "ward"),
    City("bhopal", "Bhopal", "Madhya Pradesh", 23.26, 77.41, ["Bhopal"], "ward"),
    City("patna", "Patna", "Bihar", 25.61, 85.14, ["Patna"], "ward"),
    City("surat", "Surat", "Gujarat", 21.17, 72.83, ["Surat"], "ward"),
    City("visakhapatnam", "Visakhapatnam", "Andhra Pradesh", 17.69, 83.22,
         ["Visakhapatnam", "Vizag"], "ward"),
    City("kochi", "Kochi", "Kerala", 9.93, 76.27, ["Kochi", "Cochin"], "ward"),
    City("thiruvananthapuram", "Thiruvananthapuram", "Kerala", 8.52, 76.94,
         ["Thiruvananthapuram", "Trivandrum"], "ward"),
    City("coimbatore", "Coimbatore", "Tamil Nadu", 11.02, 76.97, ["Coimbatore"], "ward"),
    City("chandigarh", "Chandigarh", "Chandigarh", 30.73, 76.78, ["Chandigarh"], "ward"),
    City("guwahati", "Guwahati", "Assam", 26.14, 91.74, ["Guwahati"], "ward"),
    City("bhubaneswar", "Bhubaneswar", "Odisha", 20.30, 85.82, ["Bhubaneswar"], "ward"),
    City("ranchi", "Ranchi", "Jharkhand", 23.34, 85.31, ["Ranchi"], "ward"),
    City("dehradun", "Dehradun", "Uttarakhand", 30.32, 78.03, ["Dehradun", "Dehra Dun"], "ward"),
    City("raipur", "Raipur", "Chhattisgarh", 21.25, 81.63, ["Raipur"], "ward"),
    City("mysuru", "Mysuru", "Karnataka", 12.30, 76.65, ["Mysuru", "Mysore"], "ward"),
]

# 28 states and 8 union territories (as of 2026).
STATES: list[State] = [
    State("Andhra Pradesh", "state"), State("Arunachal Pradesh", "state"), State("Assam", "state"),
    State("Bihar", "state"), State("Chhattisgarh", "state"), State("Goa", "state"),
    State("Gujarat", "state"), State("Haryana", "state"), State("Himachal Pradesh", "state"),
    State("Jharkhand", "state"), State("Karnataka", "state"), State("Kerala", "state"),
    State("Madhya Pradesh", "state"), State("Maharashtra", "state"), State("Manipur", "state"),
    State("Meghalaya", "state"), State("Mizoram", "state"), State("Nagaland", "state"),
    State("Odisha", "state"), State("Punjab", "state"), State("Rajasthan", "state"),
    State("Sikkim", "state"), State("Tamil Nadu", "state"), State("Telangana", "state"),
    State("Tripura", "state"), State("Uttar Pradesh", "state"), State("Uttarakhand", "state"),
    State("West Bengal", "state"),
    State("Andaman and Nicobar Islands", "ut"), State("Chandigarh", "ut"),
    State("Dadra and Nagar Haveli and Daman and Diu", "ut"), State("Delhi", "ut"),
    State("Jammu and Kashmir", "ut"), State("Ladakh", "ut"), State("Lakshadweep", "ut"),
    State("Puducherry", "ut"),
]


def get_city(city_id: str) -> City:
    for c in CITIES:
        if c.id == city_id:
            return c
    raise KeyError(f"unknown city {city_id!r}; known: {', '.join(c.id for c in CITIES)}")


def default_city() -> City:
    return get_city(BENGALURU_ID)
