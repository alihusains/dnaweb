#!/usr/bin/env python3
"""Derive the no-tafsir base database from the full build.

The full database.sqlite keeps q_tafsir. This script copies it, drops that
table, clears the tafsir counts in q_meta.data, marks q_meta.has_tafsir = 0,
and vacuums the result. v2, events, q_ayah, q_meta, and the quran_final view
keep working unchanged. Pair the base with quran_tafsir.sqlite when tafsir is
needed.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
from pathlib import Path

SCHEMA_VERSION = 4


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True, help="full database.sqlite")
    ap.add_argument("--out", required=True, help="output database-base.sqlite")
    args = ap.parse_args()

    src = Path(args.db).resolve()
    out = Path(args.out).resolve()
    if src == out:
        raise SystemExit("--out must differ from --db")
    if not src.exists():
        raise SystemExit(f"missing {src}")
    if out.exists():
        out.unlink()

    shutil.copyfile(src, out)
    con = sqlite3.connect(out)
    try:
        has_tafsir = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='q_tafsir'"
        ).fetchone()
        if not has_tafsir:
            raise SystemExit(f"missing q_tafsir; is {src} a full build?")

        row = con.execute("SELECT data FROM q_meta WHERE id=1").fetchone()
        if not row:
            raise SystemExit("missing q_meta row")
        meta = json.loads(row[0])
        for key in ("tafsir_surahs", "tafsir_ayahs", "tafsir_entries"):
            meta.pop(key, None)

        con.execute("DROP TABLE q_tafsir")
        con.execute(
            "UPDATE q_meta SET has_tafsir=0, data=? WHERE id=1",
            (json.dumps(meta, ensure_ascii=False, separators=(",", ":")),),
        )
        con.commit()
        con.execute("VACUUM")
        con.commit()

        left = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='q_tafsir'"
        ).fetchone()
        if left:
            raise SystemExit("q_tafsir still present")
        flag = con.execute("SELECT has_tafsir FROM q_meta WHERE id=1").fetchone()[0]
        if flag != 0:
            raise SystemExit(f"has_tafsir: expected 0, got {flag}")
        schema = con.execute("SELECT schema_version FROM q_meta WHERE id=1").fetchone()[0]
        if schema != SCHEMA_VERSION:
            raise SystemExit(f"schema_version: expected {SCHEMA_VERSION}, got {schema}")
        if con.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            raise SystemExit("user_version must be 4")
        rows = con.execute("SELECT count(*) FROM quran_final").fetchone()[0]
        if rows != 6236:
            raise SystemExit(f"quran_final rows: {rows}")
    finally:
        con.close()

    size = out.stat().st_size
    print(f"wrote {out} ({size/1e6:.2f} MB), q_tafsir dropped, has_tafsir=0")
    return 0


if __name__ == "__main__":
    sys.exit(main())
