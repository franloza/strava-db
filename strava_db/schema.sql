CREATE SCHEMA raw;
CREATE SCHEMA archive;
CREATE SCHEMA meta;

CREATE TABLE meta.state (
    athlete_id BIGINT PRIMARY KEY,
    archive_sha256 VARCHAR NOT NULL,
    imported_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    through_at TIMESTAMPTZ,
    synced_at TIMESTAMPTZ,
    collections_at TIMESTAMPTZ
);
COMMENT ON COLUMN meta.state.collections_at IS 'Last successful refresh of routes, clubs and starred segments (UTC).';
COMMENT ON COLUMN meta.state.through_at IS 'Estimated ZIP snapshot time, then the exclusive upper bound of the last complete API scan (UTC).';
CREATE TABLE meta.issues (path VARCHAR, reason VARCHAR);
CREATE TABLE raw.files (path VARCHAR PRIMARY KEY, content BLOB NOT NULL);
COMMENT ON TABLE raw.files IS 'Original unzipped members including private messages, GPS files, account data and media. Inner gzip compression is intact.';
CREATE TABLE raw.headers (dataset VARCHAR PRIMARY KEY, labels VARCHAR[] NOT NULL);
CREATE TABLE raw.csv_rows (dataset VARCHAR, row_no INTEGER, cells VARCHAR[], PRIMARY KEY(dataset, row_no));
CREATE TABLE raw.api (
    resource VARCHAR, id VARCHAR, payload JSON NOT NULL, fetched_at TIMESTAMPTZ DEFAULT now(),
    PRIMARY KEY (resource, id)
);

CREATE TABLE athletes (
    athlete_id BIGINT PRIMARY KEY, first_name VARCHAR, last_name VARCHAR,
    sex VARCHAR, bio VARCHAR, weight_kg DOUBLE, city VARCHAR, state VARCHAR, country VARCHAR
);
CREATE TABLE gear (
    gear_id VARCHAR PRIMARY KEY, kind VARCHAR, name VARCHAR, distance_m DOUBLE
);
COMMENT ON COLUMN gear.gear_id IS 'Export identifiers have a zip: prefix. API identifiers are opaque strings. Names need not be unique.';

CREATE TABLE activity_keys (
    activity_id BIGINT PRIMARY KEY,
    athlete_id BIGINT NOT NULL REFERENCES athletes(athlete_id)
);
COMMENT ON TABLE activity_keys IS 'Stable activity identities. Sensor samples retain their foreign keys when metadata changes.';
CREATE TABLE activities (
    activity_id BIGINT PRIMARY KEY REFERENCES activity_keys(activity_id),
    athlete_id BIGINT NOT NULL REFERENCES athletes(athlete_id),
    started_at TIMESTAMPTZ NOT NULL, local_start TIMESTAMP, timezone VARCHAR,
    name VARCHAR, sport_type VARCHAR NOT NULL, description VARCHAR, private_note VARCHAR,
    gear_id VARCHAR REFERENCES gear(gear_id), file_path VARCHAR,
    elapsed_s INTEGER, moving_s INTEGER, distance_m DOUBLE, elevation_gain_m DOUBLE,
    elevation_loss_m DOUBLE, elevation_low_m DOUBLE, elevation_high_m DOUBLE,
    avg_speed_mps DOUBLE, max_speed_mps DOUBLE, avg_hr_bpm DOUBLE, max_hr_bpm DOUBLE,
    avg_cadence DOUBLE, max_cadence DOUBLE, avg_power_w DOUBLE, max_power_w DOUBLE,
    weighted_power_w DOUBLE, calories_kcal DOUBLE, avg_temp_c DOUBLE, relative_effort DOUBLE,
    perceived_effort DOUBLE, commute BOOLEAN, steps INTEGER, grade_adjusted_distance_m DOUBLE,
    workout_type INTEGER, kudos_count INTEGER, comment_count INTEGER, is_private BOOLEAN,
    is_manual BOOLEAN, last_source VARCHAR NOT NULL
);
COMMENT ON TABLE activities IS 'One row per Strava activity. Missing metrics are NULL. File paths point to raw.files.';
COMMENT ON COLUMN activities.started_at IS 'Absolute start instant. Display timezone depends on the DuckDB session.';
COMMENT ON COLUMN activities.local_start IS 'Local wall clock reported by Strava. Unavailable in the bulk CSV.';
COMMENT ON COLUMN activities.avg_cadence IS 'Strava cadence as reported. Running cadence may count one foot.';
COMMENT ON COLUMN activities.last_source IS 'Source of latest activity metadata. ZIP-only fields survive API updates.';

