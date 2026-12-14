"""Command line entry point."""

import argparse
import csv
import os
import sys
import time
from importlib.metadata import version
from pathlib import Path
from zipfile import BadZipFile

import duckdb

from .database import connect, import_zip

DB = Path("strava.duckdb")
TOTALS = ("activities", "activity_points", "laps", "route_points", "meta.issues")


def run(path: Path | None) -> None:
    if path:
        import_zip(path, DB)
    elif not DB.exists():
        raise ValueError("Import your ZIP first with strava-db /path/to/export.zip")

    with connect(DB) as db:
        if not path:
            from .api import sync

            sync(db)
        for table in TOTALS:
            count = db.sql(f"SELECT count(*) FROM {table}").fetchone()[0]
            print(f"{count:>12,}  {table}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Import a Strava ZIP into strava.duckdb, or sync via OAuth."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {version('strava-db')}")
    parser.add_argument("zip", nargs="?", type=Path, help="bulk export (omit to sync)")
    args = parser.parse_args()
    start = time.monotonic()
    os.umask(0o077)
    try:
        run(args.zip)
    except (OSError, TypeError, ValueError, BadZipFile, csv.Error, duckdb.Error, RuntimeError) as err:
        sys.exit(f"Error: {err}")
    except KeyboardInterrupt:
        sys.exit("Interrupted.")
    print(f"{DB} · {time.monotonic() - start:.2f}s")
