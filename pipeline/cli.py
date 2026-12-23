"""python -m pipeline <migrate|ingest|validate|build|all|diagnose>"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from dataclasses import asdict
from pathlib import Path

from . import build_site, ingest, migrate_legacy, store, validate
from .carto import CartoError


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
    r = ingest.run(full=a.full, clock=a.clock)
    facts = {k: v for k, v in asdict(r).items() if k != "clocks"}
    print("\n".join(f"{k:<14} {v}" for k, v in facts.items()))
    if os.environ.get("GITHUB_ACTIONS"):
        for note in r.notes:
            print(f"::warning title=Ingest::{note}")
    _summary(f"### {r.mode.capitalize()} ingest\n\n| | |\n|---|---|\n" + "\n".join(f"| {k} | {v} |" for k, v in facts.items() if k != "mode"))
    return 0


def cmd_validate(a) -> int:
    checks = validate.run_checks(store.read_all())
    if a.only_freshness:
        checks = [c for c in checks if c.name == validate.FRESHNESS]
    print(validate.format_checks(checks))
    if not a.only_freshness:
        _summary("### Data quality\n\n" + validate.markdown(checks))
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
    return cmd_ingest(a) or cmd_validate(a) or cmd_build(a)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m pipeline", description="phiti data pipeline")
    sub = p.add_subparsers(dest="cmd", required=True)

    def ingest_args(s):
        s.add_argument("--full", action="store_true", help="re-read all history instead of the recent window and open requests")
        s.add_argument("--clock", choices=["utc", "auto"], default="utc", help="auto: convert timestamps found to be mislabelled instead of stopping")

    def validate_args(s):
        s.add_argument("--allow-stale", action="store_true", help="report old data but do not fail on it")
        s.add_argument("--only-freshness", action="store_true", help="check nothing but the age of the newest request")

    def build_args(s):
        s.add_argument("--out", type=Path, default=build_site.config.SITE_DIR)

    s = sub.add_parser("migrate", help="one-off: rebuild data/requests from the old graffiti.csv in git history")
    for name in migrate_legacy.SOURCES:
        s.add_argument(f"--{name}", type=Path, help=f"read {name} data from this file instead of git {migrate_legacy.SOURCES[name]}")
    s.set_defaults(run=cmd_migrate)
    s = sub.add_parser("ingest", help="update data/requests from the city's API")
    ingest_args(s)
    s.set_defaults(run=cmd_ingest)
    s = sub.add_parser("validate", help="run the data-quality checks; nonzero exit if an error-level check fails")
    validate_args(s)
    s.set_defaults(run=cmd_validate)
    s = sub.add_parser("build", help="write site-data/")
    build_args(s)
    s.set_defaults(run=cmd_build)
    s = sub.add_parser("all", help="ingest, validate, build")
    for f in (ingest_args, validate_args, build_args):
        f(s)
    s.set_defaults(run=cmd_all)
    s = sub.add_parser("diagnose", help="show what the city's API currently publishes")
    s.set_defaults(run=cmd_diagnose)

    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        return a.run(a)
    except (CartoError, ingest.ClockError, store.ShrinkError) as e:
        if os.environ.get("GITHUB_ACTIONS"):
            print(f"::error title={type(e).__name__}::{str(e).splitlines()[0]}", file=sys.stderr)
        print(f"{type(e).__name__}: {e}", file=sys.stderr)
        return 1
