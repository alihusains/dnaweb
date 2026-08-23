# 🔍 Complete Project Audit — dnaweb (ShiaEssentials CMS)

**Date:** 2026 audit · **Repo:** github.com/alihusains/dnaweb · **Branch:** main (85 commits)
**Stack:** Vue 3 (CDN) + Tailwind (CDN) SPA · Turso/libSQL via browser client · GitHub Pages deploy · Cloudflare Worker proxy

---

## 🚨 CRITICAL — Fix Immediately

### 1. Live read-write database tokens committed to git
- `config.js` is **tracked in git** and contains real Turso JWTs for **production** and **dev** databases.
- The production token payload decodes to `{ a: "rw" }` with **no `exp` claim — it never expires** and has full read/write access.
- Tokens also appear **12× in git history** and in plaintext in `PROJECT_REVIEW.md`.
- **Impact:** Anyone who can read this repo (public or shared) owns your production database — read, modify, delete everything.
- **Fix:**
  1. **Rotate both Turso tokens NOW** (Turso dashboard → revoke & regenerate).
  2. `git rm --cached config.js`, add it to `.gitignore`.
  3. Purge history (`git filter-repo`) or treat the repo as compromised; scrub `PROJECT_REVIEW.md`.

### 2. The entire database is exposed to every browser — "auth" is cosmetic
- The app ships the **read/write DB token to the browser** (`config.js` / localStorage). Any visitor can open DevTools and run arbitrary SQL: read the `users` table, delete categories, drop tables.
- Login (SHA-256 in browser → `SELECT ... WHERE password_hash = ?`) provides **zero real security**:
  - Unsalted SHA-256 — the hash *is* the password; rainbow-tableable.
  - No server-side session, no rate limiting, no lockout.
  - Admin/editor role checks (`app.js:170`) are UI-only and trivially bypassed.
  - Session = localStorage timestamp (`cmsSessionExpiry`) — forgeable by the user.
- **Fix (real):** Put a thin backend in front (Cloudflare Worker you already have, or Turso service). The browser should never hold an rw token; the proxy should hold it and enforce auth/permissions server-side.
- **Fix (interim):** Use a **read-only** token for anything public; keep rw token out of the client entirely.

### 3. Entire repo (incl. 150 MB of databases) is published to GitHub Pages
- `deploy.yml` uploads `path: '.'` with no exclusions → `legacy.sqlite` (20 MB), `migrationscripts/production_export.sqlite`, `releases/*.sqlite`, etc. are **publicly downloadable** at `alihusains.github.io/dnaweb/legacy.sqlite`.
- Also bloats every deploy artifact massively.
- **Fix:** Add an exclusion list to `actions/upload-pages-artifact` (or deploy only a `dist/` folder):
  ```yaml
  with:
    path: '.'
    # or better: build a dist/ with only index.html, app.js, styles.css, fonts/, icons/, manifest.json, favicon.png, config.js
  ```

### 4. GitHub PAT stored in plaintext (DB + localStorage)
- `users.github_token` column stores a personal access token unencrypted; also cached in `localStorage.githubToken`. This token can trigger workflows and commit to the repo.
- **Fix:** Remove the column; use a fine-grained, repo-scoped, short-lived token held only in GitHub Actions secrets, or a dedicated bot deploy key.

### 5. Default credentials shipped in repo
- `setup_admin.sql` → `admin@shiaessentials.com` / `admin123`
- `setup_test_user.sql` → `test@local.com` / `test@123` (admin role)
- Combined with #2, anyone can log in as admin. **Fix:** rotate these passwords; keep seed SQL out of the repo or use generated strong passwords.

---

## 🔴 HIGH

### 6. Open proxy / SSRF vector
- `turso-proxy/index.js` (Cloudflare Worker) forwards POST to **any URL** passed via `?url=` with `Access-Control-Allow-Origin: *`. It's an open relay, not a Turso proxy.
- `serve.js` proxies any `*.turso.io.localhost` host — local-only, lower risk, same pattern.
- **Fix:** Validate the target host against an allowlist (`*.turso.io`), or require a shared secret header.

### 7. ~150 MB of SQLite binaries tracked in git
- 13 `.sqlite` files tracked (20 MB × 4, 14 MB × 3, …). Repo is 319 MB on disk; clones are slow and history grows forever.
- **Fix:** `git rm --cached` the binaries, add `*.sqlite` to `.gitignore`, use **Git LFS** or attach DBs to **GitHub Releases** (your publish workflows already make releases — publish artifacts there instead of committing them).

