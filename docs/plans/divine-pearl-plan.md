# Divine Pearl — External SQLite Import Feature (Plan)

**Status:** Approved for implementation · **Area:** DB Sharing / Databases · **Access:** Admin-only

## Goal
Let admins upload an external SQLite file, visually map its columns onto the CMS schema,
preview + validate the transformation, then batch-import into Turso with an automatic
backup snapshot and 1-click per-batch rollback.

## Language Strategy — "seamlessly better" (locked)

Our CMS is Gujarati-first; `ur` / `ro` / `az` language rows already exist but their trees
are **empty** (1 root category, 0 items each). Divine Pearls holds exactly those languages:

| Divine Pearls column | Fill rate | Lands in our DB |
|---|---|---|
| `arabic` | 45,101 / 53,953 | `item_translations.arabic` (all langs) |
| `ur_translation` | 27,855 | `item_translations.translation` of the **ur** tree |
| `ro_translation` | 27,946 | `item_translations.translation` of the **ro** tree |
| `az_translation` | 15,877 | `item_translations.translation` of the **az** tree |
| `translation` (English) | 32,793 | `item_translations.english` |
| `transliteration` | 18,974 | `item_translations.transliteration` |
| `name` / `ur_name` / `ro_name` / `az_name` | 1,668 / 1,208 / 1,208 / 908 | `categories.english_name` / `lang_name` per tree |
| `onlineMp3` | 377 | `categories.audio_url` |

Flow: pick target language (from our `languages` table) → import `Category` once per
language (code→id map persisted) → import `Item` rows against that map. Gujarati content
is never touched; empty trees get filled. Per-language columns (`ur_*`) auto-map to the
generic fields when the matching target language is selected.

## Files Changed

| File | Change |
|---|---|
| `divine-pearl.js` | **NEW** — self-contained module exporting `createDivinePearl(deps)`: file parser (sql.js), auto-mapper, validation engine, chunked import engine, backup snapshot, rollback registry. |
| `app.js` | Import module; instantiate `pearl` in `setup()`; add `divine-pearl` branch to `syncRoute()`; expose `pearl` in the return object. (3 small edits) |
| `index.html` | Add "Divine Pearl" nav button (desktop + mobile, admin-only); add the full view section matching the existing indigo/white-card design system. |

## Architecture Decisions

1. **Separate module, not inline in app.js** — app.js is already ~1,900 lines; a reviewable
   isolated module keeps the CODEX diff small. Wired in via dependency injection
   (`dbExecute`, `dbBatch`, `initSqlWasm`, `downloadFile`, `error`, `isLoading`, `currentUser`).
2. **Parsing reuses sql.js 1.10.3** already loaded via CDN and wrapped by `initSqlWasm()` —
   no new dependencies. Upload → `new SQL.Database(Uint8Array)` → introspect
   `sqlite_master`, `COUNT(*)`, `SELECT * LIMIT 3` for samples.
3. **Target tables:** `categories` (Category ID, Parent ID, Seq, Name Gujarati → `lang_name`,
   Name English → `english_name`, Audio URL, Video URL, Language Code, Is Last Level) and
   `item_translations` (Category ID, Seq, Arabic, Transliteration, Translation, English,
   Language Title, Visible). Covers all 9 fields from the spec.
4. **Auto-mapping:** normalized name matching (lowercase, strip non-alphanumerics) against a
   synonym dictionary per target field (e.g. `guj_name` → `lang_name`), exact > substring,
   one source column per target. User can override or set "— Ignore —" per column.
5. **Validation (pre-import):**
   - required field unmapped or empty (`english_name` for categories, `category_id` for items)
   - corrupt Unicode: U+FFFD → error; mojibake pattern (`Ã`/`Â` + continuation byte) → warn
   - script checks: Gujarati field without `\u0A80–\u0AFF`, Arabic without `\u0600–\u06FF` → warn
   - duplicate `(category_id, sequence)` inside the import set AND against existing DB rows
   - explicit-ID collisions when the `id` column is mapped
