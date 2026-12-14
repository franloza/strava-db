"""Decode device tracks into column batches, avoiding per-sample SQL inserts."""

import gzip
import multiprocessing
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import UTC, datetime
from xml.etree import ElementTree as ET

import fitfast
import numpy as np

# Source field names in destination column order. Prefer enhanced FIT metrics.
POINT = (
    "timestamp",
    "position_lat",
    "position_long",
    "enhanced_altitude altitude",
    "distance",
    "enhanced_speed speed",
    "heart_rate",
    "cadence",
    "power",
    "temperature",
    "grade",
    "moving",
)
LAP = (
    "start_time",
    "total_elapsed_time",
    "total_timer_time",
    "total_distance",
    "total_ascent",
    "avg_heart_rate",
    "max_heart_rate",
    "enhanced_avg_speed avg_speed",
    "avg_power",
)
XML_FIELDS = {
    "ele": "altitude",
    "time": "timestamp",
    "hr": "heart_rate",
    "cad": "cadence",
    "atemp": "temperature",
    "watts": "power",
    "latitudedegrees": "position_lat",
    "longitudedegrees": "position_long",
    "altitudemeters": "altitude",
    "distancemeters": "distance",
    "value": "heart_rate",
    "runcadence": "cadence",
}


def epoch(value):
    dt = datetime.fromisoformat(value)
    return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).timestamp()


def tcx_laps(root):
    fields = {
        "total_timer_time": "TotalTimeSeconds",
        "total_distance": "DistanceMeters",
        "avg_heart_rate": "AverageHeartRateBpm/{*}Value",
        "max_heart_rate": "MaximumHeartRateBpm/{*}Value",
    }
    nodes = root.findall(".//{*}Lap")
    if not nodes:
        return {}
    cols = {
        key: np.array([n.findtext("{*}" + field) for n in nodes], dtype=float)
        for key, field in fields.items()
    }
    cols["start_time"] = np.array(
        [epoch(n.get("StartTime")) if n.get("StartTime") else np.nan for n in nodes]
    )
    return cols


def xml_track(root):
    cols = {}
    count = 0
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] not in ("trkpt", "rtept", "Trackpoint"):
            continue
        values = {"position_lat": node.get("lat"), "position_long": node.get("lon")}
        for child in node.iter():
            key = child.tag.rsplit("}", 1)[-1].lower()
            field = XML_FIELDS.get(key, key)
            if child.text and field in (
                "altitude",
                "timestamp",
                "heart_rate",
                "cadence",
                "temperature",
                "power",
                "position_lat",
                "position_long",
                "speed",
                "distance",
            ):
                values[field] = child.text
        if values.get("timestamp"):
            values["timestamp"] = epoch(values["timestamp"])
        for key in values.keys() - cols.keys():
            cols[key] = [None] * count
        for key, col in cols.items():
            col.append(values.get(key))
        count += 1
    return {k: np.asarray(v, dtype=float) for k, v in cols.items()}


def decode(item):
    path, data = item
    suffix = path.lower().removesuffix(".gz")
    if path.lower().endswith(".gz"):
        data = gzip.decompress(data)
    if suffix.endswith(".fit"):
        return "fit", fitfast.records(data), fitfast.records(data, message="lap")
    if suffix.endswith((".gpx", ".tcx")):
        root = ET.fromstring(data.lstrip())
        return suffix[-3:], xml_track(root), tcx_laps(root) if suffix.endswith(".tcx") else {}
    raise ValueError("unsupported format")


def batch_insert(db, table, batch):
    if not batch:
        return
    is_route = table == "route_points"
    is_lap = table == "laps"
    fields = POINT[1:4] if is_route else LAP if is_lap else POINT
    sizes = [len(next(iter(cols.values()))) for _, _, cols in batch]
    keys = [key for key, _, _ in batch]
    arrays = {
        "owner": np.repeat(keys, sizes),
        "idx": np.concatenate([np.arange(int(is_lap), n + int(is_lap), dtype=np.int32) for n in sizes]),
    }
    projection = ["owner", "idx"]
    for i, names in enumerate(fields):
        names = names.split()
        columns = [next((cols[k] for k in names if k in cols), None) for _, _, cols in batch]
        if all(v is None for v in columns):
            projection.append("NULL")
            continue
        key = f"v{i}"
        arrays[key] = np.concatenate(
            [v if v is not None else np.full(n, np.nan) for v, n in zip(columns, sizes, strict=True)]
        )
        projection.append(f"to_timestamp({key})" if i == 0 and not is_route else key)
    params = []
    if not is_route:
        sources = [source for _, source, _ in batch]
        if len(set(sources)) == 1:
            projection.append("?")
            params.append(sources[0])
        else:
            arrays["origin"] = np.repeat(sources, sizes)
            projection.append("origin")
    db.register("samples", arrays)
    try:
        db.execute(f"INSERT INTO {table} SELECT {', '.join(projection)} FROM samples", params)
    finally:
        db.unregister("samples")


def load_files(db, z, members):
    activities = dict(
        db.sql("SELECT file_path, activity_id FROM activities WHERE file_path IS NOT NULL").fetchall()
    )
    routes = {
        r[0] for r in db.sql("SELECT file_path FROM archive.routes WHERE file_path IS NOT NULL").fetchall()
    }
    for path in (activities.keys() | routes) - members.keys():
        db.execute("INSERT INTO meta.issues VALUES (?, 'missing file')", [path])
    executor = (
        ProcessPoolExecutor(max_workers=4, mp_context=multiprocessing.get_context("spawn"))
        if len(activities) > 100
        else ThreadPoolExecutor(max_workers=4)
    )
    with executor as pool:
        count = 0
        for files, futures in file_batches(z, members, activities.keys() | routes, pool):
            db.executemany("INSERT INTO raw.files VALUES (?, ?)", list(files.items()))
            write_tracks(db, futures, activities, routes)
            count += len(files)
            print(f"  {count:,}/{len(members):,} files", end="\r", flush=True)
    print()


def write_tracks(db, futures, activities, routes):
    points, laps, coords = [], [], []
    for path, future in futures.items():
        try:
            source, samples, splits = future.result()
        except (ValueError, fitfast.FitDecodeError, ET.ParseError, OSError, EOFError) as err:
            db.execute("INSERT INTO meta.issues VALUES (?, ?)", [path, str(err)[:200]])
            continue
        if splits and path in activities:
            laps.append((activities[path], source, splits))
        if not samples or not len(next(iter(samples.values()))):
            continue
        if path in routes:
            coords.append((path, source, samples))
        else:
            points.append((activities[path], source, samples))
    batch_insert(db, "activity_points", points)
    batch_insert(db, "laps", laps)
    batch_insert(db, "route_points", coords)


def file_batches(z, members, tracks, pool):
    """Keep one batch decoding ahead of the DuckDB writer."""
    paths = iter(members)
    pending = None
    while True:
        files, futures = {}, {}
        size = 0
        for path in paths:
            data = z.read(members[path])
            files[path] = data
            if path in tracks:
                futures[path] = pool.submit(decode, (path, data))
            size += len(data)
            if len(files) >= 96 or size >= 16 * 1024**2:
                break
        if pending:
            yield pending
        if not files:
            break
        pending = files, futures
