# Divine Pearl → ShiaEssentials CMS · Visual Data Mapping

> Verified live via Playwright on https://hasanabbassorathiya.github.io/dnaweb/
> Source: `AppDb_decrypted.sqlite` (Divine Pearls APK, AES-256-CTR decrypted)

## The Big Picture

```
┌─────────────────────────────────┐          ┌──────────────────────────────────┐
│   DIVINE PEARLS (source app)    │          │   SHIAESSENTIALS CMS (our DB)    │
│                                 │          │                                  │
│  Category        1,684 rows     │          │  categories       (per-language  │
│  Item           53,953 rows     │  ──────► │                   trees: gu,en,  │
│  Language           4 rows      │  import  │                   ur,ro,az,fr)   │
│  (FTS tables → skipped)         │          │  item_translations               │
└─────────────────────────────────┘          └──────────────────────────────────┘

Our Gujarati (gu) tree is UNTOUCHED. Divine Pearls fills the currently-EMPTY
ur / ro / az trees, and enriches every tree with Arabic + transliteration.
```

## 1. Category table → `categories` (one import per target language)

```
DIVINE PEARLS · Category                    OUR CMS · categories
─────────────────────────                   ─────────────────────────────
code            "maf_dua46b"     ───────►   (hierarchy key — stored in
                                             divine_pearl_code_map, not a column)
parentCode      "maf_every"      ───────►   parent_id   ◄── resolved via code map
                                             (topological order: parents first)
name            "Dua e Faraj"    ───────►   english_name
ur_name         "دعائے فرج"      ───────►   lang_name      (when target lang = ur)
ro_name         ...              ───────►   lang_name      (when target lang = ro)
az_name         ...              ───────►   lang_name      (when target lang = az)
onlineMp3       "https://…mp3"   ───────►   audio_url
localMp3        "file:///…"      ───────►   local_audio_url
isTrans         1                ───────►   is_trans
— (auto)        leaf detection   ───────►   is_last_level  (1 if no children)
— (auto)        row order        ───────►   sequence       (auto-numbered per parent)
— (auto)        selected lang    ───────►   language_code  ('ur' / 'ro' / 'az')
— (auto)        existing root    ───────►   hangs under the language's existing
                                             root category if one exists (seamless)

IGNORED: description, ur_description, ro_*, az_*, ar_*, favcode,
         isFavourite, name_normalized, ro_name_normalized, id (IDs are reassigned)
```

## 2. Item table → `item_translations`

```
DIVINE PEARLS · Item                        OUR CMS · item_translations
─────────────────────────                   ─────────────────────────────
categoryCode    "surah1"         ───────►   category_id  ◄── resolved via the
                                             Category import's code map
                                             (71 orphan codes → skipped + reported)
arabic          "بِسْمِ الله…"    ───────►   arabic          (45,101 rows filled)
ur_translation  "…اردو متن…"      ───────►   translation     (when target lang = ur)
ro_translation  ...              ───────►   translation     (when target lang = ro)
az_translation  ...              ───────►   translation     (when target lang = az)
transliteration "BISMILLAAH…"    ───────►   transliteration (18,974 rows)
translation     "<font>…(English) ───────►   english  (manual map — 32,793 rows,
                                             contains HTML → flagged as warning)
isVisible       1                ───────►   is_visible
— (auto)        row order        ───────►   sequence        (auto per category)
— (auto)        language name    ───────►   language_title  (e.g. "Urdu")

IGNORED: content (base text), quoteId, ur_content, ro_content, az_content,
         ar_content, ur_transliteration, ro_transliteration, az_transliteration,
         id (IDs are reassigned)
```

## 3. What lands where — per language tree

```
                    arabic    transliteration   translation        english
                    ──────    ───────────────   ───────────        ───────
ur tree (Urdu)        ✓             ✓           ur_translation     translation
ro tree (Roman)       ✓             ✓           ro_translation     translation
az tree (Azerbaij.)   ✓             ✓           az_translation     translation
gu tree (Gujarati)  UNTOUCHED — existing content preserved
```

## 4. Safety rails around every import

```
 ┌─ 1. Backup snapshot ────► divine_pearl_backup_<table>_<batch>.sqlite downloads
 ├─ 2. Chunked insert ─────► 100 rows per transaction, live progress bar
 ├─ 3. Registry ───────────► divine_pearl_imports / _rows / _code_map (Turso)
 └─ 4. Rollback ───────────► 1-click per batch; rolling back a Category batch
                             cascades to Item batches that used its code map
```

## 5. Recommended import order

```
Step 1  Category → categories   (lang: ur)   → batch A  (code map saved)
Step 2  Item     → items        (lang: ur, resolve codes from batch A)
Step 3  Category → categories   (lang: ro)   → batch B
Step 4  Item     → items        (lang: ro, resolve codes from batch B)
Step 5  Category → categories   (lang: az)   → batch C
Step 6  Item     → items        (lang: az, resolve codes from batch C)
```