6. **Backup snapshot:** before any insert, the entire target table is exported to a local
   sql.js database and auto-downloaded as `divine_pearl_backup_<table>_<batchId>.sqlite`.
7. **Rollback registry (new Turso tables):**
   ```sql
   divine_pearl_imports      (batch_id UNIQUE, source_file, source_table, target_table,
                              mapping_json, row_count, backed_up_rows, status, created_by, created_at)
   divine_pearl_import_rows  (batch_id, target_table, inserted_id)
   ```
   Each chunk's inserted IDs (explicit or `lastInsertRowid`) are recorded. Rollback =
   `DELETE ... WHERE id IN (recorded ids)` + mark batch `rolled_back`. Idempotent-safe.
8. **Batch execution:** 100-row chunks via existing `dbBatch()` (transactional per chunk),
   live progress bar reusing the export-progress UI pattern.

## UI Flow
Upload card → table picker + target selector → mapping grid (source col + sample values →
target field select) → live preview of first 5 transformed rows → validation report
(errors block import, warnings don't) → Import button with progress → Import History table
with status badges + "Rollback" button per completed batch.

## Real-World Source Schema (Divine Pearls app DB — analyzed via sqlite3 CLI)

Sample: `AppDb_decrypted.sqlite` (93 MB, SQLCipher-decrypted APK database).

- **`Category`** (1,684 rows, depth ≤ 4): hierarchy via **TEXT codes** — `code` (`maf_every`)
  + `parentCode`, NOT integer ids. Columns: `name` (English), `description`, `isTrans`,
  per-language `ur_/ro_/az_/ar_` name+description+isTrans, `localMp3`, `onlineMp3`.
- **`Item`** (53,953 rows): `categoryCode` (TEXT) → Category.code. Columns: `content`
  (main-language text), `arabic`, `translation` (**13,580 rows contain `<font>` HTML**),
  `transliteration`, `isVisible`, per-language variants, `quoteId`.
- **71 orphan items** reference category codes that don't exist.
- `Language` (en/ur/ro/az), FTS shadow tables (`items_fts*`) must be skipped by the parser.
- No Gujarati in this variant — script checks must be **warnings, not errors**.

## Design Consequences (locked in)

1. **Code-reference resolution is first-class:** categories target gets a virtual `code`
   field (key column) plus `parent_code` (ref) and `parent_id` (direct). Items target gets
   `category_code` (ref) and `category_id` (direct).
2. **Two-phase import:** Category table first → engine builds `source_code → new_id` map,
   persisted in `divine_pearl_code_map`. Item import resolves `categoryCode` against it.
   Orphans are skipped + counted in the report.
3. **Topological ordering** of categories (parents before children, cycle detection).
4. **Explicit ID assignment:** `MAX(id)+1` base when `id` unmapped (batchable, rollback-friendly,
   no 53k round-trips for lastInsertRowid); collision check when `id` is mapped.
5. **Auto-sequence** per parent/category in source row order when `sequence` unmapped.
6. **Validation adds:** HTML-tag warning, orphan-code warning, code-map-missing error for items.
7. **Scale:** 53,953 rows → 100-row `dbBatch` chunks (~540 batches) with live progress.

## Testing Checklist
- [ ] Upload `AppDb_decrypted.sqlite` → Category (1,684) & Item (53,953) parse; FTS tables skipped
- [ ] Auto-map matches obvious columns; manual override + ignore work
- [ ] Preview shows 5 transformed rows with correct type coercion
- [ ] Validation flags: empty required, U+FFFD, duplicate sequences
- [ ] Import runs with progress; backup file downloads; registry rows written
- [ ] Rollback removes exactly the imported rows; batch marked `rolled_back`
- [ ] Non-admin users never see the nav button or view
