# Content updates

The CMS content is built from two independent sources:

| Slice | Source | Languages |
|---|---|---|
| Gujarati | `mobile/database/database.sqlite` committed in this repo (or a pinned `mobile-v*` release) | `gu` |
| Divine Pearl | a `.sqlite` file published by the Divine Pearl repo | `en`, `ur`, `ro`, `az` |

`migrationscripts/dp-dna-combined.py` merges them into one database with
deterministic ids. The Gujarati source is the schema v4 mobile database
maintained by `.github/workflows/mobile-db.yml`; see
[`mobile/README.md`](../mobile/README.md) and
[`mobile/QURAN_SCHEMA.md`](../mobile/QURAN_SCHEMA.md). `migrationscripts/publish-turso.mjs` replaces only the
content tables in Turso (`users` and the `divine_pearl_*` bookkeeping tables
are left alone). `generate-dbs.mjs` then splits the result into the encrypted
per-language files that ship to users.

## Two update lanes

You do not need to rebuild both sides when only one changed.

```bash
# Gujarati changed: refresh gu, copy en/ur/ro/az from the existing database
python3 migrationscripts/dp-dna-combined.py \
    --update gu --base combined.sqlite --out combined.sqlite

# Divine Pearl changed: refresh en/ur/ro/az, copy gu from the existing database
python3 migrationscripts/dp-dna-combined.py \
    --update dp --base combined.sqlite --out combined.sqlite \
    --divine-pearl divine-pearls.sqlite

# Full rebuild (first run, or when both changed)
python3 migrationscripts/dp-dna-combined.py \
    --update all --out combined.sqlite
```

A lane run starts from a copy of `--base`, deletes only that lane's rows, and
re-imports them. Before writing the output it hashes every language and fails
validation with `untouched languages unchanged = false` if any language other
than the one being updated moved. The report records a `content_hash` per
language so CI can compare runs.

When the source checksum has not changed the script exits with code **3**
instead of rebuilding. CI treats that as "nothing to do".

## CI

`.github/workflows/update-content.yml` is triggered manually
(*Actions → Update Content Databases → Run workflow*).

Inputs:

| Input | Meaning |
|---|---|
| `lane` | `gu`, `dp`, or `all`. The first ever run must be `all`. |
| `gu_tag` | Pin a specific mobile database release tag (for example `mobile-v2.66`). Empty = the committed `mobile/database/database.sqlite`. |
| `dp_url` | Direct URL to the Divine Pearl `.sqlite`. Empty = newest release in the `DP_REPO` repo. |
| `dp_sha256` | Optional checksum check for the downloaded Divine Pearl file. |
| `publish_turso` | Replace the production Turso content. Default on. |
| `create_release` | Export the split databases and create a GitHub release. Default on. |
| `force` | Rebuild and release even when the source checksum is unchanged. Use it to re-cut a release without a source change. |

### Base database between runs

Every release carries `content-master.sqlite.gz` (about 30 MB). The next run
downloads the newest one, applies its lane, and publishes a new master. Older
masters are deleted automatically so only one is kept.

### Repository variables

| Variable | Example | Used for |
|---|---|---|
| `DP_REPO` | `alihusains/divine-pearls` | Repo that publishes the Divine Pearl `.sqlite` as a release asset. |
| `DP_ASSET` | `divine-pearls.sqlite` | Asset name to look for. Defaults to the first `.sqlite` asset. |

### Secrets

The workflow reuses the secrets the existing publish workflows already use:

- `TURSO_URL` (or `TURSO_DB_URL`) and `TURSO_AUTH_TOKEN` (or `TURSO_TOKEN`)
- `DB_PASSWORD` (SQLCipher password)
- `DP_TOKEN` (optional; only needed when the Divine Pearl repo is private,
  since the workflow's own `GITHUB_TOKEN` cannot read another repo)

### Publishing the Divine Pearl file

Create a release in the Divine Pearl repo and attach the exported `.sqlite`.
The workflow reads the newest release through the GitHub API, so no commit to
this repo is needed. To pin a build, pass `dp_url` directly.

For the very first run, either:

1. run `lane=all` with `dp_url` pointing at the current file, or
2. create a **pre-release** tag (for example `content-bootstrap`) with
   `content-master.sqlite.gz` attached. The workflow will use it; because it
   is a pre-release, `releases/latest` for the mobile app is unaffected.

To re-cut a release when neither source changed (for example after changing
the exporter), set `force=true`. Without it the builder exits `3` and the
run stops before publishing.

## What a run changes

1. Rebuilds the requested slice; the other languages are copied unchanged.
2. Replaces the seven content tables in Turso in one transaction:
   `languages`, `categories`, `item_translations`, `events`, `quran`,
   `quran_translations`, `legacy_bookmark_map`.
3. Exports and encrypts `database.sqlite` plus `database_{lang}.sqlite`.
4. Bumps `version.json` and creates a release tagged `v{version}`.
5. Deletes the previous `content-master.sqlite.gz`.

`fr` is not part of the five languages, so the `languages` row and its empty
root disappear on the first run.

## Rollback

`publish-turso.mjs --backup <path>` writes the current remote content to a
local SQLite before swapping. The workflow uploads this as the
`turso-backup-{run_id}-{run_attempt}` artifact (14 day retention). To restore it, point
`publish-turso.mjs --file` at the backup; it has the same content tables.

## Validation gates

The builder refuses to write the output when any of these fail:

- five languages present
- a category tree for each language
- no dangling `parent_id`, no cycles, every category reachable
- every item points at a real category
- `quran_translations` matches `quran`
- every `content_source_id` resolves
- `source_entity_map` has no duplicate keys
- **untouched languages byte-identical** (lane runs only)
