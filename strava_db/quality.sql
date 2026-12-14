-- Deltas are API minus ZIP. Missing observations stay NULL.
CREATE OR REPLACE VIEW meta.source_comparison AS
SELECT a.activity_id,
       epoch(a.started_at - z.started_at) AS start_delta_s,
       a.distance_m - z.distance_m AS distance_delta_m,
       a.elapsed_s - coalesce(z.elapsed_s, z.display_elapsed_s) AS elapsed_delta_s,
       a.moving_s - z.moving_s AS moving_delta_s,
       a.elevation_gain_m - z.elevation_gain_m AS elevation_delta_m,
       a.avg_hr_bpm - z.avg_hr_bpm AS hr_delta_bpm,
       r.payload->>'gear_id' AS api_gear_id, 'zip:' || coalesce(z.equipment_id, z.bike_id) AS zip_gear_id
FROM activities a JOIN archive.activities z USING (activity_id)
JOIN raw.api r ON r.resource='detail' AND r.id=a.activity_id::VARCHAR
WHERE a.last_source = 'api';

-- Counts describe rows except for duplicate checks, which count excess rows.
CREATE OR REPLACE VIEW meta.quality AS
SELECT 'missing_activity' AS check_name, count(*) AS failures
FROM activity_keys k ANTI JOIN activities a USING (activity_id, athlete_id)
UNION ALL SELECT 'missing_export_activity', count(*)
FROM archive.activities z ANTI JOIN activities a USING (activity_id)
UNION ALL SELECT 'missing_gear', count(*) FROM activities a
ANTI JOIN gear g USING (gear_id) WHERE a.gear_id IS NOT NULL
UNION ALL SELECT 'missing_exercise_parent', count(*)
FROM archive.structured_details ANTI JOIN activities USING (activity_id)
UNION ALL SELECT 'missing_media_file', count(*)
FROM activity_media m ANTI JOIN raw.files f ON m.file_path=f.path
UNION ALL SELECT 'missing_route_parent', count(*)
FROM route_points ANTI JOIN archive.routes USING (file_path)
UNION ALL SELECT 'track_file_error', count(*) FROM meta.issues
UNION ALL SELECT 'invalid_activity_metrics', count(*) FROM activities
WHERE moving_s < 0 OR elapsed_s < 0 OR moving_s > elapsed_s OR distance_m < 0 OR avg_hr_bpm > max_hr_bpm
UNION ALL SELECT 'duplicate_sample', count(*) - count(DISTINCT (activity_id, point_no)) FROM activity_points
UNION ALL SELECT 'duplicate_lap', count(*) - count(DISTINCT (activity_id, lap_no)) FROM laps
UNION ALL SELECT 'duplicate_route_point', count(*) - count(DISTINCT (file_path, point_no)) FROM route_points
UNION ALL SELECT 'invalid_coordinates', count(*) FROM (
    SELECT latitude, longitude FROM activity_points
    UNION ALL SELECT latitude, longitude FROM route_points
) WHERE abs(latitude)>90 OR abs(longitude)>180 OR (latitude IS NULL) <> (longitude IS NULL)
UNION ALL SELECT 'backwards_time', count(*) FROM (
    SELECT recorded_at, lag(recorded_at) OVER (PARTITION BY activity_id ORDER BY point_no) AS previous_at
    FROM activity_points
) WHERE recorded_at < previous_at
UNION ALL SELECT 'incorrect_local_time', count(*)
FROM activities a JOIN raw.api r ON r.resource='detail' AND r.id=a.activity_id::VARCHAR
WHERE epoch(a.local_start - (a.started_at AT TIME ZONE 'UTC')) <> (r.payload->>'utc_offset')::DOUBLE;