### 8. `.gitignore` is effectively empty
- Contains only `node_modules/`. Tracked junk: `.DS_Store`, `.codegraph/daemon.pid`, `graphify-out/` (tool caches), `config.js`, all sqlite files.
- `plan.md` claims ".gitignore added to protect config.js" — **it isn't**.
- **Fix:**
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

### 9. No `package-lock.json`
- `package.json` declares `@libsql/client` + `better-sqlite3` but no lockfile → non-reproducible builds in CI (`npm install` in publish workflows).
- **Fix:** run `npm install` once and commit `package-lock.json`.

---

## 🟡 MEDIUM

### 10. SQL built by string interpolation
- `app.js:931` — `WHERE category_id IN (${[...allNeededIds].join(',')})`. Values come from DB rows (low risk today) but the pattern invites injection if inputs ever change.
- **Fix:** generate `?,?,?` placeholders and pass args.

### 11. Unpinned CDN dependencies, no SRI
- `unpkg.com/vue@3` (floating version), `cdn.tailwindcss.com` (explicitly **not for production**), `esm.sh/@libsql/client/web`, sql.js, Univer/React in `spreadsheet.html` — none pinned, none with `integrity` hashes.
- **Impact:** supply-chain risk + silent breakage on upstream updates.
- **Fix:** pin exact versions and add `integrity`/`crossorigin` attributes; vendor critical files.

### 12. Dead/duplicate code in repo
- `app-v1.js` (40 KB) + `index-v1.html` (72 KB) are legacy copies of the live `app.js`/`index.html`.
- Auth logic duplicated between `app.js` and `spreadsheet.html` (will drift).
- **Fix:** delete v1 files (they're in git history), extract shared auth into one module.

### 13. `serve.js` hardcodes another machine's path
- `ROOT = '/Users/alihusainsorathiya/Documents/projects/dnaweb'` — won't run anywhere else.
- **Fix:** `const ROOT = __dirname;`

### 14. Client-side schema migration at runtime
- `app.js:255-259` runs `ALTER TABLE categories ADD COLUMN ...` on connect if a column is missing. Runtime DDL from the browser is fragile and races between concurrent users.
- **Fix:** run migrations via a script/CI, not app boot.

---

## 🟢 LOW / Hygiene

| # | Issue | Fix |
|---|---|---|
| 15 | `README.md` is only badges — no description, setup, or usage | Add real README |
| 16 | `PROJECT_REVIEW.md` contains a leaked JWT + claims "Deployment Ready" | Remove token, update status |
| 17 | `claude.md` (66 B) duplicates root CLAUDE.md intent | Consolidate |
| 18 | `docs/plans/` has one 36-line spec; plan.md references a different user's path | Clean up stale docs |
| 19 | `deploy.yml` secret fallback chain (`TURSO_URL \|\| TURSO_DB_URL`) silently deploys empty config if secret missing | Fail fast: validate secrets non-empty before upload |
| 20 | `version.json` bumped by bot commits on `main` — every publish creates a commit, churning history | Consider releases-only versioning |
| 21 | No tests, no linting, no CI checks of any kind | Add at minimum `node --check` / eslint |
| 22 | `manifest.json` PWA present but no service worker registered | Either complete PWA or drop manifest |

---

## ✅ What's Working Well
- Parameterized queries used in most DB calls (`dbExecute({sql, args})`).
- Branch-aware config (production/dev) with clean switching UX.
- GitHub Actions pipeline for DB publishing is thoughtfully structured (version auto-increment, table selection, branch choice).
- Unsaved-changes tracking + confirmation dialogs for destructive actions.
- Migration scripts (`migrate_legacy.py`) are well-documented with ID-preservation + bookmark mapping.

---

## 📋 Recommended Action Order

1. **Today:** Rotate both Turso tokens + admin passwords. Remove tokens from `PROJECT_REVIEW.md`.
2. **Today:** `git rm --cached config.js *.sqlite .DS_Store .codegraph graphify-out`, fix `.gitignore`, commit. Purge history with `git filter-repo` (or accept rotation as mitigation).
3. **This week:** Exclude DBs/scripts from the Pages artifact (or deploy a `dist/`).
4. **This week:** Allowlist the Worker proxy target; remove `github_token` column.
5. **Next sprint:** Move DB credentials server-side (Worker proxy holding the rw token, browser gets scoped access). Replace SHA-256 client auth with real server-side sessions.
6. **Ongoing:** Pin CDNs + SRI, delete v1 files, add lockfile, real README, basic CI checks.

---

*Note: CODEX review reminder — every change above should land as a reviewable PR, starting with the security fixes.*
