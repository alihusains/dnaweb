# Mobile Quran v4 — context handoff

Last updated: 2026-12-03 (Asia/Dubai)

This file summarizes the mobile Quran database redesign, the dnaweb pipeline changes, the app-side delivery switch, and the remaining release steps.

## Objective

- Redesign the Gujarati mobile Quran SQLite DB for low-end devices using Noor-e-Quran v8.8 Lite.
- Keep `v2` and `events` backward compatible for ~20K existing users.
- Move the mobile DB project into `alihusains/dnaweb` under `mobile/`.
- Reduce the Quran layer to max 2–3 tables (down from 16 `q_*` tables).
- Ship a full DB, a no-tafsir base, and a standalone optional tafsir DB.
- Download DBs from dnaweb GitHub release assets, not jsDelivr (20 MB limit).

## Repositories / branches

| Repo | Branch | State | Notes |
|---|---|---|---|
| `alihusains/dnaweb` | `mobile-quran-v4` | pushed, PR open | PR #1: https://github.com/alihusains/dnaweb/pull/1 (base `main`) |
| `hasanabbassorathiya/duas_and_aamal_app` | `db-dnaweb-release` | local commit only, **not pushed** | Local clone: `/Users/alihusainsorathiya/Documents/projects/duas_and_aamal_app`, commit `8c07478` |

Do **not** push to `main` directly. CODEX reviews changes before merge/push decisions where requested.

## What was built (dnaweb)

### Schema v4

Quran layer tables:

- `q_meta` — 1 row, schema version / metadata blob.
- `q_ayah` — 6,350 rows (6,236 real ayahs + 114 surah-intro rows with `ayah_no=0`).
- `q_tafsir` — 114 rows, one zlib-compressed JSON blob per surah.
- `quran_final` — read-only view, legacy 20-column / 6,236-row shape for old app code.

`q_ayah` stores Arabic scripts once: `arabic_uthmani`, `arabic_indopak`, `arabic_legacy` (exact legacy `quran_final.ayat_ar`), `arabic_search`. Gujarati translation/transliteration are plain columns for cheap legacy-view reads; word/grammar data is compressed in `words`; per-ayah extra content in `content`.

Navigation is supported by surah, juz, ruku, and page. Every real ayah has translation, transliteration, tafsir (via surah blob), word-by-word translation/grammar. Surah intros are exposed as ayah 0.

### Files added/changed in dnaweb

- `mobile/build_quran.py` — v4 builder; includes `arabic_legacy`; refuses to overwrite input; validates ayah counts.
- `mobile/verify_quran.py` — verifies full / base (`--no-tafsir`) / tafsir-only DBs.
- `mobile/make_base.py` — derives `database-base.sqlite` (drops `q_tafsir`).
- `mobile/export_tafsir.py` — derives `quran_tafsir.sqlite`.
- `mobile/update_db.py` — refreshes only `v2` and `events` from Sheets; refuses non-v4 DB; atomic swap; `v2` cannot shrink unless `--allow-shrink`.
- `mobile/QURAN_SCHEMA.md` — schema, compatibility, sizes, query recipes.
- `mobile/README.md` — build/release/delivery instructions.
- `mobile/database/database.sqlite` — committed full v4 DB.
- `mobile/database/database.sqlite.sha256` — checksum (path format fixed for `(cd mobile && shasum -a 256 -c ...)`).
- `mobile/db_version.json` — `{"version":"2.66"}`.
- `mobile/latest.json` — pointer: `latest`, `tag`, `updated_at`. `latest` stays X.YY (numeric app comparison); tag may get patch suffix on republish.
- `.github/workflows/mobile-db.yml` — build/verify/commit/release workflow.
- `.github/workflows/update-content.yml` — combined pipeline updated for local mobile DB / pinned `mobile-v*` release.
- `migrationscripts/dp-dna-combined.py` — resolves Gujarati source from committed mobile DB by default; `gu_tag` pins release.
- `docs/content-updates.md`, `README.md` — updated.

