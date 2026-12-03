#!/usr/bin/env python3
"""
dp-dna-combined.py
==================

Build one five-language CMS database from two independent sources.

    gu            <- mobile/database/database.sqlite (v2 + quran_final view + events)
    en/ur/ro/az   <- Divine Pearl SQLite (Category + Item)

Both sources are opened read-only. The output is a fresh, deterministic build
plus a JSON report. Re-running is safe: when the requested lane's source has
not changed (same checksum) the script exits with code 3 without rebuilding,
which CI treats as "nothing to publish".

Examples
--------
    # normal refresh: use the committed mobile/database/database.sqlite
    python migrationscripts/dp-dna-combined.py \
        --divine-pearl divine-pearls-latest.sqlite

    # build from another Gujarati file on disk (no network)
    python migrationscripts/dp-dna-combined.py \
        --divine-pearl divine-pearls-latest.sqlite \
        --legacy /path/to/database.sqlite

    # only refresh Gujarati; keep en/ur/ro/az exactly as they are
    python migrationscripts/dp-dna-combined.py --update gu --base combined.sqlite

    # only refresh the four Divine Pearl languages; keep Gujarati as it is
    python migrationscripts/dp-dna-combined.py --update dp --base combined.sqlite \
        --divine-pearl divine-pearls-latest.sqlite

    # rebuild even when the checksums match
    python migrationscripts/dp-dna-combined.py --force

Outputs
-------
    migrationscripts/build/combined.sqlite
    migrationscripts/build/combined-report.json

ID allocation
-------------
    gu categories      1 .. 999,999            (explicit ids, seeded from the legacy order)
    gu items           v2.id preserved, 2000+ on collision
    dp categories      1,000,000 + lang_index * 1,000,000 + Category.id
    dp items           5,000,000 + lang_index * 1,000,000 + Item.id

lang_index: en=0, ur=1, ro=2, az=3. The ranges never overlap, so a rebuild
produces the same ids and bookmarks keep resolving.
"""

from __future__ import annotations

import argparse
import hashlib
import html as html_lib
import json
import os
import re
import shutil
import sqlite3
import sys
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
DEFAULT_BUILD_DIR = HERE / "build"
DEFAULT_CACHE_DIR = HERE / "sources"
DEFAULT_DIVINE_PEARL = REPO_ROOT / "divine-pearls-latest.sqlite"

LEGACY_REPO = "alihusains/dnaweb"
LEGACY_ASSET_NAME = "database.sqlite"
LEGACY_LATEST_URL = (
    "https://raw.githubusercontent.com/{}/refs/heads/main/mobile/latest.json".format(LEGACY_REPO)
)
LEGACY_RELEASE_API = "https://api.github.com/repos/{}/releases/tags/{}"
DEFAULT_MOBILE_DB = REPO_ROOT / "mobile" / "database" / "database.sqlite"
MOBILE_VERSION_FILE = REPO_ROOT / "mobile" / "db_version.json"

LANGUAGES = (
    (1, "gu", "Gujarati", 0),
    (2, "en", "English", 0),
    (5, "ur", "Urdu", 1),
    (6, "ro", "Roman Urdu", 0),
    (7, "az", "Azerbaijani", 0),
)
DP_LANGUAGES = ("en", "ur", "ro", "az")
DP_LANG_INDEX = {code: i for i, code in enumerate(DP_LANGUAGES)}

# --- ID allocation -----------------------------------------------------------
GU_CATEGORY_LIMIT = 999_999
GU_ITEM_OVERFLOW_START = 2_000
GU_ITEM_LIMIT = 999_999
DP_CATEGORY_BASE = 1_000_000
DP_ITEM_BASE = 5_000_000
DP_LANGUAGE_STRIDE = 1_000_000

EXPECTED_QURAN_AYAT = 6236

# --- Schema (must match app.js SCHEMA_SQL) -----------------------------------
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS languages (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL,
    name TEXT NOT NULL,
    is_rtl INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY,
    parent_id INTEGER,
    sequence INTEGER DEFAULT 0,
    lang_name TEXT,
    english_name TEXT,
    audio_url TEXT,
    video_url TEXT,
    duas_url TEXT,
    local_audio_url TEXT,
    local_video_url TEXT,
    is_trans INTEGER DEFAULT 0,
    related1 INTEGER,
    related2 INTEGER,
    notify_hijri_date TEXT,
    label1 TEXT,
    label2 TEXT,
    is_last_level INTEGER DEFAULT 0,
    language_code TEXT DEFAULT 'gu',
    content_source_id INTEGER DEFAULT NULL
);

CREATE TABLE IF NOT EXISTS item_translations (
    id INTEGER PRIMARY KEY,
    category_id INTEGER NOT NULL,
    sequence INTEGER DEFAULT 0,
    language_title TEXT,
    arabic TEXT,
    translation TEXT,
    transliteration TEXT,
    is_visible INTEGER DEFAULT 1,
    english TEXT
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    event_group_id INTEGER NOT NULL,
    hijri_date TEXT,
    date_long TEXT,
    color TEXT,
    event_type TEXT,
    deeplink_id TEXT,
    deeplink_id_text TEXT,
    link_type TEXT,
    sequence INTEGER DEFAULT 0,
    language_code TEXT NOT NULL DEFAULT 'gu',
    title TEXT,
    description TEXT,
    is_visible INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS quran (
    ayat_id INTEGER PRIMARY KEY,
    sura_id INTEGER NOT NULL,
    ayat_no INTEGER NOT NULL,
    arabic TEXT,
    is_sajda INTEGER DEFAULT 0,
    juz_no INTEGER,
    ruku_no INTEGER,
    page_no INTEGER,
    sura_name_ar TEXT,
    sura_name_guj TEXT,
    sura_name_en TEXT,
    sura_name_ur TEXT,
    sura_name_ro TEXT,
    sura_name_fa TEXT,
    sura_name_fr TEXT,
    sura_type TEXT,
    total_ayat INTEGER,
    audio_url TEXT,
    video_url TEXT,
    sequence INTEGER DEFAULT 0,
    is_visible INTEGER DEFAULT 1,
    UNIQUE(sura_id, ayat_no)
);

CREATE TABLE IF NOT EXISTS quran_translations (
    id INTEGER PRIMARY KEY,
    ayat_id INTEGER NOT NULL,
    language_code TEXT NOT NULL,
    translation TEXT,
    transliteration TEXT,
    is_visible INTEGER DEFAULT 1,
    UNIQUE(ayat_id, language_code)
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT DEFAULT 'editor',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    github_token TEXT
);

CREATE TABLE IF NOT EXISTS legacy_bookmark_map (
    source_table TEXT NOT NULL,
    legacy_id INTEGER NOT NULL,
    new_category_id INTEGER,
    new_item_id INTEGER,
    legacy_title TEXT,
    PRIMARY KEY (source_table, legacy_id)
);

-- Pipeline metadata: ignored by the CMS, used to diff and audit builds.
CREATE TABLE IF NOT EXISTS source_state (
    source TEXT PRIMARY KEY,
    current_version TEXT,
    checksum TEXT,
    source_url TEXT,
    last_run_id INTEGER,
    last_imported_at TEXT
);

CREATE TABLE IF NOT EXISTS import_run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    version TEXT,
    checksum TEXT,
    started_at TEXT,
    finished_at TEXT,
    status TEXT NOT NULL,
    stats_json TEXT
);

