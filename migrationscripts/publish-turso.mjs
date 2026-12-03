#!/usr/bin/env node
/**
 * publish-turso.mjs
 * =================
 * Replace the content tables of a Turso database with a locally built
 * combined database.
 *
 * Only these tables are touched:
 *   languages, categories, item_translations, events, quran,
 *   quran_translations, legacy_bookmark_map
 *
 * Everything else (users, divine_pearl_* bookkeeping, sqlite_sequence) is
 * left alone. New rows are written to staging tables and swapped in one
 * transaction, so the CMS never sees a half-written database.
 *
 * Usage:
 *   node migrationscripts/publish-turso.mjs \
 *     --file migrationscripts/build/combined.sqlite \
 *     --url "$TURSO_URL" --token "$TURSO_TOKEN"
 *
 *   # write a rollback copy of the current remote content first
 *   node migrationscripts/publish-turso.mjs ... --backup /tmp/turso-backup.sqlite
 *
 *   # stage + validate without swapping
 *   node migrationscripts/publish-turso.mjs ... --dry-run
 */

import { createClient } from '@libsql/client';
import { DatabaseSync } from 'node:sqlite';
import fs from 'node:fs';

const CONTENT_TABLES = [
  'languages',
  'categories',
  'item_translations',
  'events',
  'quran',
  'quran_translations',
  'legacy_bookmark_map',
];

const CHUNK_ROWS = 500;

function parseArgs(argv) {
  const args = {
    file: 'migrationscripts/build/combined.sqlite',
    url: process.env.TURSO_URL,
    token: process.env.TURSO_TOKEN,
    backup: null,
    dryRun: false,
    chunk: CHUNK_ROWS,
  };
  for (let i = 2; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--file') args.file = argv[++i];
    else if (arg === '--url') args.url = argv[++i];
    else if (arg === '--token') args.token = argv[++i];
    else if (arg === '--backup') args.backup = argv[++i];
    else if (arg === '--chunk') args.chunk = Number(argv[++i]);
    else if (arg === '--dry-run') args.dryRun = true;
    else {
      console.error(`unknown argument: ${arg}`);
      process.exit(2);
    }
  }
  if (!args.url || !args.token) {
    console.error('error: --url and --token are required (or TURSO_URL / TURSO_TOKEN)');
    process.exit(2);
  }
  if (!fs.existsSync(args.file)) {
    console.error(`error: database not found: ${args.file}`);
    process.exit(2);
  }
  return args;
}

