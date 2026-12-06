# ShiaCompanion — API calls

Read-only analysis of [`saeedjassani/ShiaCompanion`](https://github.com/saeedjassani/ShiaCompanion)
(v4.3.0+146), done against a shallow clone. Nothing in that repo was modified.

The short version: **none of the API calls serve religious content.** All zikr,
Quran, hadith and ziyarat text is bundled in `assets/` and works offline. What
talks to a server is only (a) three small REST calls, (b) user data on Firebase,
and (c) audio file downloads.

## 1. Plain REST calls — only three

| What | Endpoint | Where | Behaviour |
|---|---|---|---|
| Reverse geocode (city label for prayer times) | `api.bigdatacloud.net/data/reverse-geocode-client?latitude=…&longitude=…&localityLanguage=…` | `lib/constants.dart:757` | GET, 8s timeout; on any failure it silently falls back to the bundled city list |
| News headlines | `en.abna24.com/rss` (ABNA) | `lib/pages/news_page.dart:33` | GET, 20s timeout, parsed with `webfeed_revised`; on **web** it goes through `api.allorigins.win/raw?url=…` because the feed sends no CORS headers |
| Book library chapters | `raw.githubusercontent.com/saeedjassani/shiavault-library/master/books` | `lib/services/library_service.dart:19,44` | GET, 20s timeout, markdown fetched per chapter, cached (8 chapters) — the books list itself is bundled in `assets/books.json` |

That is the entire custom/third-party HTTP surface. There is **no** prayer-times
API (computed locally, a PrayTimes port in `lib/utils/prayer_times.dart`), no
map-tile API (ziyarat shrine plans are bundled GeoJSON), no Firebase Storage,
Remote Config, or push messaging.

## 2. Audio — file downloads, not an API

- Base URL: `https://pub-ee9041af06e644c2932c50c137c28aef.r2.dev/` (Cloudflare
  R2 bucket), defined once in `lib/models/zikr_audio_track.dart:8`.
- `lib/services/audio_download_store.dart`: `HEAD` per track to show its size
  (line 283), `GET` to download (line 445); playback otherwise streams straight
  from the bucket.
- No auth on these URLs — they are public static files.

## 3. Firebase — the real backend

- **Auth:** Google and Apple only (`lib/services/account_service.dart`). No
  anonymous or email login.
- **Cloud Firestore** (`users/{uid}/…`): `favorites`, `bookmarks`, `savedVerses`,
  `notes`, `recitation`, `qaza`, `settings/prayerPreferences`. Plus one top-level
  `content_requests` collection (`lib/services/content_request_service.dart:79`)
  — the only place a user can send content to the project.
- **Realtime Database:** `usage/totals|daily` counter writes on every
  open/completion (`lib/services/analytics_service.dart:393`); `public/community`
  read for the stats card (`lib/services/community_stats_service.dart:172`); a
  legacy `favorites/{uid}` node, and `new_favs` is world-readable per
  `database.rules.json`.
- **Analytics + Crashlytics** fire on screen opens and errors (`lib/main.dart:117`,
  `trackScreen`).

## 4. Cloud Functions — scheduled only, no endpoints

`functions/src/index.ts` contains exactly two functions, both `onSchedule`, and
**zero** `onRequest`/`onCall` handlers — so the app never invokes a function
directly:

- `publishCommunityStats` — hourly, rolls `usage/*` into the 1–2 KB
  `public/community` summary.
- `pruneUsageCounters` — daily at 04:00 UTC, deletes day buckets older than
  400 days.

## 5. External opens (not app API traffic)

YouTube videos load in a `WebView` iframe (`lib/pages/video_player.dart:45`);
everything else (GitHub, Play/App Store, duas.org, maps) is handed to the OS via
`url_launcher`. `share_plus`, `in_app_review`, `speech_to_text`, `geolocator`,
Google/Apple sign-in and calendar all go through platform services or the store.

## 6. User data → SQL mapping

Firebase holds user state in **ten documents plus two collections**. Each one is
already a JSON blob keyed by a user id, so the SQL translation is mechanical:
objects become tables, arrays become child rows, and server timestamps become
epoch milliseconds.

### Source documents (confirmed field shapes)

| Firestore / RTDB path | Shape stored today |
|---|---|
| `users/{uid}/favorites/index` | `{version: 3, entries: [{uid, type}], updatedAt}` — title is resolved locally from bundled content |
| `users/{uid}/zikr_bookmarks/state` | `{version: 1, state: {bookmarks: [{version, uid, title, tabIndex, tabTitle?, scrollOffset, lineIndex?, updatedAt}]}, updatedAt}` |
| `users/{uid}/saved_verses/state` | `{version: 1, state: {verses: [{version, surah, ayah, surahName, excerpt?, savedAt}]}, updatedAt}` |
| `users/{uid}/verse_notes/state` | `{version: 1, state: {notes: [{surah, ayah, surahName, excerpt?, text, updatedAt}]}, updatedAt}` |
| `users/{uid}/recitation_tracker/state` | `{version: 2, state: {entries: {id: {id, label, recitedAt, surah, fromAyah, toAyah, readInJuz}}, labels: [name], trackSettings: {label: {startSurah, startAyah, startSetAt, readBeforeSurah, readBeforeAyah, readByJuz}}, archive: {day: {label: {sessions, verses, ranges}}}, coverage: {label: {surah: [[from, to]]}}}, updatedAt}` |
| `users/{uid}/qaza_tracker/state` | `{state: {fajr: {remaining, completed}, dhuhr: …, asr: …, maghrib: …, isha: …, namaz_e_ayat: …, other: …, fast: …}, updatedAt}` |
| `users/{uid}/settings/preferences` | `{hijriDateOffset, hijriAutomatic, arabicFontSize, englishFontSize, arabicFont, audioTracks: {uid: file}, quranReciter, homeShortcuts: [id]}` |
| `users/{uid}/settings/prayerPreferences` | `{azaan_opt_in_asked, azaan_preference, widget_prayer_times, fajr_notification … midnight_notification (8 bools), plus per‑prayer sound overrides}` |
| `users/{uid}/stats/activity` | `{devices: {deviceId: "{v, days: {YYYY-MM-DD: {z, q}}, zikrs: {uid: count}, archived: {z, q}, archivedDays, best}"}}` — one JSON **string** per device |
| `mistake_reports/{id}` | `{zikrUid, zikrTitle, selectedText, note, status, createdAt}` (anonymous allowed, admin reads) |
| `content_requests/{id}` | `{type: zikr\|book, title, details, status, createdAt, resolvedAt}` (anonymous allowed, admin reads) |
| `new_favs/{uid}` (RTDB, legacy) | One **string** holding a JSON array of favourites, migrated into `favorites/index` and deleted |
| `usage/totals/{metric}/{key}`, `usage/daily/{day}/{metric}/{key}`, `usage/labels/{metric}/{key}` | Integer counters (`metric` = zikr\|screen\|feature\|library\|stream), written by every client |
| `public/community` | Derived hourly by `publishCommunityStats` — nothing to store |

### Normalized tables

```sql
-- identity: Firebase Auth stays the sign-in provider; this table is just the
-- uid land all the rows below hang off.
CREATE TABLE users (
  id            TEXT PRIMARY KEY,   -- Firebase uid
  created_at    INTEGER NOT NULL DEFAULT (CAST(strftime('%s','now') AS INTEGER) * 1000)
);

-- favorites/index  (arrayUnion -> INSERT OR IGNORE, arrayRemove -> DELETE)
CREATE TABLE user_favorites (
  user_id  TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  item_uid TEXT NOT NULL,           -- canonicalUid already resolved by the app
  item_type INTEGER NOT NULL,
  added_at INTEGER NOT NULL DEFAULT (CAST(strftime('%s','now') AS INTEGER) * 1000),
  PRIMARY KEY (user_id, item_uid)
);

-- zikr_bookmarks/state
CREATE TABLE user_bookmarks (
  user_id      TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  item_uid     TEXT NOT NULL,
  title        TEXT NOT NULL,       -- snapshot; title may change in content
  tab_index    INTEGER NOT NULL DEFAULT 0,
  tab_title    TEXT,
  line_index   INTEGER,             -- nullable for pre-v2 bookmarks
  scroll_offset REAL NOT NULL DEFAULT 0,
  updated_at   INTEGER NOT NULL,    -- newest-wins on merge
  PRIMARY KEY (user_id, item_uid)
);

-- saved_verses/state
CREATE TABLE user_saved_verses (
  user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  surah      INTEGER NOT NULL,
  ayah       INTEGER NOT NULL,
  surah_name TEXT NOT NULL,
  excerpt    TEXT,
  saved_at   INTEGER NOT NULL,
  PRIMARY KEY (user_id, surah, ayah)
);

-- verse_notes/state
CREATE TABLE user_verse_notes (
  user_id    TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  surah      INTEGER NOT NULL,
  ayah       INTEGER NOT NULL,
  surah_name TEXT NOT NULL,
  excerpt    TEXT,
  note_text  TEXT NOT NULL,
  updated_at INTEGER NOT NULL,
  PRIMARY KEY (user_id, surah, ayah)
);

-- recitation_tracker/state: labels + trackSettings collapse into one row per track
CREATE TABLE user_recitation_tracks (
  user_id          TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  label            TEXT NOT NULL,   -- 'Unlabeled' is the reserved default track
  is_custom        INTEGER NOT NULL DEFAULT 0,
  read_by          TEXT NOT NULL DEFAULT 'surah',  -- 'surah' | 'juz'
  start_surah      INTEGER,
  start_ayah       INTEGER,
  start_set_at     INTEGER,
  read_before_surah INTEGER,
  read_before_ayah  INTEGER,
  PRIMARY KEY (user_id, label)
);

-- entries: one row per logged recitation (30 days kept live, older folded)
CREATE TABLE user_recitations (
  id          TEXT PRIMARY KEY,
  user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  label       TEXT NOT NULL,
  recited_at  INTEGER NOT NULL,
  surah       INTEGER NOT NULL,
  from_ayah   INTEGER NOT NULL,
  to_ayah     INTEGER NOT NULL,
  read_in_juz INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX ix_recitations_user_time ON user_recitations(user_id, recited_at);

-- archive: folded day summaries (sessions + verses; ranges optional)
CREATE TABLE user_recitation_days (
  user_id  TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  label    TEXT NOT NULL,
  day      TEXT NOT NULL,           -- YYYY-MM-DD, device-local
  sessions INTEGER NOT NULL DEFAULT 0,
  verses   INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (user_id, label, day)
);

-- coverage: lifetime verse ranges per track (what khatm progress reads)
CREATE TABLE user_recitation_coverage (
  user_id   TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  label     TEXT NOT NULL,
  surah     INTEGER NOT NULL,
  from_ayah INTEGER NOT NULL,
  to_ayah   INTEGER NOT NULL,
  PRIMARY KEY (user_id, label, surah, from_ayah, to_ayah)
);

-- qaza_tracker/state: 8 fixed rows per user
CREATE TABLE user_qaza (
  user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  type        TEXT NOT NULL CHECK (type IN
              ('fajr','dhuhr','asr','maghrib','isha','namaz_e_ayat','other','fast')),
  remaining   INTEGER NOT NULL DEFAULT 0,
  completed   INTEGER NOT NULL DEFAULT 0,
  updated_at  INTEGER NOT NULL,
  PRIMARY KEY (user_id, type)
);

-- settings/preferences (one row per user; the "last write wins" doc)
CREATE TABLE user_preferences (
  user_id             TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  hijri_date_offset   INTEGER,
  hijri_automatic     INTEGER,
  arabic_font_size    REAL,
  english_font_size   REAL,
  arabic_font         TEXT,
  quran_reciter       TEXT,
  home_shortcuts      TEXT,          -- JSON array, order preserved
  azaan_opt_in_asked  INTEGER NOT NULL DEFAULT 0,
  widget_prayer_times TEXT             -- JSON array of prayer ids
);

-- the map {uid: file} inside settings/preferences
CREATE TABLE user_zikr_audio (
  user_id  TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  item_uid TEXT NOT NULL,
  file     TEXT NOT NULL,
  PRIMARY KEY (user_id, item_uid)
);

-- settings/prayerPreferences: 8 toggles + per-prayer sound override
CREATE TABLE user_prayer_settings (
  user_id     TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  prayer      TEXT NOT NULL,   -- fajr, sunrise, dhuhr, asr, sunset, maghrib, isha, midnight
  notify      INTEGER NOT NULL DEFAULT 0,
  sound_id    TEXT,            -- null = the global azaan_preference
  PRIMARY KEY (user_id, prayer)
);

-- stats/activity: the per-device map becomes a device_id column
CREATE TABLE user_activity_days (
  user_id   TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  device_id TEXT NOT NULL,
  day       TEXT NOT NULL,
  zikrs     INTEGER NOT NULL DEFAULT 0,
  qaza      INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (user_id, device_id, day)
);
CREATE TABLE user_activity_zikr_counts (
  user_id   TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  device_id TEXT NOT NULL,
  item_uid  TEXT NOT NULL,
  count     INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (user_id, device_id, item_uid)
);
CREATE TABLE user_activity_meta (
  user_id            TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  device_id          TEXT NOT NULL,
  archived_zikrs     INTEGER NOT NULL DEFAULT 0,
  archived_qaza      INTEGER NOT NULL DEFAULT 0,
  archived_active_days INTEGER NOT NULL DEFAULT 0,
  best_streak        INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (user_id, device_id)
);

-- admin queues (no sign-in required to submit)
CREATE TABLE mistake_reports (
  id            TEXT PRIMARY KEY,
  user_id       TEXT REFERENCES users(id) ON DELETE SET NULL,  -- often null
  zikr_uid      TEXT NOT NULL,
  zikr_title    TEXT NOT NULL DEFAULT '',
  selected_text TEXT NOT NULL DEFAULT '',
  note          TEXT NOT NULL DEFAULT '',
  status        TEXT NOT NULL DEFAULT 'open',
  created_at    INTEGER NOT NULL,
  resolved_at   INTEGER
);

CREATE TABLE content_requests (
  id          TEXT PRIMARY KEY,
  user_id     TEXT REFERENCES users(id) ON DELETE SET NULL,
  kind        TEXT NOT NULL CHECK (kind IN ('zikr','book')),
  title       TEXT NOT NULL,
  details     TEXT NOT NULL DEFAULT '',
  status      TEXT NOT NULL DEFAULT 'open',
  created_at  INTEGER NOT NULL,
  resolved_at INTEGER
);

-- usage counters (public/community becomes a query, not a table)
CREATE TABLE usage_daily (
  metric   TEXT NOT NULL,           -- zikr|screen|feature|library|stream
  day      TEXT NOT NULL,           -- YYYY-MM-DD
  item_key TEXT NOT NULL,
  count    INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (metric, day, item_key)
);
CREATE TABLE usage_totals (
  metric   TEXT NOT NULL,
  item_key TEXT NOT NULL,
  count    INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (metric, item_key)
);
CREATE TABLE usage_labels (
  metric   TEXT NOT NULL,
  item_key TEXT NOT NULL,
  label    TEXT NOT NULL,
  PRIMARY KEY (metric, item_key)
);
```

### What replaces `publishCommunityStats`

The hourly function only rolls `usage` up into a 1–2 KB summary. In SQL it is one
query, so `public/community` needs no table and no cron job:

```sql
-- the summary card
SELECT
  (SELECT COALESCE(SUM(count), 0) FROM usage_daily
     WHERE metric = 'zikr' AND day >= date('now','-6 day')) AS week_opens,
  (SELECT COALESCE(SUM(count), 0) FROM usage_totals
     WHERE metric = 'zikr')                                 AS all_time_opens,
  (SELECT COALESCE(SUM(count), 0) FROM usage_daily
     WHERE metric = 'zikr' AND day >= date('now','-6 day')
       AND item_key LIKE '%~done')                          AS week_completions;

-- the "most recited this week" list (min 3 opens, top 5)
SELECT d.item_key AS uid,
       COALESCE(l.label, d.item_key) AS title,
       SUM(d.count) AS opens
FROM usage_daily d
LEFT JOIN usage_labels l ON l.metric = 'zikr' AND l.item_key = d.item_key
WHERE d.metric = 'zikr'
  AND d.day >= date('now','-6 day')
  AND d.item_key NOT LIKE '%~done'
GROUP BY d.item_key
HAVING SUM(d.count) >= 3
ORDER BY opens DESC, uid ASC
LIMIT 5;
```

### Merge rules carried over (they are behaviour, not schema)

- **Favourites** — union on `(user_id, item_uid)`; `arrayUnion` → `INSERT OR IGNORE`.
- **Bookmarks** — one row per zikr; a replay with an older `updated_at` must lose,
  so `ON CONFLICT DO UPDATE … WHERE excluded.updated_at >= user_bookmarks.updated_at`.
- **Saved verses** — keyed `(surah, ayah)`, union of both sides.
- **Notes** — keyed `(surah, ayah)`, last writer wins (matches today's doc overwrite).
- **Recitations** — union by entry `id`; a retried guest import must be idempotent.
- **Qaza** — counters (`remaining`, `completed`), latest `updated_at` wins; they are
  not deltas, so replaying a write twice is safe.
- **Activity** — merge per day is `max()`, per zikr uid is `max()`, per device is a
  separate row; that is exactly `DeviceActivity.merge`.
- **Guest data** — every guest store is local until sign-in, then imported once.
  In SQL that is the same rows inserted with the new `user_id`, guarded by the
  `favorites_guest_import_pending` / `*_import_id` markers becoming an
  `INSERT OR IGNORE` plus an import-marker row.

### The two shapes you can ship

1. **Normalized (above)** — 21 tables (16 `user_*`, 2 admin queues, 3 usage
   counters). Good for admin dashboards, the usage charts, "most recited this
   week", and referential integrity. Every row is small and indexable; nothing
   is over 1 MiB, so the Firestore document cap and the recitation compaction
   logic (`< 30 days` live, older folded) disappear.
2. **JSON mirror** — `users(id)` + `user_state(user_id, key, json, updated_at)`,
   one row per feature (`favorites`, `bookmarks`, `saved_verses`, `notes`,
   `recitation`, `qaza`, `preferences`, `prayer`, `activity`). This is the
   two-table version of today's docs: trivial to port, keeps the sync logic
   identical, but "top zikrs this week" means parsing JSON in SQL.

A middle ground that matches the 4–5 table content model best: normalized for
`favorites`, `bookmarks`, `saved_verses`, `verse_notes` and `qaza` (the things an
admin actually queries), JSON for `recitation` and `activity` (the two large,
self-contained blobs).

Data that is **not** in the mapping because it never leaves the device today:
zikr playlists, reminders, tasbeeh and rakaat counters, flights, and the Quran
listen position — all SharedPreferences or local files.

## Relevance to the 4–5 table plan

None of these calls read or write religious content, so simplifying the schema to
`languages / categories / items / item_translations / events` does not touch any
API contract. Content stays 5 tables; user state is a separate group of `user_*`
tables (or one JSON table) keyed by Firebase `uid`, and `public/community` becomes
a query instead of a scheduled function. If user data stays in Firebase, the
content schema needs no change at all.
