# Quran layer (schema v4)

The mobile database keeps the legacy `v2` and `events` tables unchanged and
replaces the old `quran_final` table with **three Quran tables** plus a
read-only compatibility view:

| object | rows | purpose |
|---|---:|---|
| `q_meta` | 1 | schema version, tafsir flag, grammar dictionaries, juz audio |
| `q_ayah` | 6,350 | one row per ayah + 114 surah intro rows (`ayah_no = 0`) |
| `q_tafsir` | 114 | one zlib-compressed tafsir blob per surah |
| `quran_final` | 6,236 | view with the legacy 20 columns |

Arabic scripts and navigation metadata live once on `q_ayah`: Uthmani,
IndoPak, and the exact legacy `quran_final.ayat_ar` script used by the
compatibility view. Gujarati text is in plain columns so the legacy view stays
cheap. Future languages can be added to `q_ayah.content` without duplicating
Arabic, grammar, or navigation data.

## Why this shape

| concern | legacy `quran_final` | schema v4 |
|---|---|---|
| storage | 6,236 rows x 20 TEXT columns, no indexes | 3 compact tables, integer keys, indexes |
| Arabic | one script per ayah | Uthmani + IndoPak + legacy, stored once per script |
| Gujarati | one column per ayah | plain columns on `q_ayah` |
| transliteration | corrupt mojibake | Gujarati-script text from Noor |
| tafsir / hadith | not in the mobile DB | 25,272 entries, one blob per surah |
| word-by-word | not in the mobile DB | 87,123 words, 151,793 grammar segments |
| surah intro | no contract | every surah has an `ayah_no = 0` row |
| navigation | no indexes | surah, juz, ruku, page indexes |
| backward compat | - | `quran_final` view, same 20 columns |

The Quran layer is 24.5 MB of the 39.6 MB database. The legacy `v2` table is
15.1 MB and is copied byte-for-byte.

## `q_meta`

One row only:

```sql
CREATE TABLE q_meta (
    id             INTEGER PRIMARY KEY CHECK (id = 1),
    schema_version INTEGER NOT NULL,
    has_tafsir     INTEGER NOT NULL,
    data           TEXT NOT NULL
);
```

`data` is a compact JSON object:

```json
{
  "schema": 4,
  "built_from": "Noor-e-Quran v8.8 Lite",
  "legacy_sha256": "...",
  "quran_source_sha256": "...",
  "flags": "t:0-5,k:6-7,c:8-13,g:14-18,b:19-23,a:24-25,sp:26-27,pc:28-29,m:30-31,v:32",
  "langs": ["gu"],
  "primary_lang": "gu",
  "word_langs": ["gu"],
  "content_langs": [],
  "words_layout": ["part", "arabic", "gloss", "segments"],
  "segment_layout": ["form", "flags", "root", "lemma", "masdar"],
  "code": { "t": {"1": "..."}, "ms": {"1": "..."} },
  "root": { "1": "..." },
  "lemma": { "1": "..." },
  "juz_audio": { "1": {"1": "...", "2": "..."} },
  "tafsir_surahs": 114,
  "tafsir_ayahs": 4770,
  "tafsir_entries": 25272
}
```

- `code` has 319 labels: `t` (POS), `k` (kind), `c` (case), `g`
  (gender/number), `b` (verb form), `a` (aspect), `sp`, `pc`
  (active/passive), `m` (mood), `v` (voice), and `ms` (masdar).
- `root` has 1,642 entries and `lemma` has 4,817.
- `juz_audio` has 30 entries, each with the two legacy audio URLs.
- The base database removes `tafsir_surahs`, `tafsir_ayahs`, and
  `tafsir_entries`, and sets `has_tafsir = 0`.

## `q_ayah`

```sql
CREATE TABLE q_ayah (
    id                  INTEGER PRIMARY KEY,
    surah_id            INTEGER NOT NULL,
    ayah_no             INTEGER NOT NULL,  -- 0 = surah intro
    legacy_id           INTEGER,           -- 1..6236, real ayahs only
    juz                 INTEGER,
    ruku                INTEGER,
    page                INTEGER,
    sajda               INTEGER NOT NULL DEFAULT 0,
    arabic_uthmani      TEXT,
    arabic_indopak      TEXT,
    arabic_legacy       TEXT,              -- exact legacy quran_final.ayat_ar
    arabic_search       TEXT,
    translation_gu      TEXT,
    transliteration_gu  TEXT,
    note_gu             TEXT,
    words               BLOB,              -- zlib(JSON)
    content             TEXT,              -- future languages, JSON
    surah_name_ar       TEXT,              -- intro rows only
    surah_name_en       TEXT,
    surah_name_gu       TEXT,
    ayah_count          INTEGER,
    revelation          TEXT,              -- Makki / Madani
    juz_first           INTEGER,
    juz_last            INTEGER,
    page_first          INTEGER,
    page_last           INTEGER,
    audio_url           TEXT
);
```

