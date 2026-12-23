"""Paths, constants and tunables shared by the pipeline. No logic lives here."""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Trial runs point PHITI_DATA_DIR at a scratch folder (pipeline/vision/store.py reads it too). Everything
# is then read from and written to that folder, the built site included. Only data/ref is still shared.
_TRIAL = os.environ.get("PHITI_DATA_DIR")
DATA = Path(_TRIAL) if _TRIAL else ROOT / "data"
REQUESTS_DIR = DATA / "requests"
REF_DIR = ROOT / "data" / "ref"
VISION_DIR = DATA / "vision"
SITE_DIR = DATA / "site-data" if _TRIAL else ROOT / "site-data"
ZIP_AREA_CSV = REF_DIR / "zip_area.csv"
HOODS_GEOJSON = REF_DIR / "neighborhoods.geojson"
STATE_JSON = DATA / "ingest_state.json"

LOCAL_TZ = "America/New_York"

# --- canonical schema (docs/DATA_CONTRACT.md section 1), in column order -------------------------
COLUMNS = [
    "request_id", "cartodb_id", "status", "outcome", "requested_at", "closed_at", "updated_at",
    "expected_at", "days_to_close", "address", "zipcode", "neighborhood", "area", "lat", "lon",
    "media_key", "photo_group",
]
TIME_COLUMNS = ["requested_at", "closed_at", "updated_at", "expected_at"]
UNKNOWN_AREA = "Unknown"

# --- geography -----------------------------------------------------------------------------------
# Bounding box of the Philadelphia city limits, padded by a few hundred metres.
LAT_MIN, LAT_MAX = 39.860, 40.140
LON_MIN, LON_MAX = -75.290, -74.950
HOOD_FALLBACK_M = 150.0   # a point this close to a neighborhood (piers, bridges) still belongs to it
ZIP_VOTE_RADIUS_M = 250.0  # neighbours consulted when a zip code is missing or truncated
ZIP_VOTE_K = 9
ZIP_VOTE_SHARE = 0.75
ZIP_GUESS_RADIUS_M = 1000.0  # a truncated code only has to be plausible in the wider area
ZIP_GUESS_K = 40

# --- upstream ------------------------------------------------------------------------------------
CARTO_SQL_URL = "https://phl.carto.com/api/v2/sql"
CARTO_TABLE = "public_cases_fc"
USER_AGENT = "graffiti-data-pipeline/2"
CARTO_FIELDS = [
    "cartodb_id", "objectid", "service_request_id", "status", "status_notes",
    "requested_datetime", "updated_datetime", "expected_datetime", "closed_datetime",
    "address", "zipcode", "media_url", "lat", "lon",
]
SUBJECT = "Graffiti Removal"
PAGE_SIZE = 5000
ID_CHUNK = 250              # keeps the query string near 4 kB
TIMEOUT_S = (15, 120)
ATTEMPTS = 6
BACKOFF_BASE_S = 2.0
BACKOFF_CAP_S = 60.0

# --- ingest guards -------------------------------------------------------------------------------
WINDOW_DAYS = 120           # every request filed in this window is re-read on each run
GAP_OVERLAP_DAYS = 45       # and always this far behind the newest row held, so outages self-heal
MAX_SHRINK = 0.01           # refuse to write if more than 1% of known requests would disappear
MIN_FULL_COVERAGE = 0.95    # a full pull returning less of what we hold than this gets a warning

# --- validation thresholds -----------------------------------------------------------------------
STALE_AFTER_DAYS = 14       # newest request older than this means the pipeline or the city stopped
MIN_ROWS = 99_000
