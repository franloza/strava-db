"""DuckDB connections, transactions and safe replacement of local databases."""

import os
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple

import duckdb

from .archive import backfill, checksum


class Snapshot(NamedTuple):
    athlete_id: int
    digest: str
    through: float | None
    activities: int


def connect(path: Path) -> duckdb.DuckDBPyConnection:
    db = duckdb.connect(str(path))
    db.execute("SET TimeZone='UTC'; SET enable_progress_bar=false")
    return db


@contextmanager
def transaction(db):
    db.begin()
    try:
        yield
    except BaseException:
        db.rollback()
        raise
    else:
        db.commit()


def snapshot(db) -> Snapshot:
    row = db.sql("""SELECT athlete_id, archive_sha256, epoch(through_at),
                       (SELECT count(*) FROM activities) FROM meta.state""").fetchone()
    if not row:
        raise ValueError("Missing import metadata. Import a fresh ZIP in a separate directory.")
    return Snapshot(*row)


def validate_replacement(db, previous: Snapshot) -> None:
    current = snapshot(db)
    if current.athlete_id != previous.athlete_id:
        raise ValueError("Different Strava athlete. Use a separate directory.")
    if previous.through is not None and (current.through is None or current.through < previous.through):
        raise ValueError("ZIP predates the current database. Use a newer export.")
    if previous.activities and not current.activities:
        raise ValueError("Refusing to replace an activity history with an empty export.")
    problems = db.sql("SELECT check_name FROM meta.quality WHERE failures > 0").fetchall()
    if problems:
        raise ValueError("Replacement failed validation: " + ", ".join(name for (name,) in problems))


def import_zip(path: Path, target: Path) -> None:
    digest = checksum(path)
    previous = None
    if target.exists():
        with connect(target) as db:
            previous = snapshot(db)
        if previous.digest == digest:
            print("Archive already imported. Run without arguments to sync.")
            return

    with TemporaryDirectory(dir=target.parent) as scratch:
        tmp = Path(scratch) / target.name
        with connect(tmp) as db, transaction(db):
            backfill(db, path, digest)
            if previous:
                validate_replacement(db, previous)

        if previous is None:
            os.link(tmp, target)
            return
        with connect(target) as db:
            if snapshot(db) != previous:
                raise ValueError("Database changed during import. Retry with a fresh ZIP.")
            db.execute("CHECKPOINT")
        backup = target.with_suffix(f".previous-{time.time_ns()}.duckdb")
        os.link(target, backup)
        tmp.replace(target)
        print(f"Previous database saved as {backup}")