- **Real ayahs** have `ayah_no >= 1`, a `legacy_id`, navigation metadata,
  three Arabic scripts, Gujarati text, and a `words` blob.
- **Intro rows** have `ayah_no = 0`, `legacy_id = NULL`, no Arabic or words,
  and the surah metadata columns filled in. `translation_gu` holds the surah
  introduction, so the UI can render it as "ayah 0".
- `note_gu` is the legacy `ayat_notes` value (247 ayahs).
- `arabic_search` is the diacritic-stripped Arabic used by the legacy view.

### Indexes

| index | columns | use |
|---|---|---|
| `q_ayah_surah` | unique `(surah_id, ayah_no)` | surah screen, intro join |
| `q_ayah_juz` | `(juz, surah_id, ayah_no)` partial | juz navigation |
| `q_ayah_ruku` | `(ruku, surah_id, ayah_no)` partial | ruku navigation |
| `q_ayah_page` | `(page, surah_id, ayah_no)` partial | page navigation |
| `q_ayah_legacy` | unique `(legacy_id)` partial | legacy id lookups |
| `q_ayah_legacy_text` | `CAST(legacy_id AS TEXT)` | `quran_final WHERE id = '...'` |
| `q_ayah_surah_text` | `CAST(surah_id AS TEXT), CAST(ayah_no AS TEXT)` | `quran_final WHERE sura_id = ...` |

The two text-cast indexes exist because the legacy view exposes TEXT columns.
Without them SQLite would scan `q_ayah` for legacy queries.

### `words` JSON

Each ayah's words are zlib-compressed JSON:

```json
[
  [part, "arabic", ["gloss_gu"], [["form", flags, root_id, lemma_id, masdar_id]]],
  [0,    "بِسۡمِ",  ["બિસ્મિ"],   [["بِ", 3, 12, 44, null]]]
]
```

- `part`: `0 = all`, `1 = pre`, `2 = rest` (Noor `p`).
- `gloss`: `[]` or one Gujarati string.
- `root_id` -> `q_meta.data.root`; `lemma_id` -> `q_meta.data.lemma`;
  `masdar_id` -> `q_meta.data.code.ms`. `null` means absent.
- `flags` packs the grammar codes below. `0` means NULL.

### `flags` bit layout

| field | shift | mask |
|---|---|---|
| `t` | 0 | `0x3f` |
| `k` | 6 | `0x3` |
| `c` | 8 | `0x3f` |
| `g` | 14 | `0x1f` |
| `b` | 19 | `0x1f` |
| `a` | 24 | `0x3` |
| `sp` | 26 | `0x3` |
| `pc` | 28 | `0x3` |
| `m` | 30 | `0x3` |
| `v` | 32 | `0x1` |

`code = (flags >> shift) & mask`, then `q_meta.data.code[field][str(code)]`.

### `content` JSON (future languages)

Gujarati stays in the plain columns because the compatibility view reads it.
Additional languages go into `content`, keyed by language code:

```json
{
  "en": {"t": "translation", "tl": "transliteration", "n": "note",
         "w": ["word gloss 1", "word gloss 2"]},
  "ur": {"t": "...", "tl": "...", "n": "...", "w": ["..."]}
}
```

`w` is aligned with the `words` array. Adding a language does not touch the
Arabic text, grammar, or navigation metadata. Update `q_meta.data.content_langs`
when a language is populated. The current mobile build is Gujarati-only.

## `q_tafsir`

```sql
CREATE TABLE q_tafsir (
    surah_id INTEGER PRIMARY KEY,
    data     BLOB NOT NULL
);
```

`data` is zlib-compressed JSON keyed by ayah number:

```json
{
  "255": {
    "S": ["section", "..."],
    "N": ["narrator", "..."],
    "R": ["reference", "..."],
    "O": ["other reference", "..."],
    "s": [0, 0, 1],
    "n": [0, 0, 0],
    "r": [0, 1],
    "o": [-1, 0],
    "u": [1, 2, 3],
    "t": ["...", "..."]
  }
}
```

- `S/N/R/O` are distinct section, narrator, reference, and other-reference
  strings.
- `s/n/r/o` are indexes into those arrays, `-1` = NULL.
- `u` is `num_in_section` (0 = NULL).
- `t` is the Gujarati hadith/tafsir text.
- Entries are in display order; the arrays preserve it.

There are 114 surah blobs, 4,770 ayah payloads, and 25,272 entries. The average
blob is 67 KB; Surah 2 is the largest at 738 KB. Decode time is ~1 ms average,
~12 ms for Surah 2 on the reference machine.