CREATE TABLE IF NOT EXISTS source_entity_map (
    source TEXT NOT NULL,
    entity TEXT NOT NULL,
    source_key TEXT NOT NULL,
    language_code TEXT NOT NULL DEFAULT '',
    target_table TEXT NOT NULL,
    target_id INTEGER NOT NULL,
    content_hash TEXT,
    is_active INTEGER NOT NULL DEFAULT 1,
    first_run_id INTEGER,
    last_run_id INTEGER,
    PRIMARY KEY (source, entity, source_key, language_code)
);

CREATE INDEX IF NOT EXISTS idx_categories_english_name ON categories(english_name);
CREATE INDEX IF NOT EXISTS idx_categories_parent ON categories(parent_id);
CREATE INDEX IF NOT EXISTS idx_categories_sequence ON categories(sequence);
CREATE INDEX IF NOT EXISTS idx_categories_language_code ON categories(language_code);
CREATE INDEX IF NOT EXISTS idx_item_translations_category ON item_translations(category_id);
CREATE INDEX IF NOT EXISTS idx_events_group ON events(event_group_id);
CREATE INDEX IF NOT EXISTS idx_events_hijri ON events(hijri_date);
CREATE INDEX IF NOT EXISTS idx_events_language ON events(language_code);
CREATE INDEX IF NOT EXISTS idx_quran_sura ON quran(sura_id, ayat_no);
CREATE INDEX IF NOT EXISTS idx_quran_translations_language ON quran_translations(language_code);
CREATE INDEX IF NOT EXISTS idx_bookmark_new_item ON legacy_bookmark_map(new_item_id);
CREATE INDEX IF NOT EXISTS idx_bookmark_new_cat ON legacy_bookmark_map(new_category_id);
CREATE INDEX IF NOT EXISTS idx_entity_map_target ON source_entity_map(target_table, target_id);
"""

CATEGORY_INSERT = """
INSERT INTO categories
    (id, parent_id, sequence, lang_name, english_name, audio_url, video_url,
     duas_url, local_audio_url, local_video_url, is_trans, related1, related2,
     notify_hijri_date, label1, label2, is_last_level, language_code, content_source_id)
VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
"""

ITEM_INSERT = """
INSERT INTO item_translations
    (id, category_id, sequence, language_title, arabic, transliteration,
     translation, english, is_visible)
VALUES (?,?,?,?,?,?,?,?,?)
"""


# =============================================================================
# helpers
# =============================================================================

def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def plural(count: int, singular: str, plural_form: str | None = None) -> str:
    word = singular if count == 1 else (plural_form or singular + "s")
    return "{} {}".format(count, word)


def content_hash(*parts) -> str:
    digest = hashlib.sha1()
    for part in parts:
        digest.update((part or "").encode("utf-8", "replace"))
        digest.update(b"\x1f")
    return digest.hexdigest()[:16]


_STYLE_RE = re.compile(r"<(style|script)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_LIST_RE = re.compile(r"<li\b[^>]*>", re.IGNORECASE)
_BLOCK_RE = re.compile(r"</(?:p|div|li|tr|h[1-6]|blockquote)\s*>", re.IGNORECASE)
# Only real tags: a stray "<" in prose must not swallow the text up to the
# next ">".
_TAG_RE = re.compile(r"</?[a-zA-Z][a-zA-Z0-9]*(?:\s[^<>]*)?/?>")
_MANY_SPACES_RE = re.compile(r"[ \t]{3,}")
_BLANK_LINES_RE = re.compile(r"\n{3,}")


def normalize_text(value, stats: dict | None = None):
    """Strip CSS/HTML wrappers and normalise whitespace.

    Both sources embed markup that the CMS renders as literal text, so every
    string that reaches the database passes through here.
    """
    if value is None:
        return None
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    text = str(value)
    if not text.strip():
        return None

    original = text
    had_markup = "<" in text

    text = _STYLE_RE.sub("\n", text)
    text = _BR_RE.sub("\n", text)
    text = _LIST_RE.sub("\n\u2022 ", text)
    text = _BLOCK_RE.sub("\n", text)
    text = _TAG_RE.sub("", text)
    text = html_lib.unescape(text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    text = _MANY_SPACES_RE.sub(" ", text)
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    text = _BLANK_LINES_RE.sub("\n\n", text).strip()

    if stats is not None and had_markup and text != original:
        stats["html_cleaned"] = stats.get("html_cleaned", 0) + 1
    return text or None


def to_int(value):
    if value is None or isinstance(value, bool):
        return int(value) if isinstance(value, bool) else None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return None


def to_bool_int(value, default: int = 0) -> int:
    if value is None:
        return default
    if isinstance(value, (int, bool)):
        return 1 if value else 0
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "y", "t"):
        return 1
    if text in ("0", "false", "no", "n", "f", ""):
        return 0
    number = to_int(text)
    return default if number is None else (1 if number else 0)


def open_source(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect("file:{}?mode=ro".format(path), uri=True)
    conn.row_factory = sqlite3.Row
    return conn


class EntityMapWriter:
    """Buffered writer for source_entity_map."""

    def __init__(self, conn: sqlite3.Connection, run_id: int, enabled: bool = True,
                 batch_size: int = 20000):
        self.conn = conn
        self.run_id = run_id
        self.enabled = enabled
        self.batch_size = batch_size
        self.buffer = []
        self.count = 0

    def add(self, source, entity, source_key, language_code, target_table,
            target_id, digest=None):
        if not self.enabled:
            return
        self.buffer.append((
            source, entity, str(source_key), language_code or "",
            target_table, int(target_id), digest, 1, self.run_id, self.run_id,
        ))
        if len(self.buffer) >= self.batch_size:
            self.flush()

    def flush(self):
        if not self.buffer:
            return
        self.conn.executemany(
            """
            INSERT OR REPLACE INTO source_entity_map
                (source, entity, source_key, language_code, target_table,
                 target_id, content_hash, is_active, first_run_id, last_run_id)
            VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            self.buffer,
        )
        self.count += len(self.buffer)
        self.buffer = []


# =============================================================================
# source resolution
# =============================================================================

