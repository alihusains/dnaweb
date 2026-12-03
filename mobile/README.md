# Mobile database

This directory builds and ships the Gujarati mobile SQLite database
(`database.sqlite`, schema v4). The database keeps the legacy `v2` and
`events` tables for existing app versions and adds a compact Quran layer:
`q_meta`, `q_ayah`, `q_tafsir`, plus a read-only `quran_final` view.

See [QURAN_SCHEMA.md](QURAN_SCHEMA.md) for the schema, query recipes, and
measured sizes.

## Files

| path | purpose |
|---|---|
| `build_quran.py` | build the full database from Noor-e-Quran + the legacy v2.65 database |
| `verify_quran.py` | verify full, base (`--no-tafsir`), and tafsir-only databases |
| `make_base.py` | derive `database-base.sqlite` by dropping `q_tafsir` |
| `export_tafsir.py` | derive `quran_tafsir.sqlite` with one `q_tafsir` table |
| `update_db.py` | refresh `v2` and `events` from the Google Sheets API |
| `database/database.sqlite` | committed full build |
| `database/database.sqlite.sha256` | committed checksum |
| `db_version.json` | mobile database version (2.66) |
| `latest.json` | latest published mobile version |
| `api_responses/` | last fetched Sheets payloads (not committed) |

## Build

The builder needs the Noor-e-Quran v8.8 Lite directory and a legacy v2.65
database that contains `v2`, `events`, and `quran_final`.

```sh
python3 mobile/build_quran.py \
  --legacy /path/to/legacy-v2.65.sqlite \
  --noor "/path/to/Noor-e-Quran v8.8 Lite" \
  --out mobile/database/database.sqlite

python3 mobile/verify_quran.py mobile/database/database.sqlite \
  --legacy /path/to/legacy-v2.65.sqlite

python3 mobile/make_base.py \
  --db mobile/database/database.sqlite \
  --out mobile/database/database-base.sqlite
python3 mobile/verify_quran.py mobile/database/database-base.sqlite --no-tafsir

python3 mobile/export_tafsir.py \
  --db mobile/database/database.sqlite \
  --out mobile/database/quran_tafsir.sqlite
python3 mobile/verify_quran.py mobile/database/quran_tafsir.sqlite --tafsir-only
```

The v2.65 source used for v2.66 is
`migrationscripts/sources/legacy-v2.65-55985f18d246.sqlite` (gitignored).
The builder refuses to write over its input and validates every surah's ayah
count before writing.

## Update v2 and events

```sh
DEPLOYMENT_ID_1=... DEPLOYMENT_ID_2=... python3 mobile/update_db.py
python3 mobile/verify_quran.py mobile/database/database.sqlite
```

`update_db.py` only replaces `v2` and `events`. It leaves `q_meta`,
`q_ayah`, `q_tafsir`, and the `quran_final` view untouched, refuses to run
on a non-v4 database, and swaps the rebuilt file in atomically. `v2` is not
allowed to shrink unless `--allow-shrink` is passed.

## Release

The `.github/workflows/mobile-db.yml` workflow:

1. runs `update_db.py` (if the Sheets secrets are set);
2. verifies the full database;
3. commits `database.sqlite`, `database.sqlite.sha256`, and
   `db_version.json` when content changed;
4. derives and verifies `database-base.sqlite` and `quran_tafsir.sqlite`;
5. publishes a `mobile-vX.Y` release with the full, base, and tafsir
   databases (plus `.zst` and `metadata.json`).

Only the full database is committed. The base, tafsir, and `.zst` files are
release assets.

The combined content pipeline (`.github/workflows/update-content.yml`) reads
`mobile/database/database.sqlite` directly, or a pinned `mobile-vX.Y`
release asset when `gu_tag` is provided.

## Delivery

GitHub release assets are required because jsDelivr cannot serve files over
20 MB. Clients must not hardcode a release tag; read the small pointer first:

```text
https://raw.githubusercontent.com/alihusains/dnaweb/main/mobile/latest.json
```

```json
{
  "latest": "2.66",
  "tag": "mobile-v2.66",
  "updated_at": "03-12-2026 14:23:01 GMT+4"
}
```

Then download the asset for that tag:

```text
https://github.com/alihusains/dnaweb/releases/download/mobile-v2.66/database.sqlite
https://github.com/alihusains/dnaweb/releases/download/mobile-v2.66/database-base.sqlite
https://github.com/alihusains/dnaweb/releases/download/mobile-v2.66/quran_tafsir.sqlite
https://github.com/alihusains/dnaweb/releases/download/mobile-v2.66/metadata.json
```

| client need | asset |
|---|---|
| full Quran including tafsir | `database.sqlite` |
| v2/events plus Quran text, no tafsir | `database-base.sqlite` |
| tafsir only, on demand | `quran_tafsir.sqlite` |

The mobile app currently reads only `v2` and `events`, so it downloads
`database-base.sqlite` and saves it as `database.sqlite`. The base keeps the
`quran_final` view, so it can move to the Quran layer without another
download. Download `metadata.json` to verify the expected size and SHA-256
before swapping a database into place.

Release tags are immutable. Publish the release before updating the app, and
keep `mobile/latest.json` on `main` in sync with the newest tag. `latest` is
always the two-part database version (for example `2.66`); the tag may add a
patch suffix (for example `mobile-v2.66.1`) when the same database version is
republished.