## Compatibility view

`quran_final` is a view, not a table. It returns the same 20 columns, in the
same order, with TEXT types, and 6,236 rows. It excludes intro rows.

```sql
CREATE VIEW quran_final AS
WITH juz_audio(juz, legacy_id, a1, a2) AS (
    VALUES (1, 1, '...', '...'), ...
)
SELECT
    CAST(a.legacy_id AS TEXT)        AS id,
    CAST(a.surah_id AS TEXT)         AS sura_id,
    CAST(a.ayah_no AS TEXT)          AS ayat_no,
    a.arabic_legacy                  AS ayat_ar,
    a.translation_gu                 AS ayat_guj,
    a.transliteration_gu             AS transliteration,
    CAST(COALESCE(a.note_gu, '') AS TEXT) AS ayat_notes,
    a.arabic_search                  AS ayat_search,
    s.surah_name_gu                  AS sura_name_guj,
    s.surah_name_ar                  AS sura_name_ar,
    CAST(a.sajda AS TEXT)            AS ayat_sajda,
    CAST(a.juz AS TEXT)              AS juz_no,
    CAST(a.ruku AS TEXT)             AS ruku_no,
    CAST(a.page AS TEXT)             AS page_no,
    s.revelation                     AS sura_type,
    CAST(s.ayah_count AS TEXT)       AS sura_ayat,
    CASE WHEN a.ayah_no = 1 THEN COALESCE(s.audio_url, '') ELSE '' END AS surawise_audio,
    CAST('' AS TEXT)                 AS video,
    COALESCE(j.a1, '')               AS juz_audio_1,
    COALESCE(j.a2, '')               AS juz_audio_2
FROM q_ayah a
JOIN q_ayah s ON s.surah_id = a.surah_id AND s.ayah_no = 0
LEFT JOIN juz_audio j ON j.legacy_id = a.legacy_id
WHERE a.ayah_no > 0;
```

The juz audio CTE joins on the first `legacy_id` of each juz, so the view
returns the same empty/non-empty pattern as the legacy table: audio on the
first ayah of the juz, `''` elsewhere. `surawise_audio` is only on ayah 1.
This avoids the v3 behaviour of repeating audio URLs on every ayah.

## Query recipes

```sql
-- Surah screen (includes the intro as ayah 0)
SELECT * FROM q_ayah WHERE surah_id = ? ORDER BY ayah_no;

-- Juz / ruku / page
SELECT * FROM q_ayah WHERE juz = ?  ORDER BY surah_id, ayah_no;
SELECT * FROM q_ayah WHERE ruku = ? ORDER BY surah_id, ayah_no;
SELECT * FROM q_ayah WHERE page = ? ORDER BY surah_id, ayah_no;

-- Single ayah
SELECT * FROM q_ayah WHERE surah_id = ? AND ayah_no = ?;

-- Tafsir for one surah
SELECT data FROM q_tafsir WHERE surah_id = ?;

-- Dictionaries, audio, flags
SELECT data FROM q_meta WHERE id = 1;
```

Dart decoders:

```dart
// words
final wordsJson = jsonDecode(utf8.decode(zlib.decode(row['words'] as List<int>)));
// wordsJson[i] = [part, arabic, glosses, segments]

// tafsir
final payloads = jsonDecode(utf8.decode(zlib.decode(blob as List<int>)));
final ayah = payloads[ayahNo.toString()] as Map<String, dynamic>;
```

## Packaging variants

| file | tafsir | size | zstd -19 |
|---|---|---:|---:|
| `database.sqlite` | included | 39.65 MB | 14.27 MB |
| `database-base.sqlite` | omitted | 31.73 MB | 6.43 MB |
| `quran_tafsir.sqlite` | standalone | 7.92 MB | 7.84 MB |

The base is derived, not rebuilt:

```sh
python3 mobile/make_base.py \
  --db mobile/database/database.sqlite \
  --out mobile/database/database-base.sqlite

python3 mobile/verify_quran.py mobile/database/database-base.sqlite --no-tafsir
```

It copies the full database, drops `q_tafsir`, removes the tafsir counts from
`q_meta.data`, sets `has_tafsir = 0`, and vacuums. Everything else is
identical: `v2`, `events`, `q_ayah`, `q_meta`, and `quran_final`.

Only `database.sqlite` and its `.sha256` are committed. The base, standalone
tafsir, and `.zst` files are generated in CI and attached to the release, so
the repository does not grow by another copy of the database.

## Standalone tafsir database

```sh
python3 mobile/export_tafsir.py \
  --db mobile/database/database.sqlite \
  --out mobile/database/quran_tafsir.sqlite
```

It contains exactly one table, `q_tafsir(surah_id, data)`, with the same 114
blobs as the full database and `PRAGMA user_version = 4`. Attach it with:

