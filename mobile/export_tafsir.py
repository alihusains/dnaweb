#!/usr/bin/env python3
"""Export the tafsir layer as a standalone, attachable SQLite database.

The full database already contains q_tafsir. This script produces the optional
quran_tafsir.sqlite artifact for installs that download tafsir separately.
Each row is one surah: a zlib-compressed JSON object keyed by ayah number.

    ATTACH 'quran_tafsir.sqlite' AS tafsir;
    SELECT data FROM tafsir.q_tafsir WHERE surah_id = ?;

Decode with zlib.decompress(data) and json.loads(...).
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import zlib
from pathlib import Path

SCHEMA_VERSION = 4
EXPECTED_SURAHS = 114
EXPECTED_AYAHS = 4770
EXPECTED_ENTRIES = 25272


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True, help="full database.sqlite")
    ap.add_argument("--out", required=True, help="output quran_tafsir.sqlite")
    args = ap.parse_args()

    src_path = Path(args.db).resolve()
    out_path = Path(args.out).resolve()
    if src_path == out_path:
        raise SystemExit("--out must differ from --db")
    if out_path.exists():
        out_path.unlink()

    src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
    has_tafsir = src.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='q_tafsir'"
    ).fetchone()
    if not has_tafsir:
        raise SystemExit(f"missing q_tafsir; is {src_path} a full build?")

    rows = src.execute(
        "SELECT surah_id, data FROM q_tafsir ORDER BY surah_id"
    ).fetchall()

    out = sqlite3.connect(out_path)
    out.executescript(
        """
        PRAGMA page_size = 4096;
        PRAGMA journal_mode = OFF;
        PRAGMA synchronous = OFF;
        PRAGMA temp_store = MEMORY;

        CREATE TABLE q_tafsir (
            surah_id INTEGER PRIMARY KEY,
            data     BLOB NOT NULL
        );
        """
    )
    out.executemany("INSERT INTO q_tafsir VALUES (?,?)", rows)
    out.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    out.commit()
    out.execute("VACUUM")
    out.commit()
    out.close()
    src.close()

    check = sqlite3.connect(f"file:{out_path}?mode=ro", uri=True)
    try:
        count = check.execute("SELECT count(*) FROM q_tafsir").fetchone()[0]
        if count != EXPECTED_SURAHS:
            raise SystemExit(f"q_tafsir rows: expected {EXPECTED_SURAHS}, got {count}")
        payloads = 0
        entries = 0
        for (blob,) in check.execute("SELECT data FROM q_tafsir"):
            payload = json.loads(zlib.decompress(blob))
            payloads += len(payload)
            entries += sum(len(p["t"]) for p in payload.values())
        if payloads != EXPECTED_AYAHS or entries != EXPECTED_ENTRIES:
            raise SystemExit(f"tafsir verification failed: payloads={payloads}, entries={entries}")
        if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise SystemExit("integrity_check failed")
    finally:
        check.close()

    size = out_path.stat().st_size
    print(
        f"wrote {out_path} ({size/1e6:.2f} MB): "
        f"{count:,} surahs, {payloads:,} ayahs, {entries:,} entries"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
