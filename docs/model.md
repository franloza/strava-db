# Data model

## Database architecture

Each database belongs to one athlete. **Build queries and apps against `main`**, the default schema. `FROM activities` and `FROM main.activities` read the same table.

```mermaid
flowchart LR
  Z[Strava ZIP] -->|Typed CSVs| A[archive]
  Z -->|Files and CSV cells| R[raw]
  Z -->|Device tracks| M[main]
  A -->|Profile and workouts| M
  S[Strava API] -->|JSON| R
  S -->|Incremental updates| M
  R -->|JSON views| M
  M -.->|Quality checks| T[meta]
  T -.->|Sync cursor| S
```

| Schema | Use it for | When it changes |
| --- | --- | --- |
| `main` | Analyze workouts, laps, sensor readings and gear | ZIP import and [API sync](#sync-and-recovery). Weather, tags, media links and messages come from the ZIP only. |
| `archive` | Inspect the typed export, including goals, challenges and followers | Only when you import a new ZIP. |
| `raw` | Recover files, inspect original CSV cells or read API payloads | ZIP entries stay fixed until the next import. Sync updates `raw.api`. |
| `meta` | Look up columns and units, check sync progress or audit data | Import and sync write state. The dictionary and quality views reflect the current database. |

For example, find workouts added since the last export by comparing activity IDs. An API edit to an existing workout keeps its ID.

```sql
SELECT activity_id, started_at, name
FROM main.activities
ANTI JOIN archive.activities USING (activity_id)
ORDER BY started_at DESC;
```

## Find a field

```sql
SELECT column_name, data_type, unit, export_label, api_field, comment
FROM meta.dictionary
WHERE schema_name = 'main' AND table_name = 'activities'
ORDER BY column_index;
```

See [activity headers](../strava_db/activities.tsv) for English and Spanish mappings and [column definitions](../strava_db/columns.py) for other CSVs and API keys. Original headings are in `raw.headers`.

## Relationships

```mermaid
erDiagram
  athletes ||--o{ activity_keys : owns
  activity_keys ||--|| activities : describes
  gear o|--o{ activities : used
  activity_keys ||--o{ activity_points : samples
  activity_keys ||--o{ laps : splits
  activities ||--o| activity_weather : observed
  activities ||--o{ activity_tags : tagged
  activities ||--o{ activity_media : links
  activities ||--o{ segment_efforts : includes
  activities ||--o{ structured_details : exercises
  routes ||--o{ route_points : contains
```

The physical constraints are in [schema.sql](../strava_db/schema.sql). Views and export-only joins are logical relationships. Use the keys below to avoid multiplying totals across one-to-many joins.

| Relation | Grain and key | Notes |
| --- | --- | --- |
| `athletes` | One owner by `athlete_id` | Current profile. Original email and consent stay in `archive.profile`. |
| `activity_keys` | One stable `activity_id` | Parent of editable metadata, samples and laps. |
| `activities` | One `activity_id` | Latest known fields. `last_source` identifies the last metadata writer. Join `archive.activities` for all export fields. |
| `gear` | One observed `gear_id` | ZIP keys start with `zip:`. API gear uses opaque IDs. A single physical item can have both. Names are ambiguous. |
| `activity_points` | `activity_id, point_no` from zero | Device or API samples. Order by index, as timestamps may repeat. |
| `laps` | `activity_id, lap_no` from one | FIT laps, TCX laps or API laps. `timer_s` is source-specific. |
| `track_coverage` | One `activity_id` | Recorded, empty, missing file reference (`no_file`) or error. See `meta.issues` for failed paths. |
| `activity_weather` | Up to one observation per activity | ZIP weather fields. Humidity, cloud cover and precipitation probability are fractions. |
| `activity_media`, `activity_tags` | One file or tag per activity | ZIP lists split on pipes. Join `file_path = raw.files.path` for bytes. |
| `segment_efforts` | API effort by `effort_id` | Join by `activity_id` or `segment_id`. Detailed activities only. |
| `route_points` | `file_path, point_no` from zero | Join `archive.routes` by path. Route names may repeat. |
| `messages` | One exported message | Conversation ID, timestamp, body and original JSON. |
| `api_routes`, `api_clubs`, `api_starred_segments` | One current resource per API ID | Separate from ZIP snapshots which can omit IDs. Route IDs are strings to preserve precision. |
| `weekly` | UTC Monday and sport | Sessions, kilometres, moving hours and ascent. |

### Units and time

- `started_at` and `recorded_at` are instants. Set `SET TimeZone='UTC'` for consistent display. `local_start` is the API's local wall clock without a time zone. The importer interprets zone-less export times as UTC.
- `_m` means metres, `_s` seconds, `_ms` milliseconds, `_mps` metres per second, `_bpm` beats per minute, `_w` watts, `_kg` kilograms, `_c` Celsius, `_kcal` kilocalories, `_pct` percent. Coordinates use decimal degrees. Cadence follows the source and may count one foot.
- Repeated activity headings have different meanings. The first Distance is localized display text. The second is metric. A missing metric stays NULL. No distance is calculated from GPS. Unknown sport labels retain their spelling.
- Device samples may have gaps. `distance_m` on a sample is cumulative. Avoid summing it. Compare sensor and API data within a source when smoothing matters.

### Archive and provenance

All snapshot tables include a one-based `row_no` within their CSV. Join it to `raw.csv_rows` with `dataset` equal to the table name. Blank lines are excluded. Missing fields are NULL. An empty table may mean a missing CSV. Check `raw.headers` to distinguish the two.

| Area | Tables in `archive` |
| --- | --- |
| Training | `activities`, `structured_details`, `goals`, `monthly_recap_achievements`, `global_challenges`, `group_challenges` |
| Equipment and media | `bikes`, `shoes`, `components`, `media` |
| Navigation | `routes`, `segments`, `starred_routes`, `starred_segments`, `local_legend_segments` |
| Community | `clubs`, `memberships`, `events`, `followers`, `following`, `blocks`, `posts`, `comments`, `reactions`, `flags` |
| Account | `profile`, `general_preferences`, `privacy_zones`, `logins`, `orders`, `applications`, `connected_apps`, `intercom_tickets`, `mobile_device_identifiers` |
| Variable settings | `settings` contains email, consent opt-outs, social and visibility preferences as dataset, row, original setting and value |

Use `archive.structured_details.activity_id` for gym exercises. A segment can lack an activity ID. Exported comments lack a target ID. Reactions reference different object types, including other athletes' objects. Avoid linking by name or timestamp alone.

`raw.files` holds every non-directory ZIP entry as bytes, relative to the export root. Inner gzip files remain compressed. The ZIP container and its metadata are separate, so keep the original ZIP as a backup. `raw.api` holds the latest JSON per resource and ID, including data outside the typed projections.

## Sync and recovery

| Event | Behavior |
| --- | --- |
| Same ZIP | SHA-256 match. No changes. |
| New ZIP | Validate owner, age, nonempty history and quality checks before replacing the file. The old database stays in `strava.previous-<timestamp>.duckdb`, including custom tables and API-only data. |
| First sync | Estimate the snapshot time from the original `activities.csv` ZIP timestamp (UTC), bounded by the latest workout and import time. Repacking the ZIP can reset the timestamp. |
| Every sync | Verify ownership and refresh profile and gear. [Scan activities](https://developers.strava.com/docs/reference/#api-Activities-getLoggedInAthleteActivities) from 24 hours before `meta.state.through_at` until the run starts. Only a complete scan advances the cursor. |
| Changed summary | Fetch details and segment efforts. Use [API streams](https://developers.strava.com/docs/reference/#api-Streams-getActivityStreams) and laps when there is no device file. A stream 404 means no samples. |
| First run or six hours since `collections_at` | Refresh routes, clubs and starred segments together. A failed refresh preserves the previous snapshot. |
| Interrupted or [rate limited](https://developers.strava.com/docs/rate-limits/) | Retry later. Completed activities are committed individually. Unchanged summaries skip detail requests. |
| Missing cursor or gap over 14 days | Import a fresh ZIP. |

Sync keeps deleted activities and can miss late uploads, older edits and changes hidden behind unchanged summaries. Original files, media and messages require a fresh export. API activities provide counts for comments and kudos.

## Audit

```sql
SELECT * FROM meta.quality WHERE failures > 0;
SELECT * FROM meta.source_comparison ORDER BY abs(distance_delta_m) DESC NULLS LAST;
```

[Quality checks](../strava_db/quality.sql) cover relationships, missing files, duplicate keys, metrics, GPS and timestamps. Initial imports log unreadable tracks in `meta.issues`. Replacements must pass all checks.

Differences are API minus ZIP. Rounding can affect heart rate. Compare gear IDs with care because an edit can change the equipment.

## Example queries

```sql
-- Inspect the last recorded workout in sample order.
SELECT point_no, recorded_at, distance_m, hr_bpm, power_w
FROM activity_points
WHERE activity_id = (
    SELECT activity_id FROM activities JOIN track_coverage USING (activity_id)
    WHERE status = 'recorded' ORDER BY started_at DESC LIMIT 1
)
ORDER BY point_no LIMIT 20;

-- Total distance by observed equipment ID.
SELECT g.gear_id, g.name, round(sum(a.distance_m) / 1000, 1) AS km
FROM activities a JOIN gear g USING (gear_id)
GROUP BY g.gear_id, g.name ORDER BY km DESC;

-- Inspect file coverage before trusting an analysis.
SELECT status, count(*) AS activities FROM track_coverage GROUP BY status;
```
