"""Persist Strava API payloads and project them into the shared activity model."""

import json
from datetime import datetime

from .columns import API_FIELDS

STREAMS = {
    "time": "timestamp",
    "distance": "distance",
    "altitude": "altitude",
    "velocity_smooth": "speed",
    "heartrate": "heart_rate",
    "cadence": "cadence",
    "watts": "power",
    "temp": "temperature",
    "moving": "moving",
    "grade_smooth": "grade",
}


LAP_FIELDS = (
    "start_date",
    "elapsed_time",
    "moving_time",
    "distance",
    "total_elevation_gain",
    "average_heartrate",
    "max_heartrate",
    "average_speed",
    "average_watts",
)


def save(db, resource, obj):
    db.execute(
        """INSERT OR REPLACE INTO raw.api VALUES (?, ?, ?, now())""",
        [resource, str(obj.get("id_str") or obj["id"]), json.dumps(obj)],
    )


def profile(db, athlete):
    save(db, "athlete", athlete)
    db.execute(
        """UPDATE athletes SET first_name=?, last_name=?, sex=?, bio=?, weight_kg=?,
               city=?, state=?, country=?""",
        [
            athlete.get(k)
            for k in ("firstname", "lastname", "sex", "bio", "weight", "city", "state", "country")
        ],
    )
    for kind in ("bikes", "shoes"):
        for item in athlete.get(kind, []):
            db.execute(
                "INSERT OR REPLACE INTO gear VALUES (?, ?, ?, ?)",
                [item["id"], kind[:-1], item.get("name"), item.get("distance")],
            )


def activity(db, owner: int, summary: dict, detail: dict, streams: dict | None) -> None:
    key = summary["id"]
    if detail.get("id") != key or detail.get("athlete", {}).get("id", owner) != owner:
        raise ValueError("Activity or athlete mismatch.")
    db.execute("INSERT OR IGNORE INTO activity_keys VALUES (?, ?)", [key, owner])
    save(db, "summary", summary)
    save(db, "detail", detail)
    obj = summary | detail
    upsert_metadata(db, key, owner, obj)
    if streams is not None:
        replace_recording(db, key, obj, streams)


def upsert_metadata(db, key, owner, obj):
    row = {col: obj[k] for col, k in API_FIELDS.items() if k in obj}
    row.update(
        activity_id=key,
        athlete_id=owner,
        last_source="api",
        sport_type=obj.get("sport_type") or obj.get("type"),
    )
    if row.get("gear_id"):
        db.execute(
            "INSERT OR IGNORE INTO gear VALUES (?, NULL, ?, NULL)",
            [row["gear_id"], (obj.get("gear") or {}).get("name")],
        )
    # Update only fields supplied by Strava. Never overwrite ZIP paths or device samples.
    updates = [f"{k}=excluded.{k}" for k in row if k not in ("activity_id", "athlete_id")]
    db.execute(
        f"""INSERT INTO activities ({",".join(row)}) VALUES ({",".join("?" for _ in row)})
        ON CONFLICT(activity_id) DO UPDATE SET {",".join(updates)}""",
        list(row.values()),
    )


def replace_recording(db, key, obj, streams):
    from .tracks import batch_insert

    save(db, "streams", {"id": key, "streams": streams})
    db.execute("DELETE FROM activity_points WHERE activity_id=? AND source='api'", [key])
    db.execute("DELETE FROM laps WHERE activity_id=? AND source='api'", [key])
    if streams:
        cols = stream_columns(streams, obj["start_date"])
        if cols and len(next(iter(cols.values()))):
            batch_insert(db, "activity_points", [(key, "api", cols)])
    laps = obj.get("laps") or []
    if laps:
        db.executemany(
            "INSERT INTO laps VALUES (?,?,?,?,?,?,?,?,?,?,?,'api')",
            [(key, i, *(lap.get(k) for k in LAP_FIELDS)) for i, lap in enumerate(laps, 1)],
        )


def stream_columns(streams: dict, start: str) -> dict:
    import numpy as np

    cols = {
        field: np.array(streams[k]["data"], dtype=float) for k, field in STREAMS.items() if k in streams
    }
    if "latlng" in streams:
        pairs = np.asarray(streams["latlng"]["data"], dtype=float)
        if pairs.size:
            cols["position_lat"], cols["position_long"] = pairs.T
    if "timestamp" in cols:
        cols["timestamp"] += datetime.fromisoformat(start).timestamp()
    if len(set(map(len, cols.values()))) > 1:
        raise ValueError("Inconsistent activity stream lengths.")
    return cols


def collections(db, snapshots, before):
    # The timestamp also covers empty collections. Never publish a partial refresh.
    for name, objects in snapshots.items():
        db.execute("DELETE FROM raw.api WHERE resource=?", [name])
        if objects:
            db.execute(
                """INSERT OR REPLACE INTO raw.api
                   SELECT ?, unnest(?), unnest(?::JSON[]), now()""",
                [
                    name,
                    [str(obj.get("id_str") or obj["id"]) for obj in objects],
                    [json.dumps(obj) for obj in objects],
                ],
            )
    db.execute("UPDATE meta.state SET collections_at=to_timestamp(?)", [before])


def changes(db, items):
    """Yield changed summaries with a flag for activities needing API streams."""
    if not items:
        return
    by_id = {item["id"]: item for item in items}
    rows = db.execute(
        """SELECT a.activity_id, a.file_path, r.payload
           FROM activities a LEFT JOIN raw.api r
             ON r.resource='summary' AND r.id=a.activity_id::VARCHAR
           WHERE a.activity_id IN (SELECT unnest(?::BIGINT[]))""",
        [list(by_id)],
    ).fetchall()
    cached = {key: (path, payload) for key, path, payload in rows}
    for key, item in by_id.items():
        file_path, previous = cached.get(key, (None, None))
        if previous and json.loads(previous) == item:
            continue
        yield item, not file_path
