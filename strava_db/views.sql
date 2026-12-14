CREATE VIEW activity_weather AS
SELECT activity_id, to_timestamp(weather_epoch) AS observed_at, weather_code, temp_c,
       feels_like_c, dew_point_c, humidity, pressure_hpa, wind_mps, gust_mps, wind_degrees,
       precipitation_intensity, precipitation_probability, precipitation_type,
       to_timestamp(sunrise_epoch) AS sunrise, to_timestamp(sunset_epoch) AS sunset,
       moon_phase, cloud_cover, visibility_m, uv_index, ozone
FROM archive.activities WHERE weather_epoch IS NOT NULL OR temp_c IS NOT NULL;

CREATE VIEW activity_tags AS
SELECT activity_id, unnest(string_split(tags, '|')) AS tag FROM archive.activities;
CREATE VIEW activity_media AS
SELECT DISTINCT activity_id, file_path FROM (
    SELECT activity_id, unnest(string_split(media, '|')) AS file_path FROM archive.activities
) WHERE file_path <> '';

CREATE VIEW messages AS
SELECT m.value->>'id' AS message_id, m.value->>'cid' AS conversation_id,
       m.value->>'text' AS body, coalesce(to_timestamp(try_cast(m.value->>'createdAt' AS DOUBLE) / 1000),
                try_cast(m.value->>'createdAt' AS TIMESTAMPTZ)) AS created_at,
       m.value AS payload
FROM (SELECT decode(content)::JSON AS doc FROM raw.files WHERE path = 'messaging.json') f,
     LATERAL (SELECT unnest(json_extract(f.doc, '$.messages')::JSON[]) AS value) m;

CREATE VIEW segment_efforts AS
SELECT r.id::BIGINT AS activity_id, (e.value->>'id')::BIGINT AS effort_id,
       (e.value->'segment'->>'id')::BIGINT AS segment_id, e.value->>'name' AS name,
       (e.value->>'start_date')::TIMESTAMPTZ AS started_at,
       (e.value->>'elapsed_time')::INTEGER AS elapsed_s,
       (e.value->>'distance')::DOUBLE AS distance_m, e.value AS payload
FROM (SELECT * FROM raw.api WHERE resource = 'detail') r,
     LATERAL (SELECT unnest(json_extract(r.payload, '$.segment_efforts')::JSON[]) AS value) e;

CREATE VIEW api_routes AS
SELECT id AS route_id, payload->>'name' AS name, (payload->>'distance')::DOUBLE AS distance_m,
       (payload->>'elevation_gain')::DOUBLE AS elevation_gain_m,
       payload->'map'->>'summary_polyline' AS polyline, payload
FROM raw.api WHERE resource = 'routes';
CREATE VIEW api_clubs AS
SELECT id::BIGINT AS club_id, payload->>'name' AS name, payload->>'city' AS city, payload
FROM raw.api WHERE resource = 'clubs';
CREATE VIEW api_starred_segments AS
SELECT id::BIGINT AS segment_id, payload->>'name' AS name,
       (payload->>'distance')::DOUBLE AS distance_m, payload
FROM raw.api WHERE resource = 'starred_segments';

CREATE VIEW weekly AS
SELECT date_trunc('week', started_at AT TIME ZONE 'UTC')::DATE AS week_start,
       sport_type, count(*) AS sessions, sum(distance_m)/1000 AS km,
       sum(moving_s)/3600 AS moving_hours, sum(elevation_gain_m) AS climb_m
FROM activities GROUP BY ALL;

CREATE VIEW meta.dictionary AS
SELECT c.schema_name, c.table_name, c.column_index, c.column_name, c.data_type, c.is_nullable,
       CASE
         WHEN c.column_name IN ('latitude','longitude','start_lat','start_lon','end_lat','end_lon') THEN 'degrees'
         WHEN c.column_name IN ('humidity','cloud_cover','precipitation_probability','moon_phase') THEN 'fraction'
         WHEN c.column_name IN ('km','moving_hours') THEN split_part(c.column_name, '_', -1)
         WHEN c.column_name LIKE '%_epoch' THEN 'unix seconds'
         ELSE nullif(regexp_extract(c.column_name, '_(m|s|ms|mps|bpm|pct|w|kg|kcal|hpa|c|degrees)$', 1), '')
       END AS unit, f.export_label,
       CASE WHEN c.schema_name='main' THEN f.api_field END AS api_field, c.comment
FROM duckdb_columns() c
LEFT JOIN meta.activity_fields f ON c.table_name='activities' AND c.column_name=f.column_name
WHERE NOT c.internal AND database_name = current_database() AND schema_name IN ('main','archive','meta','raw');

CREATE VIEW track_coverage AS
SELECT a.activity_id, a.file_path, p.samples, p.gps_samples, p.first_sample, p.last_sample,
       CASE WHEN p.samples > 0 THEN 'recorded'
            WHEN i.reason IS NOT NULL THEN 'error'
            WHEN a.file_path IS NULL THEN 'no_file' ELSE 'empty' END AS status
FROM activities a
LEFT JOIN (
    SELECT activity_id, count(*) AS samples, count(latitude) AS gps_samples,
           min(recorded_at) AS first_sample, max(recorded_at) AS last_sample
    FROM activity_points GROUP BY activity_id
) p USING (activity_id)
LEFT JOIN meta.issues i ON a.file_path = i.path;
