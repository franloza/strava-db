from pathlib import Path
from zipfile import ZipFile

from strava_db import cli
from tests.fixtures import GPX, TemporaryProject, make_zip


class Import(TemporaryProject):
    def test_import(self):
        cli.run(self.path)
        cli.run(self.path)
        with cli.connect(cli.DB) as db:
            self.assertEqual(
                db.sql("""SELECT distance_m, elapsed_s, hour(started_at),
                gear_id FROM activities""").fetchone(),
                (1302.7, 101, 13, "zip:12"),
            )
            self.assertEqual(
                db.sql("SELECT count(*),sum(hr_bpm),count(altitude_m) FROM activity_points").fetchone(),
                (2, 143, 1),
            )
            self.assertEqual(db.sql("SELECT count(*) FROM activity_tags").fetchone()[0], 2)
            self.assertEqual(
                db.sql("SELECT content FROM raw.files JOIN activity_media ON path=file_path").fetchone()[0],
                b"sample",
            )
            self.assertEqual(db.sql("SELECT year(created_at) FROM messages").fetchone()[0], 2024)
            self.assertEqual(
                db.sql("SELECT cells FROM raw.csv_rows WHERE dataset='extra'").fetchone()[0], ["x"]
            )
        make_zip(self.path, "invalid")
        with self.assertRaises(ValueError):
            cli.run(self.path)

    def test_bad_zip_is_atomic(self):
        make_zip(self.path, "invalid")
        with self.assertRaises(ValueError):
            cli.run(self.path)
        self.assertFalse(cli.DB.exists())

    def test_dictionary_and_spanish(self):
        with ZipFile(self.path, "w") as z:
            z.writestr("profile.csv", "ID de deportista\n42")
            z.writestr(
                "activities.csv",
                "ID de actividad,Fecha de la actividad,Tipo de actividad,"
                "Distancia,Distancia,Nombre del archivo\n"
                '5,"5 sept 2025, 9:02:01",Carrera,"1,22",1220.5,activities/missing.fit',
            )
        cli.run(self.path)
        with cli.connect(cli.DB) as db:
            self.assertEqual(
                db.sql("SELECT sport_type, distance_m, month(started_at) FROM activities").fetchone(),
                ("Run", 1220.5, 9),
            )
            self.assertEqual(db.sql("SELECT status FROM track_coverage").fetchone()[0], "error")
            self.assertEqual(
                db.sql("""SELECT unit, export_label, api_field FROM meta.dictionary
                WHERE schema_name='main' AND table_name='activities' AND column_name='distance_m'""").fetchone(),
                ("m", "Distance", "distance"),
            )

    def test_tcx_and_fit_columns(self):
        import gzip

        import numpy as np

        from strava_db.tracks import batch_insert, decode

        tcx = b"""  <?xml version="1.0"?><TrainingCenterDatabase>
        <Lap StartTime="2025-01-05T13:00:00Z"><TotalTimeSeconds>32</TotalTimeSeconds>
        <Track><Trackpoint><Time>2025-01-05T13:00:01Z</Time><HeartRateBpm><Value>150</Value>
        </HeartRateBpm></Trackpoint></Track></Lap></TrainingCenterDatabase>"""
        _, samples, laps = decode(("a.tcx.gz", gzip.compress(tcx)))
        self.assertEqual(samples["heart_rate"][0], 150)
        self.assertEqual(laps["total_timer_time"][0], 32)
        cli.run(self.path)
        with cli.connect(cli.DB) as db:
            batch_insert(
                db,
                "laps",
                [(17, "fit", {"total_distance": np.array([22.5]), "enhanced_avg_speed": np.array([3.5])})],
            )
            self.assertEqual(
                db.sql("SELECT lap_no, distance_m, avg_speed_mps FROM laps").fetchone(), (1, 22.5, 3.5)
            )

    def test_rebuild_and_backup(self):
        cli.run(self.path)
        make_zip(self.path, title="Updated in ZIP")
        cli.run(self.path)
        with cli.connect(cli.DB) as db:
            self.assertEqual(db.sql("SELECT name FROM activities").fetchone()[0], "Updated in ZIP")
            self.assertEqual(db.sql("SELECT count(*),sum(failures) FROM meta.quality").fetchone(), (14, 0))
        (backup,) = Path.cwd().glob("strava.previous-*.duckdb")
        with cli.connect(backup) as db:
            self.assertEqual(db.sql("SELECT name FROM activities").fetchone()[0], "Run, hills")
        cli.run(self.path)
        self.assertEqual(len(list(Path.cwd().glob("strava.previous-*.duckdb"))), 1)

    def test_reject_unsafe_replacements(self):
        cli.run(self.path)
        for kwargs, error in [
            ({"athlete": 13}, "Different Strava athlete"),
            ({"track": b"<invalid"}, "track_file_error"),
            ({"exported": (2020, 1, 1, 0, 0, 0), "date": "Jan 1, 2019, 2:00:00 PM"}, "predates"),
        ]:
            with self.subTest(error=error):
                make_zip(self.path, **kwargs)
                with self.assertRaisesRegex(ValueError, error):
                    cli.run(self.path)
        with cli.connect(cli.DB) as db:
            self.assertEqual(db.sql("SELECT count(*) FROM activity_points").fetchone()[0], 2)
        self.assertFalse(list(Path.cwd().glob("strava.previous-*.duckdb")))

    def test_quality_detects_sensor_anomalies(self):
        cli.run(self.path)
        with cli.connect(cli.DB) as db:
            db.execute(
                "UPDATE activity_points SET latitude=99, recorded_at=to_timestamp(0) WHERE point_no=1"
            )
            problems = dict(db.sql("SELECT * FROM meta.quality WHERE failures > 0").fetchall())
            self.assertEqual(problems, {"invalid_coordinates": 1, "backwards_time": 1})

    def test_parallel_import_across_batches(self):
        with ZipFile(self.path, "w") as z:
            z.writestr("profile.csv", "Athlete ID\n42")
            rows = ["Activity ID,Activity Date,Activity Type,Filename,Distance,Distance"]
            for i in range(110):
                name = f"activities/{i}.gpx"
                z.writestr(name, GPX if i != 3 else b"<invalid")
                rows.append(f'{i},"Jan 5, 2025, 1:00:00 PM",Run,{name},1,1000')
            z.writestr("activities.csv", "\n".join(rows))
            z.writestr("media/binary", b"\x00\xff\x00")
        cli.run(self.path)
        with cli.connect(cli.DB) as db:
            self.assertEqual(
                db.sql("SELECT count(*),count(DISTINCT activity_id) FROM activity_points").fetchone(),
                (218, 109),
            )
            self.assertEqual(db.sql("SELECT path FROM meta.issues").fetchall(), [("activities/3.gpx",)])
            self.assertEqual(
                db.sql("SELECT content FROM raw.files WHERE path='media/binary'").fetchone()[0],
                b"\x00\xff\x00",
            )

    def test_missing_database_does_not_create_one(self):
        with self.assertRaisesRegex(ValueError, "Import your ZIP first"):
            cli.run(None)
        self.assertFalse(cli.DB.exists())

    def test_reject_duplicate_paths(self):
        with ZipFile(self.path, "a") as z, self.assertWarns(UserWarning):
            z.writestr("profile.csv", "Athlete ID\n10")
        with self.assertRaisesRegex(ValueError, "Duplicate paths"):
            cli.run(self.path)
        self.assertFalse(cli.DB.exists())
