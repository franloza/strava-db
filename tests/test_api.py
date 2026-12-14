from unittest.mock import patch

from strava_db import api, auth, cli, database, store
from tests.fixtures import TemporaryProject, make_zip

ACTIVITY = {
    "id": 29,
    "name": "Ride",
    "sport_type": "Ride",
    "start_date": "2025-01-06T09:00:00Z",
    "start_date_local": "2025-01-06T10:00:00Z",
    "distance": 4000.5,
    "gear_id": "b21",
}
ATHLETE = {"id": 42, "firstname": "Test", "bikes": [{"id": "b21", "name": "Gravel"}]}


def fake(path, **params):
    if path == "athlete":
        return ATHLETE
    if path == "athlete/activities":
        return {1: [ACTIVITY], 2: [dict(ACTIVITY, id=17, name="Updated", sport_type="Run")]}.get(
            params["page"], []
        )
    if path.endswith("/streams"):
        return {
            "time": {"data": [0, 5]},
            "heartrate": {"data": [122, 123]},
            "latlng": {"data": [[30, 2], [31, 3]]},
        }
    if path.startswith("activities/"):
        return {
            "id": int(path.split("/")[1]),
            "laps": [{"distance": 4000}],
            "segment_efforts": [{"id": 99, "segment": {"id": 54}}],
        }
    return []


