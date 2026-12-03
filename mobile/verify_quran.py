#!/usr/bin/env python3
"""Validate a schema v4 Quran database.

Modes:
  verify_quran.py database.sqlite                 full build (with tafsir)
  verify_quran.py database-base.sqlite --no-tafsir
  verify_quran.py quran_tafsir.sqlite --tafsir-only

Pass --legacy <v2.65 database.sqlite> to compare v2/events byte-for-byte and
to check that the compatibility view still matches the legacy columns.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
import zlib

SCHEMA_VERSION = 4
EXPECTED_AYAHS = 6350
EXPECTED_REAL_AYAHS = 6236
EXPECTED_INTROS = 114
EXPECTED_WORDS = 87123
EXPECTED_SEGMENTS = 151793
EXPECTED_TAFSIR_SURAHS = 114
EXPECTED_TAFSIR_AYAHS = 4770
EXPECTED_TAFSIR_ENTRIES = 25272
EXPECTED_ROOTS = 1642
EXPECTED_LEMMAS = 4817
EXPECTED_MASDARS = 172
EXPECTED_CODES = 319

VIEW_COLUMNS = [
    "id", "sura_id", "ayat_no", "ayat_ar", "ayat_guj",
    "transliteration", "ayat_notes", "ayat_search",
    "sura_name_guj", "sura_name_ar", "ayat_sajda", "juz_no",
    "ruku_no", "page_no", "sura_type", "sura_ayat",
    "surawise_audio", "video", "juz_audio_1", "juz_audio_2",
]

# Columns whose values intentionally differ from the v2.65 table:
#   ayat_guj         -> s.json[2] (28 punctuation fixes)
#   transliteration  -> readable Gujarati from s.json[3]
#   sura_name_guj    -> cleaned api_surahs.name_gu (4 names)
# ayat_ar is the exact legacy quran.ayat_ar script stored as arabic_legacy,
# so the view stays byte-identical on that column.
KNOWN_VIEW_CHANGES = {"ayat_guj", "transliteration", "sura_name_guj"}


def check(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(message)


def table_names(con: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view')"
        )
    }


def digest_table(con: sqlite3.Connection, table: str) -> str:
    h = hashlib.sha256()
    for row in con.execute(f"SELECT * FROM {table} ORDER BY rowid"):
        h.update(repr(tuple(row)).encode())
    return h.hexdigest()


def load_meta(con: sqlite3.Connection) -> dict:
    row = con.execute("SELECT id, schema_version, has_tafsir, data FROM q_meta").fetchall()
    check(len(row) == 1, f"q_meta must have exactly 1 row, got {len(row)}")
    check(row[0][0] == 1, f"q_meta.id must be 1, got {row[0][0]}")
    check(row[0][1] == SCHEMA_VERSION, f"q_meta.schema_version must be {SCHEMA_VERSION}, got {row[0][1]}")
    meta = json.loads(row[0][3])
    check(isinstance(meta, dict), "q_meta.data must be a JSON object")
    return {
        "has_tafsir": row[0][2],
        "data": meta,
        "raw": row[0][3],
    }


def decode_words(con: sqlite3.Connection, meta: dict) -> tuple[int, int]:
    roots = meta["root"]
    lemmas = meta["lemma"]
    masdars = meta["code"]["ms"]
    words = 0
    segments = 0
    for (ayah_id, blob) in con.execute(
        "SELECT id, words FROM q_ayah WHERE words IS NOT NULL"
    ):
        check(blob is not None, f"ayah {ayah_id}: empty words blob")
        payload = json.loads(zlib.decompress(blob))
        check(isinstance(payload, list), f"ayah {ayah_id}: words must be a list")
        for word in payload:
            check(len(word) == 4, f"ayah {ayah_id}: word shape {word!r}")
            part, arabic, gloss, segs = word
            check(part in (0, 1, 2), f"ayah {ayah_id}: bad part {part!r}")
            check(isinstance(arabic, str) and arabic, f"ayah {ayah_id}: empty word")
            check(isinstance(gloss, list) and len(gloss) <= 1, f"ayah {ayah_id}: bad gloss {gloss!r}")
            check(isinstance(segs, list), f"ayah {ayah_id}: bad segments")
            for seg in segs:
                check(len(seg) == 5, f"ayah {ayah_id}: segment shape {seg!r}")
                form, flags, root_id, lemma_id, masdar_id = seg
                check(isinstance(form, str), f"ayah {ayah_id}: bad form")
                check(isinstance(flags, int), f"ayah {ayah_id}: bad flags")
                check(root_id is None or str(root_id) in roots, f"ayah {ayah_id}: dangling root {root_id}")
                check(lemma_id is None or str(lemma_id) in lemmas, f"ayah {ayah_id}: dangling lemma {lemma_id}")
                check(masdar_id is None or str(masdar_id) in masdars, f"ayah {ayah_id}: dangling masdar {masdar_id}")
            segments += len(segs)
        words += len(payload)
    return words, segments


def decode_tafsir(con: sqlite3.Connection) -> tuple[int, int]:
    payloads = 0
    entries = 0
    for (surah_id, blob) in con.execute("SELECT surah_id, data FROM q_tafsir ORDER BY surah_id"):
        payload = json.loads(zlib.decompress(blob))
        check(isinstance(payload, dict), f"surah {surah_id}: tafsir payload must be an object")
        for ayah_no, p in payload.items():
            check(ayah_no.isdigit(), f"surah {surah_id}: bad ayah key {ayah_no!r}")
            check(set(p) == {"S", "N", "R", "O", "s", "n", "r", "o", "u", "t"},
                  f"surah {surah_id} ayah {ayah_no}: bad keys {sorted(p)}")
            check(len(p["s"]) == len(p["t"]), f"surah {surah_id} ayah {ayah_no}: s/t length")
            check(len(p["n"]) == len(p["t"]), f"surah {surah_id} ayah {ayah_no}: n/t length")
            check(len(p["r"]) == len(p["t"]), f"surah {surah_id} ayah {ayah_no}: r/t length")
            check(len(p["o"]) == len(p["t"]), f"surah {surah_id} ayah {ayah_no}: o/t length")
            check(len(p["u"]) == len(p["t"]), f"surah {surah_id} ayah {ayah_no}: u/t length")
            for idx in p["s"]:
                check(idx == -1 or 0 <= idx < len(p["S"]), f"surah {surah_id} ayah {ayah_no}: bad s index")
            for idx in p["n"]:
                check(idx == -1 or 0 <= idx < len(p["N"]), f"surah {surah_id} ayah {ayah_no}: bad n index")
            for idx in p["r"]:
                check(idx == -1 or 0 <= idx < len(p["R"]), f"surah {surah_id} ayah {ayah_no}: bad r index")
            for idx in p["o"]:
                check(idx == -1 or 0 <= idx < len(p["O"]), f"surah {surah_id} ayah {ayah_no}: bad o index")
            payloads += 1
            entries += len(p["t"])
    return payloads, entries


def verify_tafsir_only(con: sqlite3.Connection) -> None:
    print("== tafsir-only database ==")
    names = table_names(con)
    check(names == {"q_tafsir"}, f"expected only q_tafsir, got {sorted(names)}")
    check(con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION, "user_version must be 4")
    rows = con.execute("SELECT count(*) FROM q_tafsir").fetchone()[0]
    check(rows == EXPECTED_TAFSIR_SURAHS, f"q_tafsir rows: expected {EXPECTED_TAFSIR_SURAHS}, got {rows}")
    surahs = [r[0] for r in con.execute("SELECT surah_id FROM q_tafsir ORDER BY surah_id")]
    check(surahs == list(range(1, 115)), "q_tafsir must cover surahs 1..114")
    payloads, entries = decode_tafsir(con)
    check(payloads == EXPECTED_TAFSIR_AYAHS, f"tafsir payloads: {payloads}")
    check(entries == EXPECTED_TAFSIR_ENTRIES, f"tafsir entries: {entries}")
    check(con.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "integrity_check failed")
    print(f"  surahs: {rows}, payloads: {payloads:,}, entries: {entries:,}")
    print("  integrity: ok")
    print("\nTafsir database verified.")


def verify_main(con: sqlite3.Connection, no_tafsir: bool, legacy_path: str | None) -> None:
    print("== tables ==")
    names = table_names(con)
    required = {"v2", "events", "q_meta", "q_ayah", "quran_final"}
    if not no_tafsir:
        required.add("q_tafsir")
    missing = required - names
    check(not missing, f"missing: {sorted(missing)}")
    unexpected = names - required - {"q_tafsir"}
    check(not unexpected, f"unexpected tables/views: {sorted(unexpected)}")
    check(
        con.execute("SELECT type FROM sqlite_master WHERE name='quran_final'").fetchone()[0] == "view",
        "quran_final must be a view",
    )
    check(con.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION, "user_version must be 4")

    print("== q_meta ==")
    meta = load_meta(con)
    expected_flag = 0 if no_tafsir else 1
    check(meta["has_tafsir"] == expected_flag, f"has_tafsir: expected {expected_flag}, got {meta['has_tafsir']}")
    data = meta["data"]
    for key in ("schema", "flags", "langs", "word_langs", "content_langs",
                "words_layout", "segment_layout", "code", "root", "lemma",
                "juz_audio", "legacy_sha256", "quran_source_sha256"):
        check(key in data, f"q_meta.data missing {key}")
    check(data["schema"] == SCHEMA_VERSION, "q_meta.data.schema must be 4")
    check(data["langs"] == ["gu"], f"unexpected langs: {data['langs']}")
    check(data["word_langs"] == ["gu"], f"unexpected word_langs: {data['word_langs']}")
    check(data["content_langs"] == [], f"unexpected content_langs: {data['content_langs']}")
    check(len(data["root"]) == EXPECTED_ROOTS, f"roots: {len(data['root'])}")
    check(len(data["lemma"]) == EXPECTED_LEMMAS, f"lemmas: {len(data['lemma'])}")
    check(len(data["code"].get("ms", {})) == EXPECTED_MASDARS, f"masdars: {len(data['code'].get('ms', {}))}")
    code_total = sum(len(v) for v in data["code"].values())
    check(code_total == EXPECTED_CODES, f"code labels: {code_total}")
    check(len(data["juz_audio"]) == 30, f"juz audio: {len(data['juz_audio'])}")
    check(set(data["juz_audio"]) == {str(i) for i in range(1, 31)}, "juz audio must cover 1..30")
    if no_tafsir:
        for key in ("tafsir_surahs", "tafsir_ayahs", "tafsir_entries"):
            check(key not in data, f"base database still has {key}")
    else:
        check(data["tafsir_surahs"] == EXPECTED_TAFSIR_SURAHS, "tafsir_surahs")
        check(data["tafsir_ayahs"] == EXPECTED_TAFSIR_AYAHS, "tafsir_ayahs")
        check(data["tafsir_entries"] == EXPECTED_TAFSIR_ENTRIES, "tafsir_entries")
    print(f"  schema: 4, has_tafsir: {meta['has_tafsir']}, data: {len(meta['raw']):,} bytes")

    print("== counts ==")
    rows = con.execute("SELECT count(*) FROM q_ayah").fetchone()[0]
    check(rows == EXPECTED_AYAHS, f"q_ayah: expected {EXPECTED_AYAHS}, got {rows}")
    intros = con.execute("SELECT count(*) FROM q_ayah WHERE ayah_no=0").fetchone()[0]
    check(intros == EXPECTED_INTROS, f"intros: expected {EXPECTED_INTROS}, got {intros}")
    real = con.execute("SELECT count(*) FROM q_ayah WHERE ayah_no>0").fetchone()[0]
    check(real == EXPECTED_REAL_AYAHS, f"real ayahs: expected {EXPECTED_REAL_AYAHS}, got {real}")
    check(
        con.execute("SELECT count(DISTINCT legacy_id) FROM q_ayah WHERE legacy_id IS NOT NULL").fetchone()[0]
        == EXPECTED_REAL_AYAHS,
        "legacy_id must be unique across real ayahs",
    )
    check(
        con.execute("SELECT count(*) FROM q_ayah WHERE ayah_no=0 AND (surah_name_gu IS NULL OR ayah_count IS NULL OR revelation IS NULL OR audio_url IS NULL)").fetchone()[0]
        == 0,
        "intro rows missing surah metadata",
    )
    check(
        con.execute("SELECT count(*) FROM q_ayah WHERE ayah_no>0 AND (legacy_id IS NULL OR juz IS NULL OR ruku IS NULL OR page IS NULL OR words IS NULL OR translation_gu IS NULL OR arabic_indopak IS NULL OR arabic_uthmani IS NULL OR arabic_legacy IS NULL)").fetchone()[0]
        == 0,
        "real ayah rows missing required values",
    )
    print(f"  q_ayah: {rows:,} ({real:,} ayahs + {intros} intros)")

    if not no_tafsir:
        tafsir_rows = con.execute("SELECT count(*) FROM q_tafsir").fetchone()[0]
        check(tafsir_rows == EXPECTED_TAFSIR_SURAHS, f"q_tafsir rows: {tafsir_rows}")

    print("== words and grammar ==")
    words, segments = decode_words(con, data)
    check(words == EXPECTED_WORDS, f"words: expected {EXPECTED_WORDS}, got {words}")
    check(segments == EXPECTED_SEGMENTS, f"segments: expected {EXPECTED_SEGMENTS}, got {segments}")
    print(f"  words: {words:,}, segments: {segments:,}")

    if not no_tafsir:
        print("== tafsir ==")
        payloads, entries = decode_tafsir(con)
        check(payloads == EXPECTED_TAFSIR_AYAHS, f"tafsir payloads: {payloads}")
        check(entries == EXPECTED_TAFSIR_ENTRIES, f"tafsir entries: {entries}")
        print(f"  payloads: {payloads:,}, entries: {entries:,}")

    print("== compatibility view ==")
    cols = [r[1] for r in con.execute("PRAGMA table_info(quran_final)")]
    check(cols == VIEW_COLUMNS, f"view columns differ: {cols}")
    view_rows = con.execute("SELECT count(*) FROM quran_final").fetchone()[0]
    check(view_rows == EXPECTED_REAL_AYAHS, f"view rows: {view_rows}")
    check(
        con.execute("SELECT count(*) FROM quran_final WHERE video <> ''").fetchone()[0] == 0,
        "video must be empty",
    )
    surah_audio = con.execute("SELECT count(*) FROM quran_final WHERE surawise_audio <> ''").fetchone()[0]
    check(surah_audio == EXPECTED_INTROS, f"surawise_audio rows: {surah_audio}")
    check(
        con.execute("SELECT count(*) FROM quran_final WHERE surawise_audio <> '' AND ayat_no <> '1'").fetchone()[0] == 0,
        "surawise_audio must only be on ayah 1",
    )
    juz_audio = con.execute("SELECT count(*) FROM quran_final WHERE juz_audio_1 <> ''").fetchone()[0]
    check(juz_audio == 30, f"juz_audio_1 rows: {juz_audio}")
    check(
        con.execute("SELECT count(*) FROM quran_final WHERE juz_audio_2 <> ''").fetchone()[0] == 30,
        "juz_audio_2 must cover 30 rows",
    )
    print(f"  columns: 20, rows: {view_rows:,}")

    if legacy_path:
        print("== legacy comparison ==")
        legacy = sqlite3.connect(f"file:{legacy_path}?mode=ro", uri=True)
        legacy.row_factory = sqlite3.Row
        for table in ("v2", "events"):
            check(
                digest_table(con, table) == digest_table(legacy, table),
                f"{table} content differs from the legacy database",
            )
            print(f"  {table}: identical")
        legacy_rows = {
            r["id"]: r for r in legacy.execute("SELECT * FROM quran_final")
        }
        view = {r["id"]: r for r in con.execute("SELECT * FROM quran_final")}
        check(set(legacy_rows) == set(view), "view ids differ from legacy")
        for col in VIEW_COLUMNS:
            diffs = sum(1 for key in legacy_rows if legacy_rows[key][col] != view[key][col])
            if diffs and col not in KNOWN_VIEW_CHANGES:
                raise SystemExit(f"view column {col} differs in {diffs} rows")
            print(f"  {col}: {diffs} diffs" + (" (intentional)" if diffs else ""))
        legacy.close()

    print("== integrity ==")
    check(con.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "integrity_check failed")
    print("  ok")
    print("\nQuran layer verified.")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("db")
    ap.add_argument("--legacy", help="v2.65 database.sqlite for compatibility comparison")
    ap.add_argument("--no-tafsir", action="store_true", help="verify a base database without q_tafsir")
    ap.add_argument("--tafsir-only", action="store_true", help="verify the standalone tafsir database")
    args = ap.parse_args()
    if args.no_tafsir and args.tafsir_only:
        raise SystemExit("choose --no-tafsir or --tafsir-only, not both")

    con = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        if args.tafsir_only:
            verify_tafsir_only(con)
        else:
            verify_main(con, args.no_tafsir, args.legacy)
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
