CREATE VIEW archive.settings AS
SELECT dataset, row_no, unnest(labels) AS setting, unnest(cells) AS setting_value
FROM raw.headers JOIN raw.csv_rows USING (dataset)
WHERE dataset IN ('email_preferences', 'partner_opt_outs', 'social_settings', 'visibility_settings');

INSERT INTO athletes BY NAME
SELECT athlete_id, first_name, last_name, sex, bio, weight_kg, city, state, country
FROM archive.profile;

CREATE TEMP VIEW prepared AS
SELECT *, 'zip:' || coalesce(equipment_id, bike_id) AS gear_id
FROM archive.activities;

INSERT INTO gear BY NAME
SELECT gear_id,
       CASE WHEN bool_or(equipment_id IS NOT NULL) THEN 'equipment' ELSE 'bike' END AS kind,
       first(gear_name ORDER BY started_at DESC) FILTER (gear_name IS NOT NULL) AS name
FROM prepared WHERE gear_id IS NOT NULL GROUP BY gear_id;

INSERT INTO activity_keys
SELECT activity_id, athlete_id FROM prepared CROSS JOIN athletes;

INSERT INTO activities BY NAME
SELECT activity_id, athlete_id, started_at, name, sport_type, description, private_note,
       gear_id, file_path, coalesce(elapsed_s, display_elapsed_s) AS elapsed_s, moving_s,
       distance_m, elevation_gain_m, elevation_loss_m, elevation_low_m, elevation_high_m,
       avg_speed_mps, max_speed_mps, avg_hr_bpm, coalesce(max_hr_bpm, display_max_hr_bpm) AS max_hr_bpm,
       avg_cadence, max_cadence, avg_power_w, max_power_w, weighted_power_w, calories_kcal,
       avg_temp_c, coalesce(relative_effort, display_effort) AS relative_effort, perceived_effort,
       coalesce(commute, display_commute) AS commute, steps, grade_adjusted_distance_m,
       workout_type, NOT from_upload AS is_manual, 'zip' AS last_source
FROM prepared CROSS JOIN athletes;