CREATE TABLE activity_points (
    activity_id BIGINT NOT NULL REFERENCES activity_keys(activity_id),
    point_no INTEGER NOT NULL, recorded_at TIMESTAMPTZ, latitude DOUBLE, longitude DOUBLE,
    altitude_m FLOAT, distance_m DOUBLE, speed_mps FLOAT, hr_bpm FLOAT, cadence FLOAT,
    power_w FLOAT, temp_c FLOAT, grade_pct FLOAT, moving BOOLEAN, source VARCHAR
);
COMMENT ON TABLE activity_points IS 'One sensor sample per (activity_id, point_no), indexed from zero. Sampling can be irregular.';
COMMENT ON COLUMN activity_points.distance_m IS 'Cumulative metres reported by the source. GPS-only files may lack distance.';
CREATE TABLE laps (
    activity_id BIGINT NOT NULL REFERENCES activity_keys(activity_id),
    lap_no INTEGER NOT NULL, started_at TIMESTAMPTZ, elapsed_s DOUBLE, timer_s DOUBLE,
    distance_m DOUBLE, elevation_gain_m DOUBLE, avg_hr_bpm DOUBLE, max_hr_bpm DOUBLE,
    avg_speed_mps DOUBLE, avg_power_w DOUBLE, source VARCHAR
);
COMMENT ON TABLE laps IS 'Device or API lap in source order, numbered from one. API moving time and FIT timer time differ.';
CREATE TABLE route_points (
    file_path VARCHAR, point_no INTEGER, latitude DOUBLE, longitude DOUBLE, altitude_m FLOAT
);
COMMENT ON TABLE route_points IS 'Ordered ZIP route coordinates. Join archive.routes on file_path.';

CREATE TABLE meta.activity_fields (
    column_name VARCHAR PRIMARY KEY, export_label VARCHAR, api_field VARCHAR
);
COMMENT ON TABLE meta.activity_fields IS 'English activity export labels and API keys. See archive.activities for the unmerged typed export.';
COMMENT ON TABLE raw.api IS 'Latest successful JSON response per resource and ID. Streams are wrapped with their activity ID.';
COMMENT ON TABLE raw.csv_rows IS 'One-based row within a dataset excluding the header and blank lines. Cell order matches raw.headers.';
COMMENT ON TABLE meta.issues IS 'Missing or undecodable track files. A metadata-only GPX is valid and listed in track_coverage.';
COMMENT ON TABLE meta.state IS 'One athlete per database. The cursor moves only when all API pages succeed.';
COMMENT ON COLUMN activities.sport_type IS 'Strava sport code where known, otherwise the original export label.';
COMMENT ON COLUMN activities.relative_effort IS 'Strava Relative Effort score. Includes the API suffer_score field.';
COMMENT ON COLUMN activity_points.recorded_at IS 'File timestamp or activity start plus Strava stream offset in seconds.';
COMMENT ON COLUMN activity_points.source IS 'fit, gpx, tcx or api. Sensor processing and resolution vary by source.';
COMMENT ON COLUMN laps.timer_s IS 'FIT timer, TCX TotalTimeSeconds or API moving time. Compare within a source.';
