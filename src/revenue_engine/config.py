"""Central configuration: seed, paths, territories, rep rosters, industry fit."""

from __future__ import annotations

import os
from pathlib import Path

# Single seed that makes every layer of the demo deterministic.
RANDOM_SEED = 42

# Paths resolve from the repo root, derived from this package's location
# (src/revenue_engine/config.py -> two parents up). Override with
# REVENUE_ENGINE_ROOT when running against a relocated data/model layout.
ROOT = Path(
    os.environ.get("REVENUE_ENGINE_ROOT") or Path(__file__).resolve().parents[2]
).resolve()
DATA_DIR = ROOT / "data"
SEED_DB = DATA_DIR / "seed" / "warehouse.duckdb"
RUNS_DIR = ROOT / "runs"
MODELS_DIR = ROOT / "models"

DEFAULT_TERRITORY = "AMER-West"

# Territory -> rep roster. Exactly one rep is unavailable (on vacation),
# so routing has to demonstrate a fallback path.
TERRITORIES: dict[str, list[dict]] = {
    "AMER-East": [
        {"name": "Maya Delgado", "available": True},
        {"name": "Chris Okafor", "available": True},
    ],
    "AMER-West": [
        {"name": "Jordan Feldman", "available": True},
        {"name": "Alicia Zhang", "available": True},
    ],
    "EMEA": [
        {"name": "Priya Raman", "available": False},  # on vacation
        {"name": "Tomas Lindqvist", "available": True},
    ],
    "APAC": [
        {"name": "Kenji Watanabe", "available": True},
        {"name": "Sarah Nguyen", "available": True},
    ],
}

# US states east of the Mississippi (roughly) route to AMER-East;
# everything else in the US routes to AMER-West.
US_EAST_STATES = {
    "NY", "MA", "NJ", "PA", "CT", "VA", "NC", "GA", "FL", "OH", "MI", "IL",
    "MD", "DC", "TN", "SC", "IN", "KY", "AL", "MS", "WI", "VT", "NH", "ME",
    "RI", "DE", "WV",
}
# The same states written out, for forms that send the full name.
US_EAST_STATE_NAMES = {
    "NEW YORK", "MASSACHUSETTS", "NEW JERSEY", "PENNSYLVANIA", "CONNECTICUT",
    "VIRGINIA", "NORTH CAROLINA", "GEORGIA", "FLORIDA", "OHIO", "MICHIGAN",
    "ILLINOIS", "MARYLAND", "DISTRICT OF COLUMBIA", "TENNESSEE", "SOUTH CAROLINA",
    "INDIANA", "KENTUCKY", "ALABAMA", "MISSISSIPPI", "WISCONSIN", "VERMONT",
    "NEW HAMPSHIRE", "MAINE", "RHODE ISLAND", "DELAWARE", "WEST VIRGINIA",
}

US_NAMES = {"UNITED STATES", "UNITED STATES OF AMERICA", "USA", "US"}

# The EU, the rest of the EEA, the UK and Switzerland: consent rules apply in all of them.
EMEA_COUNTRIES = [
    "Austria", "Belgium", "Bulgaria", "Croatia", "Cyprus", "Czech Republic", "Czechia",
    "Denmark", "Estonia", "Finland", "France", "Germany", "Greece", "Hungary", "Iceland",
    "Ireland", "Italy", "Latvia", "Liechtenstein", "Lithuania", "Luxembourg", "Malta",
    "Netherlands", "Norway", "Poland", "Portugal", "Romania", "Slovakia", "Slovenia",
    "Spain", "Sweden", "Switzerland", "United Kingdom", "Great Britain", "UK", "GB",
]

COUNTRY_TO_TERRITORY: dict[str, str] = {
    **{country: "EMEA" for country in EMEA_COUNTRIES},
    "Australia": "APAC",
    "Japan": "APAC",
    "Singapore": "APAC",
    "India": "APAC",
    "New Zealand": "APAC",
    "Canada": "AMER-East",
    "Mexico": "AMER-West",
    "Brazil": "AMER-East",
}

# Industries the (fictional) product sells best into; used for fit scoring.
INDUSTRY_FIT = [
    "SaaS",
    "Fintech",
    "Healthcare Technology",
    "Logistics",
    "Cybersecurity",
]

EMPLOYEE_BANDS = ["1-50", "51-200", "201-1000", "1001-5000", "5000+"]


def is_us(country: str | None) -> bool:
    return (country or "").strip().upper() in US_NAMES


def is_known_country(country: str | None) -> bool:
    """False means the territory below is only the default, so a person should look."""
    return is_us(country) or (country or "").strip() in COUNTRY_TO_TERRITORY


def resolve_territory(country: str | None, state: str | None) -> str:
    """Map a country (and US state) to exactly one territory."""
    if is_us(country):
        if (state or "").strip().upper() in US_EAST_STATES | US_EAST_STATE_NAMES:
            return "AMER-East"
        return "AMER-West"
    return COUNTRY_TO_TERRITORY.get((country or "").strip(), DEFAULT_TERRITORY)
