#!/usr/bin/env python3
"""Build the optimized Quran layer (schema v4) for the Gujarati mobile database.

Reads the Noor-e-Quran v8.8 Lite sources and the current released database,
keeps the legacy v2 and events tables byte-for-byte, and replaces the legacy
quran_final table with three compact Quran tables plus a read-only
compatibility view named quran_final.

    q_meta    one row: schema version, tafsir flag, dictionaries, juz audio
    q_ayah    one row per ayah, plus ayah_no = 0 surah intro rows
    q_tafsir  one compressed tafsir blob per surah

Arabic text and navigation metadata live once on q_ayah. Gujarati text lives
in plain columns so the legacy view stays cheap. Future languages can be added
to q_ayah.content without duplicating Arabic or metadata.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
import zlib
from pathlib import Path

SCHEMA_VERSION = 4
LANGS = ("gu",)
PAUSE = set(
    "\u06d6\u06d7\u06d8\u06d9\u06da\u06db\u06dc\u06dd\u06de\u06df"
    "\u06e0\u06e1\u06e2\u06e3\u06e4\u06e7\u06e8\u06ea\u06eb\u06ec\u06ed\u06d5"
)

FLAG_SHIFTS = {
    "t": 0, "k": 6, "c": 8, "g": 14, "b": 19,
    "a": 24, "sp": 26, "pc": 28, "m": 30, "v": 32,
}
FLAGS_LAYOUT = "t:0-5,k:6-7,c:8-13,g:14-18,b:19-23,a:24-25,sp:26-27,pc:28-29,m:30-31,v:32"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path: Path):
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def segment_list(group: dict) -> list[dict]:
    inner = group.get("w") or []
    if inner and isinstance(inner[0], list):
        inner = inner[0]
    return [s for s in inner if isinstance(s, dict)]


def norm_arabic(text: str) -> str:
    """Normalize Arabic for the legacy ayat_search column."""
    out = []
    for ch in text:
        if ch in PAUSE or ch == "\u0640":
            continue
        if ch in "\u0671\u0623\u0625\u0622":
            ch = "\u0627"
        elif ch == "\u0649":
            ch = "\u064a"
        elif ch == "\u06c3":
            ch = "\u0629"
        out.append(ch)
    return "".join(out)


class CodeBook:
    def __init__(self) -> None:
        self.groups: dict[str, dict[str, int]] = {}
        self.rows: list[tuple[str, int, str]] = []

    def get(self, group: str, label: str | None) -> int | None:
        if not label:
            return None
        table = self.groups.setdefault(group, {})
        if label not in table:
            code = len(table) + 1
            table[label] = code
            self.rows.append((group, code, label))
        return table[label]


class DictBook:
    def __init__(self) -> None:
        self.ids: dict[str, int] = {}
        self.rows: list[tuple[int, str]] = []

    def get(self, text: str | None) -> int | None:
        if not text:
            return None
        if text not in self.ids:
            idx = len(self.ids) + 1
            self.ids[text] = idx
            self.rows.append((idx, text))
        return self.ids[text]


def tafsir_payload(entries: list[sqlite3.Row]) -> dict:
    """Columnar, dictionary-coded tafsir payload for one ayah."""
    sections: dict[str, int] = {}
    narrators: dict[str, int] = {}
    refs: dict[str, int] = {}
    others: dict[str, int] = {}
    sec_rows: list[str] = []
    nar_rows: list[str] = []
    ref_rows: list[str] = []
    oth_rows: list[str] = []

    def idx(table: dict[str, int], rows: list[str], value: str | None) -> int:
        if not value:
            return -1
        if value not in table:
            table[value] = len(rows)
            rows.append(value)
        return table[value]

    s_idx: list[int] = []
    n_idx: list[int] = []
    r_idx: list[int] = []
    o_idx: list[int] = []
    nums: list[int] = []
    texts: list[str] = []
    for row in entries:
        s_idx.append(idx(sections, sec_rows, row["section_gu"]))
        n_idx.append(idx(narrators, nar_rows, row["narrator_gu"]))
        r_idx.append(idx(refs, ref_rows, row["reference_gu"]))
        o_idx.append(idx(others, oth_rows, row["other_references_gu"]))
        nums.append(row["num_in_section"] or 0)
        texts.append(row["text_gu"] or "")
    return {
        "S": sec_rows,
        "N": nar_rows,
        "R": ref_rows,
        "O": oth_rows,
        "s": s_idx,
        "n": n_idx,
        "r": r_idx,
        "o": o_idx,
        "u": nums,
        "t": texts,
    }


def pack_flags(codebook: CodeBook, seg: dict) -> int:
    flags = 0
    for group, shift in FLAG_SHIFTS.items():
        value = codebook.get(group, seg.get(group)) or 0
        flags |= value << shift
    return flags


def create_schema(con: sqlite3.Connection) -> None:
    con.executescript(
        """
        PRAGMA page_size = 4096;
        PRAGMA journal_mode = OFF;
        PRAGMA synchronous = OFF;
        PRAGMA temp_store = MEMORY;

        CREATE TABLE q_meta (
            id             INTEGER PRIMARY KEY CHECK (id = 1),
            schema_version INTEGER NOT NULL,
            has_tafsir     INTEGER NOT NULL,
            data           TEXT NOT NULL
        );

        CREATE TABLE q_ayah (
            id                  INTEGER PRIMARY KEY,
            surah_id            INTEGER NOT NULL,
            ayah_no             INTEGER NOT NULL,
            legacy_id           INTEGER,
            juz                 INTEGER,
            ruku                INTEGER,
            page                INTEGER,
            sajda               INTEGER NOT NULL DEFAULT 0,
            arabic_uthmani      TEXT,
            arabic_indopak      TEXT,
            arabic_legacy       TEXT,  -- exact legacy quran_final.ayat_ar script
            arabic_search       TEXT,
            translation_gu      TEXT,
            transliteration_gu  TEXT,
            note_gu             TEXT,
            words               BLOB,
            content             TEXT,
            surah_name_ar       TEXT,
            surah_name_en       TEXT,
            surah_name_gu       TEXT,
            ayah_count          INTEGER,
            revelation          TEXT,
            juz_first           INTEGER,
            juz_last            INTEGER,
            page_first          INTEGER,
            page_last           INTEGER,
            audio_url           TEXT
        );

        CREATE TABLE q_tafsir (
            surah_id INTEGER PRIMARY KEY,
            data     BLOB NOT NULL
        );
        """
    )


def create_indexes(con: sqlite3.Connection) -> None:
    con.executescript(
        """
        CREATE UNIQUE INDEX q_ayah_surah ON q_ayah(surah_id, ayah_no);
        CREATE INDEX q_ayah_juz  ON q_ayah(juz, surah_id, ayah_no)  WHERE juz  IS NOT NULL;
        CREATE INDEX q_ayah_ruku ON q_ayah(ruku, surah_id, ayah_no) WHERE ruku IS NOT NULL;
        CREATE INDEX q_ayah_page ON q_ayah(page, surah_id, ayah_no) WHERE page IS NOT NULL;
        CREATE UNIQUE INDEX q_ayah_legacy ON q_ayah(legacy_id) WHERE legacy_id IS NOT NULL;
        CREATE INDEX q_ayah_legacy_text ON q_ayah(CAST(legacy_id AS TEXT));
        CREATE INDEX q_ayah_surah_text ON q_ayah(CAST(surah_id AS TEXT), CAST(ayah_no AS TEXT));
        """
    )


def copy_legacy(legacy: sqlite3.Connection, out: sqlite3.Connection) -> None:
    for table in ("v2", "events"):
        ddl = legacy.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not ddl:
            raise SystemExit(f"legacy table missing: {table}")
        out.execute(ddl[0])
        cols = [r[1] for r in legacy.execute(f"PRAGMA table_info({table})")]
        placeholders = ",".join("?" for _ in cols)
        rows = legacy.execute(f"SELECT * FROM {table}").fetchall()
        out.executemany(f"INSERT INTO {table} VALUES ({placeholders})", rows)
        print(f"  copied {table}: {len(rows):,} rows")


def sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def create_compat_view(
    out: sqlite3.Connection,
    juz_audio: dict[int, dict[str, str]],
    first_legacy_id: dict[int, int],
) -> None:
    values = []
    for juz in sorted(juz_audio):
        legacy_id = first_legacy_id.get(juz)
        if legacy_id is None:
            continue
        audio = juz_audio[juz]
        values.append(
            "({},{},{},{})".format(
                juz,
                legacy_id,
                sql_literal(audio.get("1", "")),
                sql_literal(audio.get("2", "")),
            )
        )
    if not values:
        raise SystemExit("no juz audio rows to build the compatibility view")
    cte = ",\n            ".join(values)
    out.executescript(
        f"""
        CREATE VIEW quran_final AS
        WITH juz_audio(juz, legacy_id, a1, a2) AS (
            VALUES
            {cte}
        )
        SELECT
            CAST(a.legacy_id AS TEXT)                       AS id,
            CAST(a.surah_id AS TEXT)                        AS sura_id,
            CAST(a.ayah_no AS TEXT)                         AS ayat_no,
            a.arabic_legacy                                 AS ayat_ar,
            a.translation_gu                                AS ayat_guj,
            a.transliteration_gu                            AS transliteration,
            CAST(COALESCE(a.note_gu, '') AS TEXT)           AS ayat_notes,
            a.arabic_search                                 AS ayat_search,
            s.surah_name_gu                                 AS sura_name_guj,
            s.surah_name_ar                                 AS sura_name_ar,
            CAST(a.sajda AS TEXT)                           AS ayat_sajda,
            CAST(a.juz AS TEXT)                             AS juz_no,
            CAST(a.ruku AS TEXT)                            AS ruku_no,
            CAST(a.page AS TEXT)                            AS page_no,
            s.revelation                                    AS sura_type,
            CAST(s.ayah_count AS TEXT)                      AS sura_ayat,
            CASE WHEN a.ayah_no = 1 THEN COALESCE(s.audio_url, '') ELSE '' END AS surawise_audio,
            CAST('' AS TEXT)                                AS video,
            COALESCE(j.a1, '')                              AS juz_audio_1,
            COALESCE(j.a2, '')                              AS juz_audio_2
        FROM q_ayah a
        JOIN q_ayah s ON s.surah_id = a.surah_id AND s.ayah_no = 0
        LEFT JOIN juz_audio j ON j.legacy_id = a.legacy_id
        WHERE a.ayah_no > 0;
        """
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--legacy", required=True, help="current released database.sqlite")
    ap.add_argument("--noor", required=True, help="Noor-e-Quran v8.8 Lite root")
    ap.add_argument("--out", required=True, help="output database path")
    args = ap.parse_args()

    legacy_path = Path(args.legacy).resolve()
    noor = Path(args.noor).resolve()
    out_path = Path(args.out).resolve()
    if out_path == legacy_path:
        raise SystemExit("--out must differ from --legacy; build to a temp file, then replace")
    if out_path.exists():
        out_path.unlink()

    quran_db = noor / "majmuo-db" / "quran_tafsir.sqlite"
    data_dir = noor / "assets" / "web" / "data"
    if not quran_db.exists():
        raise SystemExit(f"missing Noor database: {quran_db}")
    if not data_dir.exists():
        raise SystemExit(f"missing Noor JSON data: {data_dir}")

    legacy = sqlite3.connect(f"file:{legacy_path}?mode=ro", uri=True)
    legacy.row_factory = sqlite3.Row
    src = sqlite3.connect(f"file:{quran_db}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row

    out = sqlite3.connect(out_path)
    out.row_factory = sqlite3.Row
    create_schema(out)

    print("== copying legacy tables ==")
    copy_legacy(legacy, out)

    print("== surah metadata ==")
    surahs = {}
    for row in src.execute(
        "SELECT id, name_ar, name_en, name_gu, ayah_count, revelation_type "
        "FROM api_surahs ORDER BY id"
    ):
        surahs[row["id"]] = dict(row)
    if len(surahs) != 114:
        raise SystemExit(f"expected 114 surahs, got {len(surahs)}")

    # Quran ayah rows (real ayahs only, no intros)
    ayah_rows = {}
    for row in src.execute(
        """SELECT sura_id, ayat_no, ayat_ar, ayat_guj, transliteration_gu,
                  ayat_notes, ayat_search, ayat_sajda, juz_no, ruku_no, page_no,
                  surawise_audio
           FROM quran WHERE ayat_no > 0"""
    ):
        ayah_rows[(row["sura_id"], row["ayat_no"])] = dict(row)

    print("== loading Noor JSON ==")
    s_data = {}
    w_data = {}
    g_data = {}
    for n in range(1, 115):
        name = f"{n:03d}.json"
        s_data[n] = load_json(data_dir / "s" / name)
        w_data[n] = load_json(data_dir / "w" / name)
        g_data[n] = load_json(data_dir / "g" / name)

    for n in range(1, 115):
        expected = surahs[n]["ayah_count"]
        got = len(s_data[n]["ayahs"])
        if got != expected:
            raise SystemExit(f"surah {n}: expected {expected} ayahs, s.json has {got}")
        if len(w_data[n]) != expected or len(g_data[n]) != expected:
            raise SystemExit(f"surah {n}: word/grammar ayah count mismatch")

    codebook = CodeBook()
    roots = DictBook()
    lemmas = DictBook()
    masdars = DictBook()

    ayah_meta: list[tuple] = []
    tafsir_by_surah: dict[int, dict[str, dict]] = {}
    first_legacy_id: dict[int, int] = {}

    ayah_id = 0
    legacy_id = 0

    for n in range(1, 115):
        s = s_data[n]
        w = w_data[n]
        g = g_data[n]
        meta = surahs[n]
        ayah_count = meta["ayah_count"]
        juzs = []
        pages = []

        # ayah 0 = surah introduction
        ayah_id += 1
        intro_text = "\n\n".join(
            part.get("t", "") for part in (s.get("intro") or []) if isinstance(part, dict)
        ).strip()
        ayah_meta.append(
            (
                ayah_id, n, 0, None, None, None, None, 0,
                None, None, None, None,
                intro_text, None, None,
                None, None,
                meta["name_ar"], meta["name_en"], meta["name_gu"],
                ayah_count,
                "Makki" if str(meta["revelation_type"]).lower().startswith("mak") else "Madani",
                None, None, None, None,
                ayah_rows[(n, 1)]["surawise_audio"],
            )
        )

        for i, ayah in enumerate(s["ayahs"], 1):
            legacy_id += 1
            ayah_id += 1
            row = ayah_rows.get((n, i))
            if row is None:
                raise SystemExit(f"missing quran row for {n}:{i}")
            juz = row["juz_no"]
            page = row["page_no"]
            juzs.append(juz)
            pages.append(page)
            if juz not in first_legacy_id:
                first_legacy_id[juz] = legacy_id

            arabic_indopak = ayah[0]
            arabic_uthmani = ayah[1]
            gu = ayah[2]
            tr = ayah[3]
            search = row["ayat_search"] or norm_arabic(arabic_indopak)

            packed_words = []
            for wi, word in enumerate(w[i - 1], 1):
                word_ar, gloss = word[0], word[1]
                group = g[i - 1][wi - 1]
                part = {"all": 0, "pre": 1, "rest": 2}.get(group.get("p"), 0)
                segments = []
                for seg in segment_list(group):
                    segments.append(
                        [
                            seg.get("f", ""),
                            pack_flags(codebook, seg),
                            roots.get(seg.get("r")),
                            lemmas.get(seg.get("l")),
                            masdars.get(seg.get("ms")),
                        ]
                    )
                packed_words.append(
                    [part, word_ar, [gloss] if gloss else [], segments]
                )
            words_blob = zlib.compress(
                json.dumps(packed_words, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                9,
            )

            ayah_meta.append(
                (
                    ayah_id, n, i, legacy_id, juz, row["ruku_no"], page,
                    row["ayat_sajda"] or 0,
                    arabic_uthmani, arabic_indopak, row["ayat_ar"], search,
                    gu, tr, row["ayat_notes"] or None,
                    words_blob, None,
                    None, None, None, None, None, None, None, None, None, None,
                )
            )

        # fill the intro row's juz/page bounds now that the surah is complete
        juz_first = min(juzs) if juzs else None
        juz_last = max(juzs) if juzs else None
        page_first = min(pages) if pages else None
        page_last = max(pages) if pages else None
        intro = list(ayah_meta[-(ayah_count + 1)])
        intro[22] = juz_first
        intro[23] = juz_last
        intro[24] = page_first
        intro[25] = page_last
        ayah_meta[-(ayah_count + 1)] = tuple(intro)

    print("== packing tafsir ==")
    groups: dict[tuple[int, int], list[sqlite3.Row]] = {}
    for row in src.execute(
        """SELECT sura_id, ayat_no, section_gu, narrator_gu, text_gu,
                  reference_gu, other_references_gu, num_in_section, position
           FROM tafsir_hadiths
           WHERE text_gu IS NOT NULL AND text_gu <> ''
           ORDER BY sura_id, ayat_no, position, id"""
    ):
        groups.setdefault((row["sura_id"], row["ayat_no"]), []).append(row)

    tafsir_ayahs = 0
    tafsir_entries = 0
    for (surah, ayah_no), entries in sorted(groups.items()):
        tafsir_by_surah.setdefault(surah, {})[str(ayah_no)] = tafsir_payload(entries)
        tafsir_ayahs += 1
        tafsir_entries += len(entries)

    print("== writing Quran rows ==")
    out.executemany(
        "INSERT INTO q_ayah VALUES (" + ",".join("?" * 27) + ")",
        ayah_meta,
    )

    tafsir_rows = []
    for surah in sorted(tafsir_by_surah):
        raw = json.dumps(
            tafsir_by_surah[surah], ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        tafsir_rows.append((surah, zlib.compress(raw, 9)))
    out.executemany("INSERT INTO q_tafsir VALUES (?,?)", tafsir_rows)

    # Juz audio is stored once in q_meta and baked into the compatibility view.
    juz_audio: dict[int, dict[str, str]] = {}
    for row in src.execute(
        """SELECT juz_no, MAX(juz_audio_1) AS a1, MAX(juz_audio_2) AS a2
           FROM quran WHERE ayat_no > 0 GROUP BY juz_no ORDER BY juz_no"""
    ):
        juz_audio[int(row["juz_no"])] = {
            "1": row["a1"] or "",
            "2": row["a2"] or "",
        }

    code_json: dict[str, dict[str, str]] = {}
    for group, code, label in codebook.rows:
        code_json.setdefault(group, {})[str(code)] = label
    code_json["ms"] = {str(idx): text for idx, text in masdars.rows}

    meta_json = {
        "schema": SCHEMA_VERSION,
        "built_from": "Noor-e-Quran v8.8 Lite",
        "legacy_sha256": sha256_file(legacy_path),
        "quran_source_sha256": sha256_file(quran_db),
        "flags": FLAGS_LAYOUT,
        "langs": list(LANGS),
        "primary_lang": "gu",
        "word_langs": ["gu"],
        "content_langs": [],
        "words_layout": ["part", "arabic", "gloss", "segments"],
        "segment_layout": ["form", "flags", "root", "lemma", "masdar"],
        "code": code_json,
        "root": {str(idx): text for idx, text in roots.rows},
        "lemma": {str(idx): text for idx, text in lemmas.rows},
        "juz_audio": {str(juz): audio for juz, audio in sorted(juz_audio.items())},
        "tafsir_surahs": len(tafsir_by_surah),
        "tafsir_ayahs": tafsir_ayahs,
        "tafsir_entries": tafsir_entries,
    }
    out.execute(
        "INSERT INTO q_meta VALUES (1, ?, 1, ?)",
        (SCHEMA_VERSION, json.dumps(meta_json, ensure_ascii=False, separators=(",", ":"))),
    )

    create_indexes(out)
    create_compat_view(out, juz_audio, first_legacy_id)
    out.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    out.commit()

    print("== vacuum ==")
    out.execute("VACUUM")
    out.commit()
    out.close()
    legacy.close()
    src.close()

    size = out_path.stat().st_size
    print(
        f"wrote {out_path} ({size/1e6:.2f} MB): "
        f"{len(ayah_meta):,} ayah rows, {len(tafsir_rows):,} tafsir blobs, "
        f"{tafsir_entries:,} tafsir entries"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