class Sync(TemporaryProject):
    def test_sync(self):
        cli.run(self.path)
        with cli.connect(cli.DB) as db, patch.object(api, "get", side_effect=fake) as get:
            api.sync(db)
            self.assertEqual(db.sql("SELECT count(*) FROM activities").fetchone()[0], 2)
            self.assertEqual(db.sql("SELECT count(*) FROM segment_efforts").fetchone()[0], 2)
            self.assertEqual(
                db.sql("SELECT name,file_path FROM activities WHERE activity_id=17").fetchone(),
                ("Updated", "activities/a.gpx"),
            )
            self.assertEqual(
                db.sql("SELECT count(*),count(hr_bpm) FROM activity_points").fetchone(), (4, 3)
            )
            self.assertEqual(
                db.sql("SELECT hour(local_start) FROM activities WHERE activity_id=29").fetchone()[0], 10
            )
            self.assertEqual(db.sql("SELECT count(*) FROM laps").fetchone()[0], 1)
            get.reset_mock()
            api.sync(db)
            self.assertFalse(any(c.args[0].startswith("activities/") for c in get.call_args_list))
            self.assertTrue(db.sql("SELECT synced_at IS NOT NULL FROM meta.state").fetchone()[0])
            self.assertEqual(db.sql("SELECT count(*) FROM activity_points").fetchone()[0], 4)

    def test_resume_and_identity(self):
        cli.run(self.path)
        with cli.connect(cli.DB) as db:
            with patch.object(api, "get", return_value={"id": 7}), self.assertRaises(ValueError):
                api.sync(db)

            def interrupted(path, **params):
                if path == "activities/17":
                    raise RuntimeError("limit")
                return fake(path, **params)

            with patch.object(api, "get", side_effect=interrupted), self.assertRaises(RuntimeError):
                api.sync(db)
            self.assertIsNone(db.sql("SELECT synced_at FROM meta.state").fetchone()[0])
            self.assertEqual(db.sql("SELECT count(*) FROM activities").fetchone()[0], 2)
            with patch.object(api, "get", side_effect=fake):
                api.sync(db)
            self.assertEqual(db.sql("SELECT count(*) FROM activity_points").fetchone()[0], 4)

    def test_changed_streams_replace_atomically(self):
        cli.run(self.path)
        with cli.connect(cli.DB) as db, patch.object(api, "get", side_effect=fake):
            api.sync(db)
            edited = dict(ACTIVITY, name="Hill ride")
            with self.assertRaises(ValueError), database.transaction(db):
                store.activity(
                    db, 42, edited, edited, {"time": {"data": [0]}, "heartrate": {"data": [120, 122]}}
                )
            self.assertEqual(
                db.sql("SELECT name FROM activities WHERE activity_id=29").fetchone()[0], "Ride"
            )
            with database.transaction(db):
                store.activity(db, 42, edited, edited, {"time": {"data": [4]}})
            self.assertEqual(
                db.sql("SELECT count(*) FROM activity_points WHERE activity_id=29").fetchone()[0], 1
            )

    def test_window_boundaries(self):
        now = 1800000000
        self.assertEqual(api.scan_window(now - 14 * 86400, now), (now - 15 * 86400 - 1, now))
        self.assertEqual(api.scan_window(now, now), (now - 86401, now))
        for cursor in (None, now + 1, now - 14 * 86400 - 1):
            with self.subTest(cursor=cursor), self.assertRaises(ValueError):
                api.scan_window(cursor, now)

    def test_expired_cursor_stops_before_oauth(self):
        make_zip(self.path, date="Jan 5, 2020, 1:00:00 PM", exported=(2020, 1, 6, 9, 0, 0))
        cli.run(self.path)
        with patch.object(api, "get") as get, self.assertRaisesRegex(ValueError, "14 days"):
            cli.run(None)
        get.assert_not_called()
        with cli.connect(cli.DB) as db:
            self.assertEqual(
                db.sql("SELECT day(through_at),synced_at FROM meta.state").fetchone(), (6, None)
            )

    def test_collection_refresh_schedule(self):
        cli.run(self.path)
        routes = [{"id": 8, "id_str": "8000000000000000001", "name": "New route"}]

        def server(path, **params):
            if path.endswith("/routes"):
                return routes if params["page"] == 1 else []
            return fake(path, **params)

        with cli.connect(cli.DB) as db, patch.object(api, "get", side_effect=server) as get:
            api.sync(db)
            self.assertEqual(db.sql("SELECT route_id FROM api_routes").fetchone()[0], routes[0]["id_str"])
            first = db.sql("SELECT epoch(collections_at)::BIGINT FROM meta.state").fetchone()[0]
            get.reset_mock()
            routes.clear()
            with patch.object(api.time, "time", return_value=first + api.COLLECTION_TTL - 1):
                api.sync(db)
            self.assertEqual({c.args[0] for c in get.call_args_list}, {"athlete", "athlete/activities"})
            self.assertEqual(db.sql("SELECT count(*) FROM api_routes").fetchone()[0], 1)
            with patch.object(api.time, "time", return_value=first + api.COLLECTION_TTL):
                api.sync(db)
            self.assertEqual(db.sql("SELECT count(*) FROM api_routes").fetchone()[0], 0)
            self.assertEqual(
                db.sql("SELECT epoch(collections_at) FROM meta.state").fetchone()[0],
                first + api.COLLECTION_TTL,
            )

    def test_failed_collection_refresh_preserves_snapshots(self):
        cli.run(self.path)

        def server(path, **params):
            if path == "segments/starred":
                raise RuntimeError("limit")
            return fake(path, **params)

        with cli.connect(cli.DB) as db, patch.object(api, "get", side_effect=server):
            store.save(db, "routes", {"id": 99})
            with self.assertRaises(RuntimeError):
                api.sync(db)
            self.assertEqual(db.sql("SELECT route_id FROM api_routes").fetchone()[0], "99")
            self.assertEqual(
                db.sql("SELECT collections_at,synced_at FROM meta.state").fetchone(), (None, None)
            )

    def test_pre_cache_database_upgrades_without_backfill(self):
        cli.run(self.path)
        with cli.connect(cli.DB) as db, patch.object(api, "get", side_effect=fake):
            db.execute("ALTER TABLE meta.state DROP COLUMN collections_at")
            api.sync(db)
            self.assertTrue(db.sql("SELECT collections_at IS NOT NULL FROM meta.state").fetchone()[0])
            self.assertEqual(db.sql("SELECT count(*) FROM activity_points").fetchone()[0], 4)

    def test_bad_page_does_not_advance_cursor(self):
        cli.run(self.path)
        auth.TOKEN.write_text("{}")

        def server(path, **params):
            if path == "athlete/activities":
                return {}
            return fake(path, **params)

        with cli.connect(cli.DB) as db, patch.object(api, "get", side_effect=server):
            with self.assertRaisesRegex(TypeError, "page response"):
                api.sync(db)
            self.assertEqual(
                db.sql("SELECT collections_at,synced_at FROM meta.state").fetchone(), (None, None)
            )