Not committed / ignored as intended: `mobile/database/database-base.sqlite`, `quran_tafsir.sqlite`, `.zst`, `mobile/dist/`, `mobile/api_responses/`, `mobile/__pycache__`, `migrationscripts/sources/legacy-v2.65-55985f18d246.sqlite`.

## Sizes / checksums (v2.66)

| file | size | sha256 | zstd -19 |
|---|---:|---|---:|
| `database.sqlite` (full) | 39,645,184 | `e62d4818411054ea1fd7557b9a5d07cfa2172747dc4f42d5372ed7950a23f139` | 14,270,535 |
| `database-base.sqlite` (no tafsir) | 31,727,616 | `fbd04349355827383d867f81a916ced9d4942b7b079d5b0b5d06db986515367a` | 6,425,086 |
| `quran_tafsir.sqlite` (tafsir only) | 7,921,664 | `4ea155c8912ca049beb6d761ff29177fa199582a4d062c6c61c6782485c1f3ea` | 7,836,851 |

dbstat highlights: `q_ayah` 15.802 MB, `v2` 15.135 MB, `q_tafsir` 7.918 MB, `q_meta` 0.156 MB, indexes 0.590 MB, `events` 0.033 MB.

## Verification results

- `python3 mobile/verify_quran.py mobile/database/database.sqlite --legacy migrationscripts/sources/legacy-v2.65-55985f18d246.sqlite` — **pass**.
- Base verify (`--no-tafsir`) — **pass**. Tafsir-only verify (`--tafsir-only`) — **pass**.
- Compatibility: `v2` and `events` byte-identical to v2.65. `quran_final` same 20 columns / 6,236 rows.
- Intentional `quran_final` diffs only: `transliteration` 6,236, `sura_name_guj` 117, `ayat_guj` 28. `ayat_ar` **0 diffs** (stored in `arabic_legacy`).
- Combined build (`dp-dna-combined.py`) against v4 DB: **13/13 checks pass**. `quran.arabic` identical to previous CMS output; translation/transliteration improvements as intended.

## How to check the DB locally

```bash
cd /Users/alihusainsorathiya/Documents/projects/hasandnaweb/dnaweb

# checksum + integrity
(cd mobile && shasum -a 256 -c database/database.sqlite.sha256)
sqlite3 mobile/database/database.sqlite "PRAGMA integrity_check;"

# schema/counts
sqlite3 mobile/database/database.sqlite   "SELECT type,name FROM sqlite_master WHERE type IN ('table','view') ORDER BY type,name;"
sqlite3 mobile/database/database.sqlite   "SELECT 'q_ayah',count(*) FROM q_ayah
   UNION ALL SELECT 'q_tafsir',count(*) FROM q_tafsir
   UNION ALL SELECT 'quran_final',count(*) FROM quran_final
   UNION ALL SELECT 'v2',count(*) FROM v2
   UNION ALL SELECT 'events',count(*) FROM events;"

# sample ayah
sqlite3 -header -column mobile/database/database.sqlite   "SELECT surah_id,ayah_no,arabic_uthmani,translation_gu,transliteration_gu,juz,page
   FROM q_ayah WHERE surah_id=2 AND ayah_no=255;"

# legacy compatibility view
sqlite3 -header -column mobile/database/database.sqlite   "SELECT id,sura_id,ayat_no,ayat_ar,ayat_guj FROM quran_final WHERE id='262';"

# full verifier (needs gitignored legacy source)
python3 mobile/verify_quran.py mobile/database/database.sqlite   --legacy migrationscripts/sources/legacy-v2.65-55985f18d246.sqlite
```

GUI: `brew install --cask db-browser-for-sqlite` then open `mobile/database/database.sqlite`. `q_tafsir.data` and `q_ayah.words` are zlib-compressed JSON.

## App-side change (duas_and_aamal_app, local only)

Repo: `hasanabbassorathiya/duas_and_aamal_app` (private)  
Local clone: `/Users/alihusainsorathiya/Documents/projects/duas_and_aamal_app`  
Branch: `db-dnaweb-release`  
Commit: `8c07478 feat(db): download the mobile database from dnaweb releases` — **not pushed**.

