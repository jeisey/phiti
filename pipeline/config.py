"""Paths, constants and tunables shared by the pipeline. No logic lives here."""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Trial runs point PHITI_DATA_DIR at a scratch folder (pipeline/vision/store.py reads it too). Everything
# is then read from and written to that folder, the built site included. Only data/ref and data/lore are still shared.
_TRIAL = os.environ.get("PHITI_DATA_DIR")
DATA = Path(_TRIAL) if _TRIAL else ROOT / "data"
REQUESTS_DIR = DATA / "requests"
REF_DIR = ROOT / "data" / "ref"
VISION_DIR = DATA / "vision"
LORE_DIR = ROOT / "data" / "lore"
WEATHER_CSV = DATA / "weather" / "daily.csv"
TAKEDOWNS_CSV = ROOT / "data" / "takedowns.csv"
SITE_DIR = DATA / "site-data" if _TRIAL else ROOT / "site-data"
ZIP_AREA_CSV = REF_DIR / "zip_area.csv"
HOODS_GEOJSON = REF_DIR / "neighborhoods.geojson"
HOOD_STATS_CSV = REF_DIR / "neighborhood_stats.csv"
TRACT_HOODS_CSV = REF_DIR / "tract_neighborhoods.csv"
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
    "cartodb_id", "service_request_id", "status", "status_notes",
    "requested_datetime", "updated_datetime", "expected_datetime", "closed_datetime",
    "address", "zipcode", "media_url", "lat", "lon",
]
SUBJECT = "graffiti removal"  # compared in lower case, without surrounding blanks
# Where the city keeps photos. A new request with a photo anywhere else is left out, and reported, until a
# person has looked at the host and added it here. The photo scanner uses the same list.
# The city has moved its photos twice: d21tc... until 2015, d17aq... until early 2026, d290... since December 2026.
PHOTO_HOSTS = {"d290exp2w7b7sm.cloudfront.net", "d17aqltn7cihbm.cloudfront.net", "d21tc4b3k3r3vo.cloudfront.net", "philly311.file.force.com"}
EARLIEST_REQUEST = "2014-01-01"  # the feed starts in December 2014; anything before is a typing error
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
MAX_BAD_SHARE, MAX_BAD_ROWS = 0.01, 20  # unusable rows are set aside; more than both of these stops the run
MAX_LEFT_OUT = 0.50         # warn when more of the recent graffiti requests than this are left out; a third have no photo
MAX_LOST_SHARE = 0.05       # stop if more held closed requests than this would reopen or lose their duration
MIN_RECHECKED = 200         # stop if at least this many ids were asked for and most did not come back
OLD_FEED_DAYS = 3           # upstream's newest request trailing ours by more than this: an old copy
HEARTBEAT_DAYS = 20         # GitHub stops scheduled jobs after 60 days without a commit

# --- weather -------------------------------------------------------------------------------------
# NOAA's GHCN-Daily for Philadelphia International Airport, from the public bucket NOAA itself fills. No key.
WEATHER_STATION = "USW00013739"
WEATHER_URL = f"https://noaa-ghcn-pds.s3.amazonaws.com/csv.gz/by_station/{WEATHER_STATION}.csv.gz"
WEATHER_FROM = "2014-01-01"  # the site counts days from here (build_site.EPOCH)
WEATHER_MIN_KEPT = 0.95      # stop if the file covers fewer of the days we hold than this
WEATHER_MAX_REVISED = 0.05   # stop if it changes more of them than this: NOAA revises days, not years
WEATHER_STALE_DAYS = 60      # NOAA's copy runs a few weeks behind; warn when it trails the requests by more

# --- census --------------------------------------------------------------------------------------
STATS_MIN_RESIDENTS, STATS_MIN_HOUSEHOLDS = 1000, 400  # fewer than either: no shares or medians (parks, airports, rail yards)

# --- validation thresholds -----------------------------------------------------------------------
STALE_AFTER_DAYS = 14       # newest request older than this: worth a warning
STOPPED_AFTER_DAYS = 45     # older than this: the pipeline or the city's feed has stopped, an error
MIN_ROWS = 99_000
