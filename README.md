<!-- GitHub Actions – Workflows -->
![Deploy](https://github.com/alihusains/dnaweb/actions/workflows/deploy.yml/badge.svg)

<!-- Repository status -->
![Issues](https://img.shields.io/github/issues/alihusains/dnaweb)
![Pull Requests](https://img.shields.io/github/issues-pr/alihusains/dnaweb)
![Last Commit](https://img.shields.io/github/last-commit/alihusains/dnaweb)
![License](https://img.shields.io/github/license/alihusains/dnaweb)
![Repo Size](https://img.shields.io/github/repo-size/alihusains/dnaweb)
![Version](https://img.shields.io/github/v/tag/alihusains/dnaweb)

----

## Run the app

The project ships both an ESM app entrypoint (`app.js`) and a bundled legacy snapshot (`app-v1.js`). The ESM version is the one loaded by `index.html`; `app-v1.js` is the prebuilt backup export for environments that cannot run modules.

```bash
node serve.cjs                                   # http://localhost:8080
```

The server also proxies Turso requests over CORS-friendly subdomains, e.g.:

```
https://<db>.turso.io.localhost:8080/...
```

## Smoke tests

End-to-end check that category content actually renders from the `item_translations`
table in the UI (click-through, empty categories, browser back, rapid navigation,
deep links):

```bash
node serve.cjs                                   # terminal 1: http://localhost:8080
npm i -D playwright && npx playwright install chromium
node tests/smoke-content-loading.cjs             # terminal 2
```

Override defaults with environment variables, e.g.:

```bash
SMOKE_EMAIL=you@example.com SMOKE_PASSWORD=secret \
SMOKE_PATH="Folder A|Folder B|Leaf name" SMOKE_ROWS=120 \
node tests/smoke-content-loading.cjs
```