Changes:

- `lib/controllers/db/mobile_database_release.dart` — parses `mobile/latest.json` (`latest` or legacy `version`, validates `tag`), builds release asset URLs.
- `lib/controllers/db/db_controller.dart` — switched from jsDelivr `alihusains/dnaaa@main/database/database.sqlite` to dnaweb release asset named by `latest.json`; downloads `database-base.sqlite` (app currently only reads `v2`/events); writes to `.download`, checks content length, runs `PRAGMA integrity_check` + required table check, closes DB handle, atomic swap with `.previous` backup, reopens DB, stores version only after successful swap.
- `lib/controllers/background_calls.dart` — uses the new download flow / no forced reopen before download; removed unused sqflite import.
- `test/mobile_database_release_test.dart` — 4 passing tests for pointer parsing/tag/asset URL.

Verification:

- `flutter analyze` on changed files: 8 pre-existing infos, no new errors/warnings from the change.
- `flutter test test/mobile_database_release_test.dart`: 4/4 pass.

**Pre-existing build drift** (not caused by DB change): running on current Flutter 3.41.9 required temporary upgrades (Kotlin 2.3.10, AGP 8.9.2, Gradle 8.11.1, compileSdk 36, `flex_color_scheme` 8.4.0, `html` 0.15.6 pin, NDK 28). I reverted those temporary build-modernization edits after the smoke run; the DB commit remains clean.

App smoke run: built and launched on Android emulator `Pixel_7a`; MainActivity foreground. Log showed `Error fetching remote DB version: Exception: Failed to fetch remote DB version` — expected until `mobile/latest.json` is on `main` and `mobile-v2.66` release assets exist.

## Release / rollout steps remaining

1. **CODEX review + merge PR #1** in `alihusains/dnaweb`. `mobile-db.yml` is on the PR branch, not `main`, so it cannot be dispatched before merge.
2. **Publish mobile release** (after merge, no `DB_PASSWORD` needed):
   ```bash
   gh workflow run mobile-db.yml -R alihusains/dnaweb --ref main \
     -f skip_update=true -f force=true -f create_release=true
   ```
   This publishes `mobile-v2.66` with full/base/tafsir sqlite + `.zst` + `metadata.json`, and updates `mobile/latest.json`.
3. **Set `DB_PASSWORD`** in `alihusains/dnaweb` secrets (hidden prompt, never paste in chat):
   ```bash
   gh secret set DB_PASSWORD -R alihusains/dnaweb
   ```
4. **Publish combined/encrypted content lane** (after secret is set):
   ```bash
   gh workflow run update-content.yml -R alihusains/dnaweb --ref main \
     -f lane=gu -f gu_tag=mobile-v2.66 -f force=true \
     -f publish_turso=true -f create_release=true
   ```
5. **Push/review app branch** `db-dnaweb-release` in `duas_and_aamal_app`, then release app update. The app should read `mobile/latest.json` from `main`, then download the release asset for that tag and verify size/SHA before swap.
6. **Rollout caution**: do not point old app versions at the 39.65 MB full DB over jsDelivr. Use release assets; app currently downloads `database-base.sqlite` (31.73 MB) and stores it as `database.sqlite`.

## Known constraints / gotchas

- jsDelivr cannot serve files > 20 MB; release assets are required.
- `mobile-db.yml` must be on `main` before `workflow_dispatch`.
- The app currently reads only `v2` and `events` from SQLite; Quran screen still uses `assets/json/gujarati_quran.json` until migrated.
- `database-base.sqlite` intentionally keeps the `quran_final` view but omits `q_tafsir`.
- `arabic_legacy` preserves exact legacy `quran_final.ayat_ar`; new app should prefer `arabic_uthmani`/`arabic_indopak`.
- Pushing to `alihusains/dnaweb` may require `gh auth switch --user alihusains` (then switch back).
- Do not touch untracked `companion.md`, `dna_en.sqlite`, or `.DS_Store` in dnaweb.
