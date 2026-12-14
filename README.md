# strava-db

Your activity history in one local DuckDB file. Import a Strava export, query it offline and sync new workouts when you want.

## Import

1. Request a [bulk export](https://support.strava.com/en-us/articles/15401919-how-do-i-export-my-strava-data) under **Settings → My Account → Download your account**. Keep the ZIP intact.
2. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and run this in the directory where you want your database. Replace the example path with yours.

```sh
uvx --from git+https://github.com/franloza/strava-db@v0.1.0 strava-db ~/Downloads/export_12345678.zip
```

Already cloned the repo? Run `uv run strava-db ~/Downloads/export_12345678.zip` instead. Neither command needs API credentials.

**Keep `strava.duckdb` private.** It contains the original files, including GPS coordinates, photos, messages and account data. The database and its backups are unencrypted.

## Query

Open `strava.duckdb` in a DuckDB client and try this query.

```sql
SELECT sport_type, count(*) AS sessions, round(sum(distance_m) / 1000, 1) AS km
FROM activities
GROUP BY sport_type
ORDER BY km DESC;
```

| Explore | Tables and views |
| --- | --- |
| Workouts | `activities`, `weekly`, `gear` |
| GPS and sensors | `activity_points`, `laps`, `track_coverage` |
| Original data | `archive.*`, `raw.files`, `raw.csv_rows`, `raw.api` |
| Types, sync status and checks | `meta.dictionary`, `meta.state`, `meta.quality` |

## Sync (optional)

1. [Register your own Strava app](https://www.strava.com/settings/api) with `localhost` as the authorization callback domain.
2. Save your client ID and secret in a private `.env` next to the database. Use [the example](.env.example) as a template.
3. Close other database clients and run the same command without the ZIP. Authorize read access in your browser on first use.

```sh
uvx --from git+https://github.com/franloza/strava-db@v0.1.0 strava-db
```

From a clone, run `uv run strava-db`. Keep `.env` and `.strava-token.json` out of Git.

Sync covers gaps of up to **14 days** with a 24-hour overlap. Older edits, late uploads and deletions can be missed. For a full refresh, import a new ZIP. The previous database is backed up automatically.

[Database architecture](docs/model.md#database-architecture) · [Sync details](docs/model.md#sync-and-recovery) · [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE)

Compatible with Strava. Independent project, unaffiliated with Strava.