def _github_release_metadata(tag: str | None = None) -> dict:
    headers = {
        "User-Agent": "dnaweb-dp-dna-combined/1.0",
        "Accept": "application/vnd.github+json",
    }
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        # Actions' token lifts the 60 request/hour anonymous API limit.
        headers["Authorization"] = "Bearer {}".format(token)

    if not tag:
        request = urllib.request.Request(LEGACY_LATEST_URL, headers=headers)
        with urllib.request.urlopen(request, timeout=30) as response:
            latest = json.load(response)
        tag = (latest.get("tag") or "").strip()
        if not tag:
            raise RuntimeError("mobile/latest.json has no tag")

    request = urllib.request.Request(
        LEGACY_RELEASE_API.format(LEGACY_REPO, tag), headers=headers
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.load(response)

    asset = next(
        (a for a in payload.get("assets", []) if a.get("name") == LEGACY_ASSET_NAME),
        None,
    )
    if asset is None:
        raise RuntimeError("release {} has no {} asset".format(tag, LEGACY_ASSET_NAME))

    digest = asset.get("digest") or ""
    sha = digest.split(":", 1)[1] if digest.startswith("sha256:") else ""

    return {
        "version": tag,
        "url": asset.get("browser_download_url"),
        "sha256": sha,
        "size": asset.get("size"),
    }


def _cached_legacy(cache_dir: Path) -> Path | None:
    cached = list(cache_dir.glob("mobile-*.sqlite"))
    if not cached:
        return None
    return max(cached, key=lambda p: p.stat().st_mtime)


def _local_mobile_db(log=print) -> dict | None:
    """Use the database committed in this repo, when present."""
    if not DEFAULT_MOBILE_DB.exists():
        return None
    checksum = sha256_file(DEFAULT_MOBILE_DB)
    version = "local"
    try:
        version = "v" + str(json.loads(MOBILE_VERSION_FILE.read_text(encoding="utf-8"))["version"])
    except Exception:  # noqa: BLE001 - the version label is informational only
        pass
    log(
        "  committed mobile database: {} (sha256 {})".format(
            DEFAULT_MOBILE_DB.relative_to(REPO_ROOT), checksum[:12]
        )
    )
    return {
        "path": DEFAULT_MOBILE_DB,
        "version": version,
        "checksum": checksum,
        "url": None,
    }


def fetch_legacy_release(cache_dir: Path, *, allow_network: bool = True,
                         log=print, tag: str | None = None) -> dict:
    """Return {path, version, checksum, url} for the mobile database.

    Without an explicit tag, prefer the committed mobile/database/database.sqlite
    so CI builds from the same file that ships in the repo. Fall back to the
    newest mobile-v* release (mobile/latest.json) when the file is absent.
    """
    if tag is None:
        local = _local_mobile_db(log=log)
        if local is not None:
            return local

    cache_dir.mkdir(parents=True, exist_ok=True)

    meta = None
    if allow_network:
        try:
            meta = _github_release_metadata(tag)
            log("  GitHub release: {} ({} bytes)".format(meta["version"], meta["size"] or "?"))
        except Exception as exc:  # noqa: BLE001 - network/API failure is expected
            log("  ! GitHub API unavailable: {}".format(exc))

    if meta is None:
        path = _cached_legacy(cache_dir)
        if path is None:
            raise RuntimeError(
                "no committed mobile database, no cached release, and the GitHub API "
                "is unavailable; pass --legacy /path/to/database.sqlite"
            )
        checksum = sha256_file(path)
        log("  using cached release: {}".format(path.name))
        return {
            "path": path,
            "version": "cached",
            "checksum": checksum,
            "url": None,
        }

    resolved_tag = meta["version"] or "unknown"
    expected = meta["sha256"]
    stem = "mobile-{}-{}".format(resolved_tag, (expected or "nohash")[:12])
    path = cache_dir / (stem + ".sqlite")

    if path.exists():
        actual = sha256_file(path)
        if not expected or actual == expected:
            log("  cache hit: {}".format(path.name))
            return {"path": path, "version": resolved_tag, "checksum": actual, "url": meta["url"]}
        log("  cache checksum mismatch, re-downloading")
        path.unlink()

    partial = path.with_name(path.name + ".part")
    log("  downloading {} ...".format(meta["url"]))
    with urllib.request.urlopen(meta["url"], timeout=300) as response, open(partial, "wb") as fh:
        shutil.copyfileobj(response, fh)

    actual = sha256_file(partial)
    if expected and actual != expected:
        partial.unlink(missing_ok=True)
        raise RuntimeError(
            "checksum mismatch for {}: expected {}, got {}".format(
                meta["url"], expected, actual
            )
        )
    os.replace(partial, path)
    log("  saved {} (sha256 {})".format(path.name, actual[:12]))
    return {"path": path, "version": resolved_tag, "checksum": actual, "url": meta["url"]}


def resolve_legacy(spec: str, cache_dir: Path, *, allow_network: bool,
                   log=print) -> dict | None:
    if spec in ("skip", "none", "off"):
        log("  legacy import disabled")
        return None
    if spec == "auto":
        return fetch_legacy_release(cache_dir, allow_network=allow_network, log=log)

    path = Path(spec).expanduser().resolve()
    if not path.exists():
        raise RuntimeError("legacy database not found: {}".format(path))
    checksum = sha256_file(path)
    log("  local file: {} (sha256 {})".format(path.name, checksum[:12]))
    return {"path": path, "version": "local", "checksum": checksum, "url": None}


# =============================================================================
# legacy (Gujarati) import
# =============================================================================

def import_legacy(conn: sqlite3.Connection, source: dict, run_id: int,
                  stats: dict, entity_map: EntityMapWriter) -> None:
    src = open_source(source["path"])
    try:
        _legacy_v2(conn, src, run_id, stats, entity_map)
        _legacy_quran(conn, src, run_id, stats, entity_map)
        _legacy_events(conn, src, run_id, stats, entity_map)
    finally:
        src.close()


def _legacy_v2(conn, src, run_id, stats, entity_map):
    columns = {row["name"] for row in src.execute("PRAGMA table_info(v2)")}
    has_en = {"en_level1", "en_level2", "en_level3"}.issubset(columns)

    select = """
        SELECT id, l1position, l2position, l3position,
               level1, level2, level3, Title,
               gujTransliteration, gujTranslation, gujArabic,
               audioUrl, videoUrl, duas_url
    """
    if has_en:
        select += ", en_level1, en_level2, en_level3"
    select += """
        FROM v2
        ORDER BY
            CASE WHEN l1position IS NULL OR l1position = '' THEN 9999
                 ELSE CAST(l1position AS INTEGER) END,
            CASE WHEN l2position IS NULL OR l2position = '' THEN 9999
                 ELSE CAST(l2position AS INTEGER) END,
            CASE WHEN l3position IS NULL OR l3position = '' THEN 9999
                 ELSE CAST(l3position AS INTEGER) END,
            CAST(id AS INTEGER)
    """

    categories_cache: dict = {}
    level1_cache: dict = {}
    level2_cache: dict = {}
    level3_cache: dict = {}
    used_ids: set = set()
    overflow_next = GU_ITEM_OVERFLOW_START
    sibling_sequence: dict = defaultdict(int)
    # Explicit ids keep Gujarati inside its reserved range. Letting SQLite
    # auto-assign would jump past 1,000,000 as soon as Divine Pearl rows exist
    # (which is exactly the case in a --update gu run on an existing database).
    next_gu_category_id = conn.execute(
        "SELECT COALESCE(MAX(id), 0) FROM categories WHERE id < ?",
        (DP_CATEGORY_BASE,),
    ).fetchone()[0]

    def next_sequence(key):
        sibling_sequence[key] += 1
        return sibling_sequence[key]

    migrated_categories = 0
    migrated_items = 0
    duplicate_ids = 0
    blank_rows = 0

    def ensure_category(parent_id, lang_name, english_name, sequence, is_last_level, **extra):
        nonlocal next_gu_category_id
        key = (parent_id, lang_name, english_name, "gu")
        if key in categories_cache:
            return categories_cache[key]
        next_gu_category_id += 1
        category_id = next_gu_category_id
        if category_id > GU_CATEGORY_LIMIT:
            raise RuntimeError("gu category ids exceeded the reserved range")
        conn.execute(
            CATEGORY_INSERT,
            (
                category_id, parent_id, sequence, lang_name, english_name,
                extra.get("audio_url"), extra.get("video_url"), extra.get("duas_url"),
                extra.get("local_audio_url"), extra.get("local_video_url"),
                extra.get("is_trans", 0),
                extra.get("related1"), extra.get("related2"),
                extra.get("notify_hijri_date"),
                extra.get("label1"), extra.get("label2"),
                is_last_level, "gu", None,
            ),
        )
        categories_cache[key] = category_id
        entity_map.add(
            "legacy", "category",
            "{}|{}|{}".format(parent_id, lang_name, english_name),
            "gu", "categories", category_id,
        )
        return category_id

    for row in src.execute(select):
        level1 = (row["level1"] or "").strip()
        level2 = (row["level2"] or "").strip()
        level3 = (row["level3"] or "").strip()
        title = normalize_text(row["Title"], stats)

        if not level1:
            blank_rows += 1
            continue

        legacy_id = to_int(row["id"])
        if legacy_id is None:
            legacy_id = 0

        en1 = (row["en_level1"] or "").strip() if has_en else ""
        en2 = (row["en_level2"] or "").strip() if has_en else ""
        en3 = (row["en_level3"] or "").strip() if has_en else ""

        if level1 not in level1_cache:
            level1_cache[level1] = ensure_category(
                None, level1, en1 or level1,
                next_sequence(("l1",)), 0,
            )
            migrated_categories += 1

        parent_id = level1_cache[level1]

        l2_key = (level1, level2)
        if level2 and l2_key not in level2_cache:
            level2_cache[l2_key] = ensure_category(
                parent_id, level2, en2 or level2,
                next_sequence(("l2", level1)), 0,
                audio_url=normalize_text(row["audioUrl"]) if not level3 else None,
                video_url=normalize_text(row["videoUrl"]) if not level3 else None,
                duas_url=normalize_text(row["duas_url"]) if not level3 else None,
                is_trans=1 if (row["gujArabic"] or row["gujTranslation"]) and not level3 else 0,
            )
            migrated_categories += 1

        if level2:
            parent_id = level2_cache[l2_key]

        if level3:
            l3_key = (level1, level2, level3)
            if l3_key not in level3_cache:
                level3_cache[l3_key] = ensure_category(
                    parent_id, level3, en3 or level3,
                    next_sequence(("l3", level1, level2)), 1,
                    audio_url=normalize_text(row["audioUrl"]),
                    video_url=normalize_text(row["videoUrl"]),
                    duas_url=normalize_text(row["duas_url"]),
                    is_trans=1 if (row["gujArabic"] or row["gujTranslation"]) else 0,
                )
                migrated_categories += 1
            content_category_id = level3_cache[l3_key]
        else:
            content_category_id = parent_id

        arabic = normalize_text(row["gujArabic"], stats)
        transliteration = normalize_text(row["gujTransliteration"], stats)
        translation = normalize_text(row["gujTranslation"], stats)

        if not any((title, arabic, transliteration, translation)):
            continue

        if legacy_id and legacy_id not in used_ids:
            new_id = legacy_id
            used_ids.add(legacy_id)
        elif legacy_id:
            duplicate_ids += 1
            while overflow_next in used_ids:
                overflow_next += 1
            new_id = overflow_next
            used_ids.add(new_id)
            overflow_next += 1
        else:
            duplicate_ids += 1
            while overflow_next in used_ids:
                overflow_next += 1
            new_id = overflow_next
            used_ids.add(new_id)
            overflow_next += 1

        if new_id > GU_ITEM_LIMIT:
            raise RuntimeError("gu item ids exceeded the reserved range")

        item_sequence = conn.execute(
            "SELECT COALESCE(MAX(sequence), 0) FROM item_translations WHERE category_id = ?",
            (content_category_id,),
        ).fetchone()[0] + 1

        conn.execute(
            ITEM_INSERT,
            (
                new_id, content_category_id, item_sequence, title,
                arabic, transliteration, translation, None, 1,
            ),
        )
        conn.execute(
            """
            INSERT OR REPLACE INTO legacy_bookmark_map
                (source_table, legacy_id, new_category_id, new_item_id, legacy_title)
            VALUES ('v2', ?, ?, ?, ?)
            """,
            (legacy_id, content_category_id, new_id, title or level3 or level2 or level1),
        )
        entity_map.add(
            "legacy", "item", legacy_id, "gu", "item_translations", new_id,
            content_hash(title, arabic, transliteration, translation),
        )
        migrated_items += 1

    stats["categories"] = migrated_categories
    stats["items"] = migrated_items
    stats["duplicate_ids"] = duplicate_ids
    stats["blank_rows"] = blank_rows


def _legacy_quran(conn, src, run_id, stats, entity_map):
    rows = src.execute(
        """
        SELECT id, sura_id, ayat_no, ayat_ar, ayat_guj, transliteration,
               sura_name_guj, sura_name_ar, ayat_sajda, juz_no, ruku_no, page_no,
               sura_type, sura_ayat, surawise_audio, video
        FROM quran_final
        ORDER BY CAST(sura_id AS INTEGER), CAST(ayat_no AS INTEGER)
        """
    )

    sura_cache: dict = {}
    ayat_id = 0
    migrated = 0

    for row in rows:
        sura_id = to_int(row["sura_id"]) or 0
        ayat_no = to_int(row["ayat_no"]) or 0
        ayat_id += 1

        if sura_id not in sura_cache:
            sura_cache[sura_id] = {
                "name_ar": normalize_text(row["sura_name_ar"]),
                "name_guj": normalize_text(row["sura_name_guj"]) or "Sura {}".format(sura_id),
                "type": normalize_text(row["sura_type"]),
                "total": to_int(row["sura_ayat"]),
                "audio": normalize_text(row["surawise_audio"]),
                "video": normalize_text(row["video"]),
            }

        sura = sura_cache[sura_id]
        conn.execute(
            """
            INSERT INTO quran
                (ayat_id, sura_id, ayat_no, arabic, is_sajda, juz_no, ruku_no,
                 page_no, sura_name_ar, sura_name_guj, sura_type, total_ayat,
                 audio_url, video_url, sequence, is_visible)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)
            """,
            (
                ayat_id, sura_id, ayat_no,
                normalize_text(row["ayat_ar"]),
                to_bool_int(row["ayat_sajda"]),
                to_int(row["juz_no"]), to_int(row["ruku_no"]), to_int(row["page_no"]),
                sura["name_ar"], sura["name_guj"], sura["type"], sura["total"],
                sura["audio"], sura["video"], ayat_no,
            ),
        )
        conn.execute(
            """
            INSERT INTO quran_translations
                (ayat_id, language_code, translation, transliteration, is_visible)
            VALUES (?, 'gu', ?, ?, 1)
            """,
            (
                ayat_id,
                normalize_text(row["ayat_guj"], stats),
                normalize_text(row["transliteration"], stats),
            ),
        )
        legacy_id = to_int(row["id"]) or 0
        conn.execute(
            """
            INSERT OR REPLACE INTO legacy_bookmark_map
                (source_table, legacy_id, new_category_id, new_item_id, legacy_title)
            VALUES ('quran_final', ?, NULL, ?, ?)
            """,
            (legacy_id, ayat_id, "Sura {} Ayat {}".format(sura_id, ayat_no)),
        )
        entity_map.add("legacy", "ayah", legacy_id, "gu", "quran", ayat_id)
        migrated += 1

    stats["quran"] = migrated


def _legacy_events(conn, src, run_id, stats, entity_map):
    migrated = 0
    skipped = 0
    group_id = 0

    for row in src.execute(
        """
        SELECT rowid AS rid, date, date_long, event, color, deeplink_id_text,
               link_type, deeplink_id, event_type
        FROM events
        ORDER BY date
        """
    ):
        title = normalize_text(row["event"], stats)
        if not title:
            skipped += 1
            continue

        group_id += 1
        migrated += 1
        cursor = conn.execute(
            """
            INSERT INTO events
                (event_group_id, hijri_date, date_long, color, event_type,
                 deeplink_id, deeplink_id_text, link_type, sequence,
                 language_code, title, description, is_visible)
            VALUES (?,?,?,?,?,?,?,?,?, 'gu', ?, NULL, 1)
            """,
            (
                group_id,
                normalize_text(row["date"]),
                normalize_text(row["date_long"]),
                normalize_text(row["color"]),
                normalize_text(row["event_type"]),
                normalize_text(row["deeplink_id"]),
                normalize_text(row["deeplink_id_text"]),
                normalize_text(row["link_type"]),
                migrated,
                title,
            ),
        )
        entity_map.add("legacy", "event", row["rid"], "gu", "events", cursor.lastrowid)

    stats["events"] = migrated
    stats["events_skipped"] = skipped


# =============================================================================
# Divine Pearl import
# =============================================================================

def _dp_name(row, language: str):
    if language == "en":
        return row["name"]
    key = "{}_name".format(language)
    value = row[key] if key in row.keys() else None
    return value if (value or "").strip() else row["name"]


def _dp_flag(row, language: str) -> int:
    if language == "en":
        return to_bool_int(row["isTrans"])
    key = "{}_isTrans".format(language)
    return to_bool_int(row[key] if key in row.keys() else None)


def import_divine_pearl(conn, path: Path, run_id: int, stats: dict,
                        entity_map: EntityMapWriter,
                        show_untranslated: bool = False) -> None:
    src = open_source(path)
    try:
        context = _dp_categories(conn, src, run_id, stats, entity_map)
        _dp_items(conn, src, context, run_id, stats, entity_map, show_untranslated)
    finally:
        src.close()


def _dp_categories(conn, src, run_id, stats, entity_map):
    rows = list(src.execute("SELECT * FROM Category ORDER BY id"))

    by_code: dict = defaultdict(list)
    skipped_no_code = 0
    for row in rows:
        code = (row["code"] or "").strip()
        if not code:
            skipped_no_code += 1
            continue
        by_code[code].append(row)

    # Divine Pearl marks a handful of categories with parentCode "0" instead
    # of a real code. Recover them by matching the longest code prefix against
    # the genuine roots (sahifa_m_* -> sahifa_mahdi).
    root_codes = {
        (row["code"] or "").strip()
        for row in rows
        if not (row["parentCode"] or "").strip()
    }

    def infer_parent(code: str):
        best, best_length = None, 0
        for root in root_codes:
            if root == code:
                continue
            length = 0
            for left, right in zip(root, code):
                if left != right:
                    break
                length += 1
            if length >= 6 and length > best_length:
                best, best_length = root, length
        return best

    resolved_parent: dict = {}
    codes_with_children: set = set()
    inferred_by_prefix = 0
    unresolved = 0

    for row in rows:
        code = (row["code"] or "").strip()
        if not code:
            continue
        raw_parent = (row["parentCode"] or "").strip()
        parent = raw_parent

        if raw_parent == "0":
            parent = infer_parent(code) or ""
            if parent:
                inferred_by_prefix += 1
            else:
                unresolved += 1
        elif raw_parent and raw_parent not in by_code:
            parent = ""
            unresolved += 1

        resolved_parent[int(row["id"])] = parent
        if parent:
            codes_with_children.add(parent)

    codes_with_items = {
        (row["categoryCode"] or "").strip()
        for row in src.execute("SELECT DISTINCT categoryCode FROM Item")
    }

    # One canonical row per (code, language) holds the items; the other copies
    # of the same code point at it through content_source_id.
    canonical: dict = {}
    for code, group in by_code.items():
        for language in DP_LANGUAGES:
            def score(row, language=language):
                own = (_dp_name(row, language) or "").strip()
                filled = sum(
                    1 for lang in DP_LANGUAGES
                    if (_dp_name(row, lang) or "").strip()
                )
                # Prefer a copy that actually carries this language, then the
                # one with the most translations, then the original source id.
                return (1 if own else 0, filled, -int(row["id"]))

            canonical[(code, language)] = max(group, key=score)

    duplicate_codes = sum(1 for group in by_code.values() if len(group) > 1)
    duplicate_rows = sum(len(group) - 1 for group in by_code.values())

    category_rows = []
    target_ids: dict = {}

    for language in DP_LANGUAGES:
        index = DP_LANG_INDEX[language]
        base = DP_CATEGORY_BASE + index * DP_LANGUAGE_STRIDE

        for row in rows:
            code = (row["code"] or "").strip()
            if not code:
                continue

            target_id = base + int(row["id"])
            target_ids[(language, int(row["id"]))] = target_id

            parent_code = resolved_parent[int(row["id"])]
            if parent_code and parent_code in by_code:
                parent_row = min(by_code[parent_code], key=lambda r: int(r["id"]))
                parent_id = base + int(parent_row["id"])
            else:
                parent_id = None

            canonical_row = canonical[(code, language)]
            if int(canonical_row["id"]) == int(row["id"]):
                content_source_id = None
            else:
                content_source_id = base + int(canonical_row["id"])

            has_items = code in codes_with_items
            category_rows.append((
                target_id,
                parent_id,
                0,
                normalize_text(_dp_name(row, language), stats),
                normalize_text(row["name"], stats),
                normalize_text(row["onlineMp3"]),
                None,
                None,
                normalize_text(row["localMp3"]),
                None,
                1 if has_items else _dp_flag(row, language),
                None,
                None,
                None,
                None,
                None,
                0 if code in codes_with_children else 1,
                language,
                content_source_id,
            ))

    # Deterministic sequence: source order inside each parent.
    grouped: dict = defaultdict(list)
    for row in category_rows:
        grouped[(row[17], row[1])].append(row[0])
    sequence_by_id = {}
    for ids in grouped.values():
        for position, target_id in enumerate(sorted(ids), start=1):
            sequence_by_id[target_id] = position

    final_rows = [
        (row[0], row[1], sequence_by_id[row[0]]) + row[3:]
        for row in category_rows
    ]

    conn.executemany(CATEGORY_INSERT, final_rows)

    for row in final_rows:
        entity_map.add(
            "divine_pearl", "category", row[0] - DP_CATEGORY_BASE - DP_LANG_INDEX[row[17]] * DP_LANGUAGE_STRIDE,
            row[17], "categories", row[0], content_hash(row[3], row[4]),
        )

    stats["categories"] = len(final_rows)
    stats["duplicate_codes"] = duplicate_codes
    stats["duplicate_rows"] = duplicate_rows
    stats["inferred_parents"] = inferred_by_prefix
    stats["unresolved_parents"] = unresolved
    stats["skipped_categories_without_code"] = skipped_no_code

    if skipped_no_code:
        stats.setdefault("warnings", []).append(
            "{} skipped because they had an empty code".format(
                plural(skipped_no_code, "Divine Pearl category", "Divine Pearl categories")
            )
        )
    if inferred_by_prefix:
        stats.setdefault("warnings", []).append(
            "{} had parentCode '0'; attached by code prefix".format(
                plural(inferred_by_prefix, "Divine Pearl category", "Divine Pearl categories")
            )
        )
    if unresolved:
        stats.setdefault("warnings", []).append(
            "{} had no resolvable parent; attached to the root".format(
                plural(unresolved, "Divine Pearl category", "Divine Pearl categories")
            )
        )

    return {
        "by_code": by_code,
        "canonical": canonical,
        "target_ids": target_ids,
    }


def _dp_items(conn, src, context, run_id, stats, entity_map,
              show_untranslated: bool = False):
    by_code = context["by_code"]
    canonical = context["canonical"]
    target_ids = context["target_ids"]

    counts = {language: 0 for language in DP_LANGUAGES}
    hidden = {language: 0 for language in DP_LANGUAGES}
    missing_category = 0
    batch = []

    for row in src.execute("SELECT * FROM Item ORDER BY id"):
        code = (row["categoryCode"] or "").strip()
        if not code or code not in by_code:
            missing_category += 1
            continue

        source_id = int(row["id"])
        arabic = normalize_text(row["arabic"], stats) or normalize_text(row["ar_content"], stats)
        english_translation = normalize_text(row["translation"], stats) or normalize_text(row["content"], stats)
        source_visible = to_bool_int(row["isVisible"], 1)
        quote_sequence = to_int(row["quoteId"]) or 0
        digest = content_hash(arabic, english_translation, row["ur_translation"], row["az_translation"])

        for language in DP_LANGUAGES:
            index = DP_LANG_INDEX[language]
            canonical_row = canonical[(code, language)]
            category_id = target_ids[(language, int(canonical_row["id"]))]
            target_id = DP_ITEM_BASE + index * DP_LANGUAGE_STRIDE + source_id

            if language == "en":
                translation = english_translation
                transliteration = normalize_text(row["transliteration"], stats)
            else:
                translation = normalize_text(row["{}_translation".format(language)], stats)
                if translation is None:
                    translation = normalize_text(row["{}_content".format(language)], stats)
                transliteration = normalize_text(
                    row["{}_transliteration".format(language)], stats
                )

            # An item is only meaningful in a language when that language has
            # text. English also counts Arabic-only entries, which are real
            # content; the other trees would otherwise show blank rows.
            has_text = bool(translation or transliteration)
            if language == "en" and arabic:
                has_text = True
            visible = source_visible if (show_untranslated or has_text) else 0
            if visible == 0:
                hidden[language] += 1

            batch.append((
                target_id, category_id, quote_sequence, None,
                arabic, transliteration, translation, english_translation, visible,
            ))
            counts[language] += 1
            entity_map.add(
                "divine_pearl", "item", source_id, language,
                "item_translations", target_id, digest,
            )

            if len(batch) >= 20000:
                conn.executemany(ITEM_INSERT, batch)
                batch = []

    if batch:
        conn.executemany(ITEM_INSERT, batch)

    stats["items"] = counts
    stats["items_total"] = sum(counts.values())
    stats["items_hidden_untranslated"] = hidden
    stats["items_missing_category"] = missing_category

    if missing_category:
        stats.setdefault("warnings", []).append(
            "{} skipped because their category code does not exist".format(
                plural(missing_category, "Divine Pearl item")
            )
        )


# =============================================================================
# metadata, validation, report
# =============================================================================

def record_source(conn, source_name: str, source: dict, run_id: int,
                  stats: dict, started_at: str) -> None:
    conn.execute(
        """
        INSERT INTO import_run
            (source, version, checksum, started_at, finished_at, status, stats_json)
        VALUES (?,?,?,?,?, 'ok', ?)
        """,
        (
            source_name,
            source.get("version"),
            source.get("checksum"),
            started_at,
            utcnow(),
            json.dumps(stats, ensure_ascii=False, default=str),
        ),
    )
    conn.execute(
        """
        INSERT OR REPLACE INTO source_state
            (source, current_version, checksum, source_url, last_run_id, last_imported_at)
        VALUES (?,?,?,?,?,?)
        """,
        (
            source_name,
            source.get("version"),
            source.get("checksum"),
            source.get("url"),
            run_id,
            utcnow(),
        ),
    )


def read_source_state(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        conn = sqlite3.connect("file:{}?mode=ro".format(path), uri=True)
        try:
            rows = conn.execute("SELECT source, checksum, current_version FROM source_state")
            return {row[0]: {"checksum": row[1], "version": row[2]} for row in rows}
        finally:
            conn.close()
    except sqlite3.Error:
        return {}


LANE_LANGUAGES = {
    "gu": ("gu",),
    "dp": tuple(DP_LANGUAGES),
}


def language_digest(conn, code: str) -> str:
    """Stable content hash of one language slice.

    A lane update must not move any other language; main() compares these
    digests before/after and fails the build when one changes.
    """
    digest = hashlib.sha256()
    for row in conn.execute(
        "SELECT id, parent_id, sequence, lang_name, english_name, audio_url, "
        "video_url, duas_url, local_audio_url, local_video_url, is_trans, "
        "related1, related2, notify_hijri_date, label1, label2, is_last_level, "
        "content_source_id FROM categories WHERE language_code = ? ORDER BY id",
        (code,),
    ):
        digest.update(repr(row).encode("utf-8"))
    for row in conn.execute(
        "SELECT i.id, i.category_id, i.sequence, i.language_title, i.arabic, "
        "i.translation, i.transliteration, i.is_visible, i.english "
        "FROM item_translations i JOIN categories c ON c.id = i.category_id "
        "WHERE c.language_code = ? ORDER BY i.id",
        (code,),
    ):
        digest.update(repr(row).encode("utf-8"))
    if code == "gu":
        for table in ("quran", "quran_translations", "events", "legacy_bookmark_map"):
            for row in conn.execute("SELECT * FROM {} ORDER BY rowid".format(table)):
                digest.update(repr(row).encode("utf-8"))
    return digest.hexdigest()


def clear_lane(conn, lane: str) -> None:
    """Delete exactly one language slice (and its bookkeeping) before rebuilding."""
    languages = LANE_LANGUAGES[lane]
    in_clause = "({})".format(",".join("?" for _ in languages))
    conn.execute(
        "DELETE FROM item_translations WHERE category_id IN "
        "(SELECT id FROM categories WHERE language_code IN {})".format(in_clause),
        languages,
    )
    conn.execute(
        "DELETE FROM categories WHERE language_code IN {}".format(in_clause),
        languages,
    )
    if lane == "gu":
        for table in ("legacy_bookmark_map", "events", "quran_translations", "quran"):
            conn.execute("DELETE FROM {}".format(table))
    source = "legacy" if lane == "gu" else "divine_pearl"
    for table in ("source_entity_map", "source_state", "import_run"):
        conn.execute("DELETE FROM {} WHERE source = ?".format(table), (source,))


def validate(conn, stats, legacy_enabled: bool) -> list:
    checks = []

    def check(name, ok, detail=""):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    language_count = conn.execute("SELECT count(*) FROM languages").fetchone()[0]
    check("five languages present", language_count == 5, "{} rows".format(language_count))

    for code in ("gu", "en", "ur", "ro", "az"):
        count = conn.execute(
            "SELECT count(*) FROM categories WHERE language_code = ?", (code,)
        ).fetchone()[0]
        if code == "gu" and not legacy_enabled:
            check("categories for gu (skipped)", True, "legacy import disabled")
        else:
            check("categories for {}".format(code), count > 0, "{} rows".format(count))

    dangling = conn.execute(
        """
        SELECT count(*) FROM categories c
        WHERE c.parent_id IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM categories p WHERE p.id = c.parent_id)
        """
    ).fetchone()[0]
    check("no dangling parent_id", dangling == 0, "{} rows".format(dangling))

    unreachable = conn.execute(
        """
        WITH RECURSIVE tree(id, depth) AS (
            SELECT id, 0 FROM categories WHERE parent_id IS NULL
            UNION ALL
            SELECT c.id, tree.depth + 1
            FROM categories c
            JOIN tree ON c.parent_id = tree.id
            WHERE tree.depth < 200
        )
        SELECT count(*) FROM categories WHERE id NOT IN (SELECT id FROM tree)
        """
    ).fetchone()[0]
    check("no cycles, every category reachable", unreachable == 0,
          "{} unreachable".format(unreachable))

    orphan_items = conn.execute(
        """
        SELECT count(*) FROM item_translations i
        WHERE NOT EXISTS (SELECT 1 FROM categories c WHERE c.id = i.category_id)
        """
    ).fetchone()[0]
    check("items reference real categories", orphan_items == 0,
          "{} orphans".format(orphan_items))

    quran_count = conn.execute("SELECT count(*) FROM quran").fetchone()[0]
    translation_count = conn.execute("SELECT count(*) FROM quran_translations").fetchone()[0]
    if legacy_enabled:
        check("quran has {} ayat".format(EXPECTED_QURAN_AYAT),
              quran_count == EXPECTED_QURAN_AYAT, "{} rows".format(quran_count))
        check("quran_translations matches quran",
              translation_count == quran_count,
              "{} vs {}".format(translation_count, quran_count))

    broken_sources = conn.execute(
        """
        SELECT count(*) FROM categories c
        WHERE c.content_source_id IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM categories s WHERE s.id = c.content_source_id)
        """
    ).fetchone()[0]
    check("content_source_id targets exist", broken_sources == 0,
          "{} broken".format(broken_sources))

    duplicate_targets = conn.execute(
        """
        SELECT count(*) FROM (
            SELECT source, entity, source_key, language_code, count(*) AS n
            FROM source_entity_map
            GROUP BY source, entity, source_key, language_code
            HAVING n > 1
        )
        """
    ).fetchone()[0]
    check("source_entity_map has no duplicates", duplicate_targets == 0,
          "{} duplicate keys".format(duplicate_targets))

    return checks


def build_report(conn, out_path: Path, sources: dict, stats: dict,
                 checks: list, duration: float) -> dict:
    by_language = {}
    for language in ("gu", "en", "ur", "ro", "az"):
        categories = conn.execute(
            "SELECT count(*) FROM categories WHERE language_code = ?", (language,)
        ).fetchone()[0]
        items = conn.execute(
            """
            SELECT count(*) FROM item_translations i
            JOIN categories c ON c.id = i.category_id
            WHERE c.language_code = ?
            """,
            (language,),
        ).fetchone()[0]
        by_language[language] = {
            "categories": categories,
            "items": items,
            "content_hash": language_digest(conn, language),
        }

    tables = {}
    for table in ("languages", "categories", "item_translations", "events",
                  "quran", "quran_translations", "legacy_bookmark_map",
                  "source_state", "import_run", "source_entity_map"):
        tables[table] = conn.execute("SELECT count(*) FROM {}".format(table)).fetchone()[0]

    # A lane run only imports one source; fill in the other from source_state
    # so the report always describes the whole database.
    combined_sources = {
        name: {
            "version": source.get("version"),
            "checksum": source.get("checksum"),
            "url": source.get("url"),
            "path": str(source.get("path")) if source.get("path") else None,
        }
        for name, source in sources.items()
    }
    for name, version, checksum, url in conn.execute(
        "SELECT source, current_version, checksum, source_url FROM source_state"
    ):
        combined_sources.setdefault(name, {
            "version": version,
            "checksum": checksum,
            "url": url,
            "path": None,
        })

    return {
        "generated_at": utcnow(),
        "duration_seconds": round(duration, 2),
        "output": str(out_path),
        "size_bytes": out_path.stat().st_size if out_path.exists() else None,
        "sources": combined_sources,
        "tables": tables,
        "by_language": by_language,
        "stats": stats,
        "validation": {
            "ok": all(check["ok"] for check in checks),
            "checks": checks,
        },
    }


def print_summary(report: dict) -> None:
    print()
    print("  Build summary")
    print("  " + "-" * 62)
    print("  {:<20} {:>12} {:>12}".format("language", "categories", "items"))
    for language, counts in report["by_language"].items():
        print("  {:<20} {:>12,} {:>12,}".format(
            language, counts["categories"], counts["items"]))
    print("  " + "-" * 62)
    print("  {:<20} {:>12,}".format("total categories",
                                    report["tables"]["categories"]))
    print("  {:<20} {:>12,}".format("total items",
                                    report["tables"]["item_translations"]))
    print("  {:<20} {:>12,}".format("quran ayat", report["tables"]["quran"]))
    print("  {:<20} {:>12,}".format("events", report["tables"]["events"]))
    print()

    warnings = report["stats"].get("warnings", [])
    if warnings:
        print("  Warnings")
        for warning in warnings:
            print("    - {}".format(warning))
        print()

    failed = [c for c in report["validation"]["checks"] if not c["ok"]]
    if failed:
        print("  Validation FAILED")
        for check in failed:
            print("    x {} ({})".format(check["check"], check["detail"]))
    else:
        print("  Validation passed ({} checks)".format(
            len(report["validation"]["checks"])))
    print()


# =============================================================================
# main
# =============================================================================

def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Build a combined 5-language database from Divine Pearl + the mobile Gujarati database.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--divine-pearl",
        default=str(DEFAULT_DIVINE_PEARL),
        help="Divine Pearl SQLite file (default: %(default)s)",
    )
    parser.add_argument(
        "--legacy",
        default="auto",
        help="'auto' to use mobile/database/database.sqlite (or the newest mobile release), a file path, or 'skip'",
    )
    parser.add_argument(
        "--out",
        default=str(DEFAULT_BUILD_DIR / "combined.sqlite"),
        help="output database (default: %(default)s)",
    )
    parser.add_argument(
        "--update",
        choices=("all", "gu", "dp"),
        default="all",
        help="all = rebuild both sources (default); gu = refresh only the Gujarati "
             "slice; dp = refresh only the Divine Pearl languages, keeping Gujarati",
    )
    parser.add_argument(
        "--base",
        default=None,
        help="existing combined database to copy the untouched languages from "
             "(default: --out; required for --update gu/dp)",
    )
    parser.add_argument(
        "--report",
        default=None,
        help="JSON report path (default: <out>-report.json)",
    )
    parser.add_argument(
        "--cache-dir",
        default=str(DEFAULT_CACHE_DIR),
        help="where downloaded legacy releases are cached (default: %(default)s)",
    )
    parser.add_argument("--force", action="store_true",
                        help="rebuild even when both source checksums are unchanged")
    parser.add_argument("--no-fetch", action="store_true",
                        help="never touch the network; use the cache or --legacy <path>")
    parser.add_argument("--no-entity-map", action="store_true",
                        help="skip source_entity_map (smaller, faster output)")
    parser.add_argument("--show-untranslated", action="store_true",
                        help="keep items visible even when that language has no text "
                             "(default: hide them in ur/ro/az, keep Arabic-only en items)")
    parser.add_argument("--no-strict", action="store_true",
                        help="write the database even when validation fails")
    parser.add_argument("--keep-temp", action="store_true",
                        help="keep the temporary build file on failure")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    started = utcnow()
    started_clock = datetime.now(timezone.utc)
    args = parse_args(argv)
    lane = args.update

    out_path = Path(args.out).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    report_path = (
        Path(args.report).expanduser().resolve()
        if args.report
        else out_path.with_name(out_path.stem + "-report.json")
    )
    cache_dir = Path(args.cache_dir).expanduser().resolve()
    base_path = Path(args.base).expanduser().resolve() if args.base else out_path

    if lane != "all" and not base_path.exists():
        print("error: --update {} needs an existing combined database; "
              "pass --base <path>".format(lane))
        return 2

    divine_pearl = None
    dp_checksum = None
    if lane in ("all", "dp"):
        divine_pearl = Path(args.divine_pearl).expanduser().resolve()
        if not divine_pearl.exists():
            print("error: Divine Pearl database not found: {}".format(divine_pearl))
            return 2
        dp_checksum = sha256_file(divine_pearl)

    print()
    print("  dp-dna-combined")
    print("  " + "=" * 62)
    print("  update lane  : {}".format(lane))
    if divine_pearl:
        print("  divine pearl : {}".format(divine_pearl))
        print("  sha256       : {}".format(dp_checksum[:16]))
    if lane == "dp":
        print("  gujarati     : preserved from {}".format(base_path.name))

    legacy = None
    if lane in ("all", "gu"):
        print("  legacy       : {}".format(args.legacy))
        try:
            legacy = resolve_legacy(
                args.legacy, cache_dir,
                allow_network=not args.no_fetch,
                log=print,
            )
        except Exception as exc:  # noqa: BLE001
            print("error: {}".format(exc))
            return 2
        if lane == "gu" and not legacy:
            print("error: --update gu needs a legacy source; 'skip' cannot refresh Gujarati")
            return 2

    sources = {}
    if divine_pearl:
        sources["divine_pearl"] = {"path": divine_pearl, "checksum": dp_checksum,
                                   "version": "file", "url": None}
    if legacy:
        sources["legacy"] = legacy

    # --- change detection ----------------------------------------------------
    if base_path.exists() and not args.force:
        previous = read_source_state(base_path)
        if lane == "gu":
            unchanged = previous.get("legacy", {}).get("checksum") == legacy["checksum"]
        elif lane == "dp":
            unchanged = previous.get("divine_pearl", {}).get("checksum") == dp_checksum
        else:
            unchanged = previous.get("divine_pearl", {}).get("checksum") == dp_checksum
            if legacy:
                unchanged = unchanged and (
                    previous.get("legacy", {}).get("checksum") == legacy["checksum"]
                )
        if unchanged:
            print()
            print("  No source changes detected - {} is already up to date.".format(
                base_path.name))
            print("  Use --force to rebuild anyway.")
            print()
            # Exit 3 lets CI skip the publish steps without treating it as an error.
            return 3

    # --- build ---------------------------------------------------------------
    temp_path = out_path.with_name(out_path.name + ".tmp")
    if temp_path.exists():
        temp_path.unlink()

    before_digests = {}
    if lane == "all":
        conn = sqlite3.connect(temp_path)
        conn.execute("PRAGMA journal_mode = MEMORY")
        conn.execute("PRAGMA synchronous = OFF")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.executescript(SCHEMA_SQL)

        for language_id, code, name, is_rtl in LANGUAGES:
            conn.execute(
                "INSERT INTO languages (id, code, name, is_rtl) VALUES (?,?,?,?)",
                (language_id, code, name, is_rtl),
            )
    else:
        # Start from a clean copy of the current combined database, then rebuild
        # only the requested slice. The other languages are never re-imported.
        base_conn = sqlite3.connect(
            "file:{}?mode=ro".format(base_path), uri=True)
        try:
            base_conn.execute("VACUUM INTO ?", (str(temp_path),))
        finally:
            base_conn.close()
        conn = sqlite3.connect(temp_path)
        conn.execute("PRAGMA journal_mode = MEMORY")
        conn.execute("PRAGMA synchronous = OFF")
        conn.execute("PRAGMA temp_store = MEMORY")
        untouched = [
            code for code in ("gu", "en", "ur", "ro", "az")
            if code not in LANE_LANGUAGES[lane]
        ]
        before_digests = {code: language_digest(conn, code) for code in untouched}
        clear_lane(conn, lane)
        conn.commit()

    stats = {
        "divine_pearl": {},
        "legacy": {},
        "warnings": [],
    }
    entity_map = EntityMapWriter(conn, run_id=1, enabled=not args.no_entity_map)

    try:
        if legacy:
            print()
            print("  Importing legacy (gu) ...")
            legacy_run = conn.execute(
                "INSERT INTO import_run (source, version, checksum, started_at, status) "
                "VALUES ('legacy', ?, ?, ?, 'running')",
                (legacy.get("version"), legacy.get("checksum"), started),
            ).lastrowid
            entity_map.run_id = legacy_run
            import_legacy(conn, legacy, legacy_run, stats["legacy"], entity_map)
            record_source(conn, "legacy", legacy, legacy_run, stats["legacy"], started)
            print("    categories {:,} | items {:,} | quran {:,} | events {:,}".format(
                stats["legacy"].get("categories", 0),
                stats["legacy"].get("items", 0),
                stats["legacy"].get("quran", 0),
                stats["legacy"].get("events", 0),
            ))
            if stats["legacy"].get("duplicate_ids"):
                stats["warnings"].append(
                    "{} reused an id and were assigned overflow ids".format(
                        plural(stats["legacy"]["duplicate_ids"], "legacy v2 row")
                    )
                )
            if stats["legacy"].get("blank_rows"):
                stats["warnings"].append(
                    "{} skipped: no level1".format(
                        plural(stats["legacy"]["blank_rows"], "legacy v2 row")
                    )
                )
            if stats["legacy"].get("events_skipped"):
                stats["warnings"].append(
                    "{} skipped: empty event title".format(
                        plural(stats["legacy"]["events_skipped"], "legacy event")
                    )
                )

        if lane in ("all", "dp"):
            print()
            print("  Importing Divine Pearl (en/ur/ro/az) ...")
            dp_run = conn.execute(
                "INSERT INTO import_run (source, version, checksum, started_at, status) "
                "VALUES ('divine_pearl', 'file', ?, ?, 'running')",
                (dp_checksum, started),
            ).lastrowid
            entity_map.run_id = dp_run
            import_divine_pearl(
                conn, divine_pearl, dp_run, stats["divine_pearl"], entity_map,
                show_untranslated=args.show_untranslated,
            )
            record_source(
                conn, "divine_pearl",
                {"version": "file", "checksum": dp_checksum, "url": None},
                dp_run, stats["divine_pearl"], started,
            )
            stats["warnings"].extend(stats["divine_pearl"].get("warnings", []))
            print("    categories {:,} | items {:,}".format(
                stats["divine_pearl"].get("categories", 0),
                stats["divine_pearl"].get("items_total", 0),
            ))

        entity_map.flush()
        conn.commit()

        checks = validate(conn, stats,
                          legacy_enabled=bool(legacy) or lane == "dp")

        if lane != "all":
            untouched = [
                code for code in ("gu", "en", "ur", "ro", "az")
                if code not in LANE_LANGUAGES[lane]
            ]
            after = {code: language_digest(conn, code) for code in untouched}
            moved = [code for code in untouched
                     if after[code] != before_digests[code]]
            checks.append({
                "check": "untouched languages unchanged",
                "ok": not moved,
                "detail": ("{} languages byte-identical".format(len(untouched))
                           if not moved else "changed: " + ", ".join(moved)),
            })
        conn.commit()

        elapsed = (datetime.now(timezone.utc) - started_clock).total_seconds()
        report = build_report(conn, out_path, sources, stats, checks, elapsed)
        report["update_lane"] = lane

        if not report["validation"]["ok"] and not args.no_strict:
            conn.close()
            if not args.keep_temp:
                temp_path.unlink(missing_ok=True)
            print_summary(report)
            print("  Validation failed; {} was not written.".format(out_path.name))
            print("  Re-run with --no-strict to keep the build for inspection.")
            print()
            return 1

        conn.execute("PRAGMA optimize")
        conn.commit()
        conn.close()

        os.replace(temp_path, out_path)
        report["size_bytes"] = out_path.stat().st_size
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )

        print_summary(report)
        print("  database : {} ({:.1f} MB)".format(
            out_path, out_path.stat().st_size / (1024 * 1024)))
        print("  report   : {}".format(report_path))
        print("  took     : {:.1f}s".format(elapsed))
        print()
        return 0

    except Exception:
        conn.close()
        if not args.keep_temp:
            temp_path.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    sys.exit(main())