const quote = (name) => '"' + String(name).replace(/"/g, '""') + '"';

function chunks(items, size) {
  const out = [];
  for (let i = 0; i < items.length; i += size) out.push(items.slice(i, i + size));
  return out;
}

function makeClient(args) {
  return createClient({ url: args.url, authToken: args.token });
}

async function remoteCount(client, table) {
  const result = await client.execute(`SELECT count(*) AS c FROM ${quote(table)}`);
  return Number(result.rows[0].c);
}

async function backupRemote(client, path) {
  console.log(`  backup -> ${path}`);
  if (fs.existsSync(path)) fs.unlinkSync(path);
  const db = new DatabaseSync(path);
  try {
    for (const table of CONTENT_TABLES) {
      const ddlRow = (
        await client.execute(
          "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
          [table],
        )
      ).rows[0];
      if (!ddlRow?.sql) {
        console.log(`    ${table}: absent, skipped`);
        continue;
      }
      db.exec(ddlRow.sql);
      const rows = (await client.execute(`SELECT * FROM ${quote(table)}`)).rows;
      if (!rows.length) {
        console.log(`    ${table}: 0 rows`);
        continue;
      }
      const cols = Object.keys(rows[0]);
      const insert = db.prepare(
        `INSERT INTO ${quote(table)} (${cols.map(quote).join(',')}) ` +
          `VALUES (${cols.map(() => '?').join(',')})`,
      );
      db.exec('BEGIN');
      for (const row of rows) insert.run(...cols.map((c) => row[c] ?? null));
      db.exec('COMMIT');
      console.log(`    ${table}: ${rows.length} rows`);
    }
  } finally {
    db.close();
  }
}

function readLocal(local, table) {
  const ddl = local
    .prepare("SELECT sql FROM sqlite_master WHERE type='table' AND name=?")
    .get(table)?.sql;
  if (!ddl) throw new Error(`local database is missing table ${table}`);
  const columns = local
    .prepare(`PRAGMA table_info(${quote(table)})`)
    .all()
    .map((c) => c.name);
  const rows = local
    .prepare(`SELECT ${columns.map(quote).join(',')} FROM ${quote(table)}`)
    .all();
  const indexes = local
    .prepare(
      "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
    )
    .all(table)
    .map((r) => r.sql);
  return { ddl, columns, rows, indexes };
}

async function main() {
  const args = parseArgs(process.argv);
  const local = new DatabaseSync(args.file, { readOnly: true });
  const client = makeClient(args);

  console.log();
  console.log('  publish-turso');
  console.log('  ' + '='.repeat(62));
  console.log(`  source : ${args.file}`);
  console.log(`  target : ${args.url}`);
  console.log(`  mode   : ${args.dryRun ? 'dry run (no swap)' : 'replace content tables'}`);
  console.log();

  if (args.backup) await backupRemote(client, args.backup);

  const plan = CONTENT_TABLES.map((table) => ({ table, ...readLocal(local, table) }));

  // Remove staging tables from an interrupted previous run.
  for (const { table } of plan) {
    await client.execute(`DROP TABLE IF EXISTS ${quote('_stg_' + table)}`);
  }

  for (const { table, ddl, columns, rows } of plan) {
    const stagedDdl = ddl.replace(
      new RegExp('^CREATE TABLE (IF NOT EXISTS )?["\'\']?' + table + '["\'\']?'),
      `CREATE TABLE ${quote('_stg_' + table)}`,
    );
    if (stagedDdl === ddl) throw new Error(`could not rewrite DDL for ${table}`);
    await client.execute(stagedDdl);

    const insertSql =
      `INSERT INTO ${quote('_stg_' + table)} (${columns.map(quote).join(',')}) ` +
      `VALUES (${columns.map(() => '?').join(',')})`;

    let written = 0;
    for (const chunk of chunks(rows, args.chunk)) {
      await client.batch(
        chunk.map((row) => ({ sql: insertSql, args: columns.map((c) => row[c] ?? null) })),
        'write',
      );
      written += chunk.length;
    }
    console.log(`  staged ${table.padEnd(20)} ${String(written).padStart(8)} rows`);
  }

  if (args.dryRun) {
    console.log();
    console.log('  Dry run complete. Staging tables left in place for inspection.');
    console.log('  Re-run without --dry-run to swap them in.');
    console.log();
    return;
  }

  console.log();
  console.log('  swapping tables');
  // @libsql/client requires an args array on every batched statement, even
  // when the SQL has no placeholders.
  const swap = [];
  for (const { table } of plan) {
    // IF EXISTS covers a target that never had this table (e.g. a fresh dev DB).
    swap.push({ sql: `DROP TABLE IF EXISTS ${quote(table)}`, args: [] });
    swap.push({
      sql: `ALTER TABLE ${quote('_stg_' + table)} RENAME TO ${quote(table)}`,
      args: [],
    });
  }
  for (const { indexes } of plan) {
    for (const sql of indexes) swap.push({ sql, args: [] });
  }
  await client.batch(swap, 'write');

  console.log();
  console.log('  verifying');
  let failed = false;
  for (const { table, rows } of plan) {
    const remote = await remoteCount(client, table);
    const ok = remote === rows.length;
    if (!ok) failed = true;
    console.log(
      `    ${ok ? 'ok  ' : 'FAIL'} ${table.padEnd(20)} local ${String(rows.length).padStart(8)}  remote ${String(remote).padStart(8)}`,
    );
  }

  const fr = await client.execute("SELECT count(*) AS c FROM languages WHERE code = 'fr'");
  const frCount = Number(fr.rows[0].c);
  console.log(`    ${frCount === 0 ? 'ok  ' : 'FAIL'} fr language removed${frCount ? ' (' + frCount + ' left)' : ''}`);
  if (frCount !== 0) failed = true;

  // Prove the CMS accounts were not touched.
  const users = await client.execute('SELECT count(*) AS c FROM users');
  console.log(`    info users preserved: ${Number(users.rows[0].c)} rows`);

  local.close();
  if (failed) {
    console.log();
    console.error('  publish FAILED: table counts do not match');
    process.exit(1);
  }
  console.log();
  console.log('  published');
  console.log();
}

main().catch((err) => {
  console.error('Error:', err.message);
  process.exit(1);
});