```sql
ATTACH 'quran_tafsir.sqlite' AS tafsir;
SELECT data FROM tafsir.q_tafsir WHERE surah_id = ?;
```

The blobs are already zlib-compressed, so zstd barely shrinks the file. A
base + tafsir download is about the same total as the full database, but the
tafsir is optional and can be fetched only when the user opens it.

## Build and verify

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

The builder validates every surah's ayah count before writing, copies `v2`
and `events` verbatim, and refuses to use the same path for `--legacy` and
`--out`. The verifier checks the table set, schema version, counts, every
word and segment, every tafsir payload, the 20-column view, and integrity. With
`--legacy` it also checks that `v2`/`events` are byte-identical and that
only the documented view columns differ.

## Pipeline integration

`mobile/update_db.py` refreshes only `v2` and `events` from the Google
Sheets API. It never drops or rewrites the Quran layer. It:

- refuses to run if `q_meta.schema_version` is not 4;
- skips the rebuild when a fetch fails, returns invalid JSON, or returns an
  empty payload;
- refuses to shrink `v2` unless `--allow-shrink` is passed;
- rebuilds in a temporary copy and swaps it in atomically.

The workflow `.github/workflows/mobile-db.yml` runs the update, verifies the
full database, commits `database.sqlite`, `database.sqlite.sha256`, and
`db_version.json` when content changed, then derives and verifies the base
and tafsir databases and publishes a `mobile-vX.Y` release. The combined
content pipeline reads the committed `mobile/database/database.sqlite` (or a
pinned `mobile-vX.Y` release asset).

## Client delivery

The database is larger than jsDelivr's 20 MB per-file limit, so the old
`cdn.jsdelivr.net/gh/alihusains/dnaaa@main/database/database.sqlite` URL
cannot serve it. Use the `dnaweb` release assets:

```text
https://github.com/alihusains/dnaweb/releases/download/mobile-v2.66/database.sqlite
https://github.com/alihusains/dnaweb/releases/download/mobile-v2.66/database-base.sqlite
https://github.com/alihusains/dnaweb/releases/download/mobile-v2.66/quran_tafsir.sqlite
https://github.com/alihusains/dnaweb/releases/download/mobile-v2.66/metadata.json
```

Download `metadata.json` first and verify the size and SHA-256 after the
transfer. Pinning the version avoids surprising mid-session upgrades.

The current app only reads `v2` and `events` from SQLite; its Quran screen
still uses `assets/json/gujarati_quran.json`. The new Quran tables and the
`quran_final` view are ready for the app migration, but they do not change
the screen until the app switches its data source.

## Backward compatibility

`v2` and `events` are byte-identical to v2.65. The view has the same 20
columns and 6,236 rows. Differences old clients may notice are corrections:

| column | rows differing | reason |
|---|---:|---|
| `transliteration` | 6,236 | readable Gujarati instead of mojibake |
| `sura_name_guj` | 117 | 4 cleaned names (3 trailing spaces, `સૂરએ સૂરએ અહકાફ`) |
| `ayat_guj` | 28 | Noor curly-quote punctuation |

`ayat_ar` is **not** in this table: `q_ayah.arabic_legacy` stores the exact
legacy `quran.ayat_ar` script, so the view is byte-identical on that column.
The new app can use `arabic_uthmani` or `arabic_indopak` directly.

`id`, `sura_id`, `ayat_no`, `ayat_notes`, `ayat_search`,
`sura_name_ar`, `ayat_sajda`, `juz_no`, `ruku_no`, `page_no`,
`sura_type`, `sura_ayat`, `surawise_audio`, `video`, `juz_audio_1`,
and `juz_audio_2` are identical to the legacy table.

## Measured on the v2.65 base

| metric | value |
|---|---:|
| full DB | 39.65 MB |
| without tafsir | 31.73 MB |
| standalone tafsir DB | 7.92 MB |
| zstd -19 (full) | 14.27 MB |
| zstd -19 (without tafsir) | 6.43 MB |
| zstd -19 (standalone tafsir) | 7.84 MB |
| `v2` | 15.13 MB (unchanged) |
| `q_ayah` | 15.80 MB |
| `q_tafsir` | 7.92 MB |
| `q_meta` | 0.16 MB |
| indexes | 0.59 MB |
| surah 1 (8 rows) | 0.04 ms |
| surah 2 (287 rows) | 1.64 ms |
| juz open | 1.76 ms |
| page open | 0.05 ms |
| tafsir decode (average) | 1.04 ms |
| tafsir decode (Surah 2) | 12.00 ms |
| words decode (2:255) | 0.05 ms |
| legacy view point lookup | 0.02 ms |
| legacy view full scan | 7.47 ms |
