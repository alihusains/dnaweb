# Pending Tasks — dnaweb Audit Follow-up

> Source: `AUDIT_REPORT.md` (full project audit)
> Status legend: ⬜ pending · 🔄 in progress · ✅ done
> Reminder: CODEX reviews all changes — land each item as a reviewable PR/commit.

---

## 🚨 Phase 1 — Critical Security (do first, same day)

- ⬜ **Rotate both Turso tokens** (production + dev) in the Turso dashboard — revoke the leaked rw tokens and regenerate
- ⬜ **Rotate admin passwords** — `admin@shiaessentials.com` (`admin123`) and `test@local.com` (`test@123`) from `setup_admin.sql` / `setup_test_user.sql`
- ⬜ **Remove leaked JWT from `PROJECT_REVIEW.md`** (plaintext token in the deployment checklist section)
- ⬜ **Untrack secrets & junk from git:**
  ```bash
  git rm --cached config.js .DS_Store .codegraph/daemon.pid
  git rm --cached -r graphify-out/
  ```
- ⬜ **Fix `.gitignore`** (currently only `node_modules/`):
  ```gitignore
  node_modules/
  .env
  config.js
  *.sqlite
  *.sqlite-*
  .DS_Store
  .codegraph/
  graphify-out/
  ```
- ⬜ **Purge secrets from git history** with `git filter-repo` (or document that rotation is the accepted mitigation)

## 🔴 Phase 2 — High Priority (this week)

- ⬜ **Stop publishing DBs to GitHub Pages** — `deploy.yml` uploads `path: '.'`; either deploy only a `dist/` folder (index.html, app.js, styles.css, fonts/, icons/, manifest.json, favicon.png, config.js) or add an exclusion list to `actions/upload-pages-artifact`
- ⬜ **Untrack the 13 SQLite binaries (~150 MB)** — `git rm --cached legacy.sqlite migrationscripts/*.sqlite releases/*.sqlite pre-releases/*.sqlite`; move to Git LFS or GitHub Release artifacts
- ⬜ **Fix open proxy / SSRF in `turso-proxy/index.js`** — validate `?url=` target against a `*.turso.io` allowlist (currently forwards POST to any URL with `*` CORS)
- ⬜ **Remove `github_token` column** from `users` table + drop `localStorage.githubToken` caching; use a repo-scoped fine-grained token held only in CI secrets
- ⬜ **Commit `package-lock.json`** — run `npm install` once so CI builds are reproducible

## 🟡 Phase 3 — Medium Priority (next sprint)

- ⬜ **Server-side auth rework** — move the rw Turso token behind the Cloudflare Worker; browser gets scoped access only; replace client-side SHA-256 auth with real server-side sessions (kills the "DevTools = full DB access" problem)
- ⬜ **Fix SQL interpolation** at `app.js:931` — `WHERE category_id IN (${ids.join(',')})` → use `?,?,?` placeholders with args
- ⬜ **Pin CDN dependencies + add SRI hashes** — `unpkg.com/vue@3` (floating), `cdn.tailwindcss.com` (not for production), `esm.sh/@libsql/client/web`, sql.js, Univer/React in `spreadsheet.html`
- ⬜ **Delete legacy duplicates** — `app-v1.js`, `index-v1.html` (preserved in git history)
- ⬜ **Deduplicate auth logic** — shared between `app.js` and `spreadsheet.html`, will drift
- ⬜ **Fix `serve.js` hardcoded path** — `ROOT = '/Users/alihusainsorathiya/...'` → `__dirname`
- ⬜ **Move runtime schema migration out of the browser** — `app.js:255-259` runs `ALTER TABLE` on connect; do it via script/CI instead

## 🟢 Phase 4 — Hygiene (ongoing)

- ⬜ **Write a real README** — currently only badges; add description, setup, architecture, usage
- ⬜ **Update `PROJECT_REVIEW.md`** — remove token, correct the "Deployment Ready" claim given audit findings
- ⬜ **Consolidate `claude.md`** (66 B) with root CLAUDE.md intent
- ⬜ **Clean stale docs** — `docs/plans/` spec + `plan.md` reference another user's machine paths
- ⬜ **Fail fast in `deploy.yml`** if Turso secrets are empty (currently deploys a blank config silently via `TURSO_URL || TURSO_DB_URL` fallback)
- ⬜ **Reconsider `version.json` bot commits** — every DB publish churns main history; releases-only versioning is cleaner
- ⬜ **Add minimal CI checks** — at least `node --check` / eslint on JS files
- ⬜ **PWA decision** — `manifest.json` exists but no service worker; complete it or drop the manifest

---

## ✅ Known Good (don't touch)
- Parameterized queries in most DB calls
- DB-publish workflows (version auto-increment, table selection, branch choice)
- `migrate_legacy.py` documentation & ID-preservation logic
- Unsaved-changes tracking + destructive-action confirmations
