#!/usr/bin/env python3
"""Refresh the legacy v2 and events tables from the Google Sheets API.

The Quran layer (q_meta, q_ayah, q_tafsir, and the quran_final view) is built
separately by build_quran.py and is never modified here. This script only
touches the two tables that existing app versions read.

Safety rules:
  * if the API fetch fails, returns invalid JSON, or returns an empty payload,
    the database is left untouched;
  * v2 is never allowed to shrink unless --allow-shrink is passed;
  * the database is rebuilt in a temporary copy and swapped in atomically.

All paths are relative to this file, so the script can be run from the repo
root or from the mobile/ directory.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_URL_TEMPLATE = "https://script.google.com/macros/s/{deployment_id}/exec?action=read&sheet={endpoint}"
REQUIREMENTS_FILE = os.path.join(BASE_DIR, "requirements.txt")
RESPONSES_DIR = os.path.join(BASE_DIR, "api_responses")
DATABASE_FILE_SQLITE = os.path.join(BASE_DIR, "database", "database.sqlite")
VERSION_FILE = os.path.join(BASE_DIR, "db_version.json")
BACKUP_DIR = os.path.join(BASE_DIR, "api_responses_backup")

MANAGED_ENDPOINTS = ("v2", "events")
SCHEMA_VERSION = 4

V2_COLUMNS = [
    "id", "l1position", "l2position", "l3position",
    "level1", "level2", "level3", "Title",
    "gujTransliteration", "gujTranslation", "gujArabic",
    "audioUrl", "css", "videoUrl", "duas_url", "search_term",
    "en_level1", "en_level2", "en_level3",
]

EVENTS_COLUMNS = [
    "date", "date_long", "event", "color",
    "deeplink_id_text", "link_type", "deeplink_id", "event_type",
]

ALLOW_SHRINK = False

os.makedirs(RESPONSES_DIR, exist_ok=True)
os.makedirs(os.path.dirname(DATABASE_FILE_SQLITE), exist_ok=True)
os.makedirs(BACKUP_DIR, exist_ok=True)


def call_apis_and_store() -> set[str]:
    """Fetch each endpoint and return the set that was refreshed."""
    fetched: set[str] = set()
    with open(REQUIREMENTS_FILE, encoding="utf-8") as fh:
        lines = [line.strip() for line in fh if line.strip()]

    for line in lines:
        github_secret_name, endpoint = line.split(",")
        deployment_id = os.getenv(github_secret_name)
        if not deployment_id:
            print(f"No deployment ID found for GitHub secret variable '{github_secret_name}'")
            continue

        url = BASE_URL_TEMPLATE.format(deployment_id=deployment_id, endpoint=endpoint)
        print(f"Fetching data from URL: {url}")
        response = requests.get(url, timeout=120)
        if response.status_code != 200:
            print(f"Failed to fetch data from {url}. Status code: {response.status_code}")
            continue

        try:
            payload = json.loads(response.text)
        except json.JSONDecodeError:
            print(f"Invalid JSON from {url}; keeping the current {endpoint} table")
            continue
        rows = payload.get("data", payload) if isinstance(payload, dict) else payload
        if not isinstance(rows, list) or not rows:
            print(f"Empty payload from {url}; keeping the current {endpoint} table")
            continue

        file_path = os.path.join(RESPONSES_DIR, f"{endpoint}.json")
        temp_path = file_path + ".tmp"
        with open(temp_path, "w", encoding="utf-8") as fh:
            fh.write(response.text)
        os.replace(temp_path, file_path)
        fetched.add(endpoint)
        print(f"Stored {endpoint} in {file_path}")
    return fetched


def load_rows(endpoint: str) -> list[dict]:
    path = os.path.join(RESPONSES_DIR, f"{endpoint}.json")
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, dict):
        data = data.get("data", [])
    if not isinstance(data, list) or not data:
        raise SystemExit(f"{endpoint}: no rows found in {path}")
    return data


def table_columns(con: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in con.execute(f'PRAGMA table_info("{table}")')]


def table_exists(con: sqlite3.Connection, table: str) -> bool:
    return bool(
        con.execute(
            "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name=?",
            (table,),
        ).fetchone()
    )


def ensure_table(con: sqlite3.Connection, table: str, columns: list[str]) -> None:
    existing = table_columns(con, table)
    if not existing:
        ddl = ", ".join(f'"{column}" TEXT' for column in columns)
        con.execute(f'CREATE TABLE "{table}" ({ddl})')
        return
    for column in columns:
        if column not in existing:
            con.execute(f'ALTER TABLE "{table}" ADD COLUMN "{column}" TEXT')


def normalise_rows(rows: list[dict], columns: list[str]) -> list[tuple[str, ...]]:
    return [
        tuple("" if row.get(column) is None else str(row.get(column)) for column in columns)
        for row in rows
    ]


def table_rows(
    con: sqlite3.Connection, table: str, columns: list[str]
) -> list[tuple[str, ...]]:
    select = ", ".join(f'"{column}"' for column in columns)
    return [
        tuple("" if value is None else str(value) for value in row)
        for row in con.execute(f'SELECT {select} FROM "{table}" ORDER BY rowid')
    ]


def detect_change(
    con: sqlite3.Connection, endpoint: str
) -> list[tuple[str, ...]] | None:
    columns = V2_COLUMNS if endpoint == "v2" else EVENTS_COLUMNS
    rows = normalise_rows(load_rows(endpoint), columns)
    if table_exists(con, endpoint):
        existing = sorted(table_rows(con, endpoint, columns))
        if existing == sorted(rows):
            return None
    return rows


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def merge_changes(changes: dict[str, list[tuple[str, ...]]]) -> str:
    source = DATABASE_FILE_SQLITE
    if not os.path.exists(source):
        raise SystemExit(f"missing {source}; build the database first")

    temp_path = source + ".tmp"
    shutil.copyfile(source, temp_path)
    con = sqlite3.connect(temp_path)
    try:
        has_quran = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='q_meta'"
        ).fetchone()
        has_view = con.execute(
            "SELECT 1 FROM sqlite_master WHERE type='view' AND name='quran_final'"
        ).fetchone()
        if has_quran and not has_view:
            raise SystemExit(
                "q_meta exists but quran_final is not a view; refusing to modify the database"
            )
        if has_quran:
            schema = con.execute("SELECT schema_version FROM q_meta WHERE id=1").fetchone()
            if not schema or schema[0] != SCHEMA_VERSION:
                raise SystemExit(
                    f"q_meta.schema_version must be {SCHEMA_VERSION}; refusing to modify the database"
                )

        for endpoint, rows in changes.items():
            columns = V2_COLUMNS if endpoint == "v2" else EVENTS_COLUMNS
            ensure_table(con, endpoint, columns)
            table_cols = table_columns(con, endpoint)
            existing_count = con.execute(f'SELECT count(*) FROM "{endpoint}"').fetchone()[0]

            if endpoint == "v2" and len(rows) < existing_count and not ALLOW_SHRINK:
                raise SystemExit(
                    f"v2 would shrink from {existing_count} to {len(rows)} rows; "
                    "refusing to continue (pass --allow-shrink only after checking the sheet)"
                )

            values = []
            for row in rows:
                record = dict(zip(columns, row))
                values.append(tuple(record.get(column, "") for column in table_cols))

            con.execute(f'DELETE FROM "{endpoint}"')
            placeholders = ",".join("?" for _ in table_cols)
            insert = f'INSERT INTO "{endpoint}" ({",".join(table_cols)}) VALUES ({placeholders})'
            con.executemany(insert, values)
            print(f"  {endpoint}: wrote {len(values):,} rows ({len(table_cols)} columns)")

        con.commit()
        con.execute("VACUUM")
        con.commit()
    except Exception:
        con.close()
        if os.path.exists(temp_path):
            os.unlink(temp_path)
        raise
    con.close()
    return temp_path


def update_version_file() -> str:
    if not os.path.exists(VERSION_FILE):
        version = {"version": "1.0"}
        with open(VERSION_FILE, "w", encoding="utf-8") as fh:
            json.dump(version, fh)
        return version["version"]

    try:
        with open(VERSION_FILE, encoding="utf-8") as fh:
            version = json.load(fh)
    except (json.JSONDecodeError, FileNotFoundError):
        version = {"version": "1.0"}

    if "version" not in version or not re.match(r"^\d+\.\d+$", version["version"]):
        version = {"version": "1.0"}
    else:
        major, minor = map(int, version["version"].split("."))
        minor += 1
        if minor > 99:
            minor = 0
            major += 1
        version["version"] = f"{major}.{minor:02d}"

    with open(VERSION_FILE, "w", encoding="utf-8") as fh:
        json.dump(version, fh)
    return version["version"]


def backup_responses(fetched: set[str]) -> None:
    for endpoint in fetched:
        source = os.path.join(RESPONSES_DIR, f"{endpoint}.json")
        if os.path.exists(source):
            shutil.copyfile(source, os.path.join(BACKUP_DIR, f"{endpoint}.json"))


def main() -> int:
    global ALLOW_SHRINK
    parser = argparse.ArgumentParser()
    parser.add_argument("--allow-shrink", action="store_true")
    args = parser.parse_args()
    ALLOW_SHRINK = args.allow_shrink

    fetched = call_apis_and_store()
    if not fetched:
        print("No fresh API data fetched; database left untouched.")
        return 0

    con = sqlite3.connect(f"file:{DATABASE_FILE_SQLITE}?mode=ro", uri=True)
    try:
        changes = {}
        for endpoint in MANAGED_ENDPOINTS:
            if endpoint not in fetched:
                print(f"{endpoint}: not fetched, skipping")
                continue
            changed = detect_change(con, endpoint)
            if changed is None:
                print(f"{endpoint}: unchanged")
            else:
                print(f"{endpoint}: {len(changed):,} rows changed")
                changes[endpoint] = changed
    finally:
        con.close()

    if not changes:
        print("No database changes detected.")
        return 0

    temp_path = merge_changes(changes)
    try:
        if sha256_file(temp_path) == sha256_file(DATABASE_FILE_SQLITE):
            print("Merge produced no file change.")
            return 0
        os.replace(temp_path, DATABASE_FILE_SQLITE)
    finally:
        if os.path.exists(temp_path):
            os.unlink(temp_path)

    new_version = update_version_file()
    backup_responses(fetched)
    print(f"Database updated to version {new_version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
