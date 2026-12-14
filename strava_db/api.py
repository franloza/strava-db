"""Resumable incremental sync. Only a complete scan advances the cursor."""

import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from itertools import chain, islice

from . import store
from .auth import TOKEN, get
from .database import transaction

COLLECTION_TTL = 6 * 3600
OVERLAP = 24 * 3600
MAX_GAP = 14 * 86400


def pages(path, **params):
    page = 1
    while True:
        rows = get(path, page=page, per_page=200, **params)
        if not isinstance(rows, list):
            raise TypeError("Unexpected Strava page response. Retry to resume.")
        if not rows:
            return
        yield from rows
        page += 1


def scan_window(through, now):
    """Strava uses exclusive bounds in whole seconds."""
    if through is None or now - through > MAX_GAP:
        raise ValueError("More than 14 days or no sync cursor. Import a fresh Strava ZIP first.")
    if through > now:
        raise ValueError("Sync cursor is in the future. Check the system clock and ZIP timestamp.")
    return max(0, int(through) - OVERLAP - 1), now


def activity_jobs(pool, changes):
    """Prefetch at most two workouts. Consume results in Strava order."""
    pending = deque()
    for item, needs_streams in changes:
        path = f"activities/{item['id']}"
        detail = pool.submit(get, path, include_all_efforts="true")
        streams = None
        if needs_streams:
            streams = pool.submit(
                get, f"{path}/streams", keys=",".join([*store.STREAMS, "latlng"]), key_by_type="true"
            )
        pending.append((item, detail, streams))
        if len(pending) == 2:
            yield pending.popleft()
    yield from pending


def collections_due(db, now: int) -> bool:
    if "collections_at" not in db.sql("FROM meta.state").columns:
        # Legacy versions refreshed every collection at each successful sync.
        with transaction(db):
            db.execute("ALTER TABLE meta.state ADD COLUMN collections_at TIMESTAMPTZ")
            db.execute("UPDATE meta.state SET collections_at=synced_at")
    last = db.sql("SELECT epoch(collections_at) FROM meta.state").fetchone()[0]
    return last is None or now - last >= COLLECTION_TTL


def fetch_collections(pool, owner):
    print("Refreshing routes, clubs and starred segments…", flush=True)
    resources = {
        "routes": f"athletes/{owner}/routes",
        "clubs": "athlete/clubs",
        "starred_segments": "segments/starred",
    }
    return {name: pool.submit(list, pages(path)) for name, path in resources.items()}


def sync(db) -> None:
    owner, through = db.sql("SELECT athlete_id, epoch(through_at) FROM meta.state").fetchone()
    after, before = scan_window(through, int(time.time()))
    changed = 0
    print("Checking athlete and activities…", flush=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        # On first login only the main thread should start interactive OAuth.
        summaries = pages("athlete/activities", after=after, before=before)
        items = pool.submit(list, summaries) if TOKEN.exists() else None
        athlete = get("athlete")
        if athlete["id"] != owner:
            raise ValueError(
                "Different Strava athlete. Remove .strava-token.json and authorize the ZIP owner."
            )
        snapshots = fetch_collections(pool, owner) if collections_due(db, before) else {}
        changes = store.changes(db, items.result() if items else list(summaries))
        jobs = activity_jobs(pool, changes)
        # Start fetching workouts while the collections are still downloading.
        first = list(islice(jobs, 1))
        collections = {name: job.result() for name, job in snapshots.items()}
        with transaction(db):
            store.profile(db, athlete)
            if collections:
                store.collections(db, collections, before)
        for changed, (item, detail, streams) in enumerate(chain(first, jobs), 1):
            data = detail.result()
            samples = streams.result() if streams else None
            with transaction(db):
                store.activity(db, owner, item, data, samples)
            print(f"  {changed} activities updated", end="\r", flush=True)
    db.execute("UPDATE meta.state SET through_at=to_timestamp(?), synced_at=now()", [before])
    print(f"Synced {changed} activities.")
