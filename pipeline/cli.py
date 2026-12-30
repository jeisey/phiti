"""python -m pipeline <migrate|ingest|weather|census|validate|build|all|diagnose|heartbeat>"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from dataclasses import asdict
from pathlib import Path

from . import build_site, census, config, geo, ingest, migrate_legacy, store, validate, weather
from .carto import CartoError
from .download import DownloadError


def _summary(text: str) -> None:
    """Append to the GitHub Actions job summary when there is one."""
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as f:
            f.write(text + "\n\n")


def cmd_migrate(a) -> int:
    for k, v in migrate_legacy.run(a.legacy, a.original, a.resets).items():
        print(f"{k:<42} {v}")
    return 0


def cmd_ingest(a) -> int:
    r = ingest.run(full=a.full, clock=a.clock, accept_losses=a.accept_losses)
    facts = {k.replace("_", " "): _flat(v) for k, v in asdict(r).items() if k != "notes"}
    print("\n".join(f"{k:<16} {v}" for k, v in facts.items()))
    for note in r.notes:
        print(f"::warning title=Ingest::{note}" if os.environ.get("GITHUB_ACTIONS") else f"note: {note}")
    _summary(f"### {r.mode.capitalize()} ingest\n\n" + "".join(f"- {n}\n" for n in r.notes) + "\n| | |\n|---|---|\n"
             + "\n".join(f"| {k} | {v} |" for k, v in facts.items() if k != "mode"))
    return 0


def _flat(v) -> str:
    """One line for a report value; of long lists only the length and the first few."""
    if isinstance(v, dict):
        return "; ".join(f"{k}: {_flat(x)}" for k, x in v.items()) or "none"
    if isinstance(v, list):
        return ", ".join(map(str, v)) if len(v) <= 13 else f"{len(v):,} ({', '.join(map(str, v[:5]))}, ...)"
    return f"{v:,}" if isinstance(v, int) else str(v)


def cmd_weather(a) -> int:
    print("\n".join(f"{k.replace('_', ' '):<16} {_flat(v)}" for k, v in asdict(weather.run()).items()))
    return 0


def cmd_census(a) -> int:
    print("\n".join(f"{k.replace('_', ' '):<24} {_flat(v)}" for k, v in asdict(census.run(a.year)).items()))
    return 0


def cmd_heartbeat(a) -> int:
    print("left a sign of life" if ingest.heartbeat() else "not due yet")
    return 0


def cmd_validate(a) -> int:
    held = store.read_all()
    checks = validate.run_checks(held)
    if config.WEATHER_CSV.exists():
        checks += validate.weather_checks(weather.read(), held.requested_at.max())
    if config.HOOD_STATS_CSV.exists():
        checks += validate.stats_checks(census.read(), geo.Neighborhoods().names, held.requested_at.max())
    if a.only_freshness:
        checks = [c for c in checks if c.name == validate.FRESHNESS]
    print(validate.format_checks(checks))
    if not a.only_freshness:
        _summary("### Data quality\n\n" + validate.markdown(checks))
    if a.only_freshness and os.environ.get("GITHUB_ACTIONS"):
        for c in checks:
            if not c.ok and c.severity == validate.WARN:
                print(f"::warning title=Data quality: {c.name}::{c.detail}")
    bad = validate.failures(checks, allow_stale=a.allow_stale)
    for c in bad:
        print(f"::error title=Data quality: {c.name}::{c.detail}" if os.environ.get("GITHUB_ACTIONS") else f"error: {c.name}: {c.detail}", file=sys.stderr)
    return 1 if bad else 0


def cmd_build(a) -> int:
    m = build_site.build(out=a.out)
    print(f"{m['total']:,} requests, {m['photos']:,} photos, {len(m['years'])} years -> {a.out}")
    _summary(f"### Site payload\n\n{m['total']:,} requests, {m['photos']:,} photos, {m['open']:,} open, median {m['median_days']} days to close, data through {m['data_through']}.")
    return 0


def cmd_diagnose(a) -> int:
    print(ingest.diagnose())
    return 0


def cmd_all(a) -> int:
    if failed := cmd_ingest(a):
        return failed
    try:
        cmd_weather(a)
    except (DownloadError, weather.WeatherError) as e:  # the photos matter more: go on with the weather we hold
        print(f"warning: no new weather. {e}", file=sys.stderr)
    return cmd_validate(a) or cmd_build(a)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m pipeline", description="phiti data pipeline")
    sub = p.add_subparsers(dest="cmd", required=True)

    def ingest_args(s):
        s.add_argument("--full", action="store_true", help="re-read all history instead of the recent window and open requests")
        s.add_argument("--clock", choices=["utc", "auto", "trust"], default="utc", help="timestamps found not to be in UTC: utc stops, auto converts them, trust takes everything as printed without checking")
        s.add_argument("--accept-losses", action="store_true", help="go ahead even if many closed requests would reopen or few of those asked for came back")

    def validate_args(s):
        s.add_argument("--allow-stale", action="store_true", help="report old data but do not fail on it")
        s.add_argument("--only-freshness", action="store_true", help="check nothing but the age of the newest request")

    def build_args(s):
        s.add_argument("--out", type=Path, default=config.SITE_DIR)

    s = sub.add_parser("migrate", help="one-off: rebuild data/requests from the old graffiti.csv in git history")
    for name in migrate_legacy.SOURCES:
        s.add_argument(f"--{name}", type=Path, help=f"read {name} data from this file instead of git {migrate_legacy.SOURCES[name]}")
    s.set_defaults(run=cmd_migrate)
    s = sub.add_parser("ingest", help="update data/requests from the city's API")
    ingest_args(s)
    s.set_defaults(run=cmd_ingest)
    s = sub.add_parser("weather", help="update data/weather from NOAA")
    s.set_defaults(run=cmd_weather)
    s = sub.add_parser("census", help="update the neighborhood figures from the newest American Community Survey")
    s.add_argument("--year", type=int, help="last year of the five to take, instead of the newest published")
    s.set_defaults(run=cmd_census)
    s = sub.add_parser("validate", help="run the data-quality checks; nonzero exit if an error-level check fails")
    validate_args(s)
    s.set_defaults(run=cmd_validate)
    s = sub.add_parser("build", help="write site-data/")
    build_args(s)
    s.set_defaults(run=cmd_build)
    s = sub.add_parser("all", help="ingest, weather, validate, build")
    for f in (ingest_args, validate_args, build_args):
        f(s)
    s.set_defaults(run=cmd_all)
    s = sub.add_parser("diagnose", help="show what the city's API currently publishes")
    s.set_defaults(run=cmd_diagnose)
    s = sub.add_parser("heartbeat", help="for failed runs: leave a dated trace now and then, so that GitHub keeps the schedule alive")
    s.set_defaults(run=cmd_heartbeat)

    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        return a.run(a)
    except (CartoError, ingest.ClockError, ingest.SuspectData, store.ShrinkError, DownloadError, weather.WeatherError, census.CensusError) as e:
        if os.environ.get("GITHUB_ACTIONS"):
            print(f"::error title={type(e).__name__}::{str(e).splitlines()[0]}", file=sys.stderr)
        print(f"{type(e).__name__}: {e}", file=sys.stderr)
        return 1
