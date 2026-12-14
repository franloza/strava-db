"""Read the bulk export without extracting user-supplied paths."""

import csv
import hashlib
import io
import json
import re
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from zipfile import ZipFile

from .columns import API_FIELDS, SPORTS, TABLES

HERE = Path(__file__).parent
ACTIVITY_COLUMNS = [
    line.split("\t") for line in (HERE / "activities.tsv").read_text(encoding="utf-8").splitlines()
]
MONTHS = {
    month: n
    for language in (
        "jan feb mar apr may jun jul aug sep oct nov dec",
        "ene feb mar abr may jun jul ago sept oct nov dic",
    )
    for n, month in enumerate(language.split(), 1)
}


def timestamp(value: str) -> str:
    # Avoid process-wide locale changes. Strava exports UTC in both formats.
    if value[:4].isdigit():
        return datetime.fromisoformat(value).isoformat()
    value = value.lower().replace(",", " ").replace(".", "")
    fields = value.split()
    if fields[0].isdigit():
        day, month, year, *clock = fields
    else:
        month, day, year, *clock = fields
    h, m, s = map(int, clock[0].split(":")) if clock else (0, 0, 0)
    if len(clock) > 1:
        h = h % 12 + 12 * (clock[1] == "pm")
    return datetime(int(year), MONTHS[month], int(day), h, m, s, tzinfo=UTC).isoformat()


def activity_columns(labels):
    positions = defaultdict(list)
    for i, label in enumerate(labels):
        positions[label.strip().lower()].append(i)
    for name, kind, en, es in ACTIVITY_COLUMNS:
        indices = positions[en.lower()] or positions[es.lower()]
        # A single Distance is a display value unless it follows Moving Time.
        if name == "display_distance" and len(indices) == 1 and indices[0] > 12:
            yield name, kind, None
        else:
            yield name, kind, indices.pop(0) if indices else None


def load_table(db, dataset, labels, rows):
    if dataset == "activities":
        columns = list(activity_columns(labels))
    else:
        columns = []
        for i, spec in enumerate(TABLES[dataset].split()):
            name, _, kind = spec.partition(":")
            columns.append((name, kind or "VARCHAR", i))
    expressions = []
    for name, kind, pos in columns:
        if pos is None:
            expressions.append(f'NULL::{kind} AS "{name}"')
            continue
        if kind in ("TIMESTAMPTZ", "DATE", "BOOLEAN"):
            for n, row in enumerate(rows, 1):
                if pos >= len(row) or not row[pos]:
                    continue
                try:
                    if kind == "BOOLEAN":
                        row[pos] = {"1.0": "true", "0.0": "false"}.get(row[pos], row[pos])
                    else:
                        row[pos] = timestamp(row[pos])
                except (KeyError, ValueError, IndexError) as err:
                    raise ValueError(f"{dataset}.csv row {n}, unsupported {name} format") from err
        expressions.append(f"""nullif(cells[{pos + 1}], '')::{kind} AS "{name}" """)
    db.execute(
        f"""CREATE TABLE archive.{dataset} AS
        SELECT row_number() OVER ()::INTEGER AS row_no, {",".join(expressions)}
        FROM (SELECT unnest(?::JSON::VARCHAR[][]) AS cells)""",
        [json.dumps(rows)],
    )


def load_csvs(db, z, members):
    csv.field_size_limit(32 * 1024**2)
    datasets = {}
    for path, info in members.items():
        if "/" in path or not path.endswith(".csv"):
            continue
        name = path[:-4]
        with io.TextIOWrapper(z.open(info), encoding="utf-8-sig", newline="") as stream:
            reader = csv.reader(stream, strict=True)
            labels = next(reader, [])
            rows = [r for r in reader if r]
        db.execute("INSERT INTO raw.headers VALUES (?,?)", [name, labels])
        db.execute(
            """INSERT INTO raw.csv_rows
                    SELECT ?, row_number() OVER (), cells FROM
                    (SELECT unnest(?::JSON::VARCHAR[][]) AS cells)""",
            [name, json.dumps(rows)],
        )
        datasets[name] = labels, rows
    if not {"activities", "profile"} <= datasets.keys():
        raise ValueError("Expected activities.csv and profile.csv in a Strava bulk export.")
    for name in [*TABLES, "activities"]:
        load_table(db, name, *datasets.get(name, ([], [])))
    return len(datasets)


def model(db):
    if db.sql("SELECT count(*) FROM archive.profile").fetchone()[0] != 1:
        raise ValueError("Expected one athlete in profile.csv.")
    db.execute((HERE / "model.sql").read_text())
    db.execute(
        """UPDATE activities SET sport_type = m.sport FROM
        (SELECT unnest(?) AS label, unnest(?) AS sport) m WHERE sport_type = m.label""",
        [list(SPORTS), list(SPORTS.values())],
    )
    if db.sql("SELECT count(*) FROM activities WHERE distance_m IS NULL").fetchone()[0]:
        print("Warning: some activities lack a metric distance. See archive.activities.display_distance.")


def checksum(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def archive_members(z: ZipFile) -> dict:
    files = [i for i in z.infolist() if not i.is_dir()]
    roots = [
        i.filename.removesuffix("activities.csv")
        for i in files
        if re.search(r"(^|/)activities\.csv$", i.filename)
    ]
    if len(roots) != 1:
        raise ValueError("Expected one activities.csv in a Strava bulk ZIP.")
    members = {i.filename.removeprefix(roots[0]): i for i in files}
    if len(members) != len(files):
        raise ValueError("Duplicate paths in archive.")
    return members


def backfill(db, path: Path, digest: str) -> None:
    from .tracks import load_files

    db.execute((HERE / "schema.sql").read_text())
    labels = {name: label for name, _, label, _ in ACTIVITY_COLUMNS}
    fields = dict(API_FIELDS, activity_id="id", athlete_id="athlete.id", sport_type="sport_type")
    names = sorted(labels.keys() | fields.keys())
    db.execute(
        "INSERT INTO meta.activity_fields SELECT unnest(?), unnest(?), unnest(?)",
        [names, [labels.get(n) for n in names], [fields.get(n) for n in names]],
    )
    with ZipFile(path) as z:
        members = archive_members(z)
        print(f"Reading {len(members):,} files…", flush=True)
        # ZIP timestamps have no offset. Use the export's UTC convention and replay 24 h on sync.
        exported = datetime(*members["activities.csv"].date_time, tzinfo=UTC)
        tables = load_csvs(db, z, members)
        model(db)
        print(f"Loaded {tables} CSVs. Decoding tracks…", flush=True)
        load_files(db, z, members)
    db.execute((HERE / "views.sql").read_text())
    db.execute((HERE / "quality.sql").read_text())
    db.execute(
        """INSERT INTO meta.state (athlete_id, archive_sha256, through_at)
        SELECT athlete_id, ?, least(date_trunc('second', now()),
            greatest(?::TIMESTAMPTZ, (SELECT max(started_at) FROM activities))) FROM athletes""",
        [digest, exported],
    )
