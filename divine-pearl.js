// ============================================================
// Divine Pearl — Guided Import Wizard
// ------------------------------------------------------------
// Goal: every language in the CMS ends up with the SAME
// structure (same categories, same items). The wizard reads a
// Divine Pearls SQLite file (plain or AES-256-CTR encrypted
// AppDb.dat), detects which languages it contains, and lets the
// user pick per-language options in plain English:
//
//   • Language found in file  → Import it (toggle)
//   • Language NOT in file    → Leave as-is / Copy structure
//     with English placeholders / Create empty structure
//   • Unknown columns         → Ignore or "import as new column"
//
// One click imports every selected language with backup +
// per-language undo. Wired into app.js via createDivinePearl().
// ============================================================

const { reactive, computed } = Vue;

// --- AppDb.dat decryption scheme (verified against DatabaseCryptoUtil.java:
// --- PBKDF2WithHmacSHA1, 10,000 iterations, 256-bit key, salt "NamazDuasSalt026",
// --- first 16 bytes = IV, AES/CTR/NoPadding). Password entered at runtime.
const DP_SALT = new Uint8Array([78, 97, 109, 97, 122, 68, 117, 97, 115, 83, 97, 108, 116, 48, 50, 54]);
const DP_ITERATIONS = 10000;

const CHUNK_SIZE = 100;
const FTS_TABLE_FILTER = /(_fts|_docsize|_segdir|_segments|_stat$|android_metadata|sqlite_)/i;
const LANG_COL_RE = /^([a-z]{2,3})_(name|description|istrans|content|translation|transliteration)$/i;

const formatBytes = (n) => {
    if (!n && n !== 0) return '';
    const units = ['B', 'KB', 'MB', 'GB'];
    let i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    return `${n.toFixed(i ? 1 : 0)} ${units[i]}`;
};

const truncate = (v, len = 60) => {
    if (v == null) return '';
    const s = String(v).replace(/\s+/g, ' ');
    return s.length > len ? s.slice(0, len) + '…' : s;
};

const clean = (v) => {
    if (v == null) return null;
    const s = String(v).trim();
    return s === '' ? null : s;
};

const sanitizeCol = (name) => 'dp_' + String(name).toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '');

export function createDivinePearl(deps) {
    const {
        dbExecute, dbBatch, initSqlWasm, downloadFile,
        error, currentUser,
        languages, fetchLanguages, allCategories, fetchAllCategories
    } = deps;

    // sql.js handle + raw table rows — deliberately NOT reactive (large objects)
    let srcDb = null;
    let catRows = [];     // raw rows of the detected Category table
    let itemRows = [];    // raw rows of the detected Item table

    const state = reactive({
        step: 1,                       // 1 upload · 2 plan · 3 review/import
        file: { name: null, size: null },
        encrypted: false,
        password: '',
        parsing: false,

        // analysis results
        categoryTable: null,
        itemTable: null,
        foundLangs: [],                // [{ code, name, catFilled, catTotal, itemFilled, itemTotal }]
        missingLangs: [],              // CMS languages not present in the file
        extraCols: [],                 // [{ key, table, col, filled, total, action:'ignore'|'add' }]
        plan: {},                      // code -> { import:bool, fillGaps:bool, missing:'skip'|'copy'|'empty' }

        scan: null,                    // quick data-quality scan results
        scanning: false,

        importing: false,
        progress: { message: '', percent: 0 },
        lastResult: null,
        history: [],
        rollingBack: null,
    });

    // ============================================================
    // Decryption
    // ============================================================
    const decryptAppDb = async (buffer, password) => {
        const raw = new Uint8Array(buffer);
        if (raw.length < 17) throw new Error('File too small to contain an IV + payload.');
        const iv = raw.slice(0, 16);
        const ciphertext = raw.subarray(16);
        const keyMaterial = await crypto.subtle.importKey(
            'raw', new TextEncoder().encode(password), 'PBKDF2', false, ['deriveKey']);
        const key = await crypto.subtle.deriveKey(
            { name: 'PBKDF2', salt: DP_SALT, iterations: DP_ITERATIONS, hash: 'SHA-1' },
            keyMaterial, { name: 'AES-CTR', length: 256 }, false, ['decrypt']);
        const plain = await crypto.subtle.decrypt({ name: 'AES-CTR', counter: iv, length: 64 }, key, ciphertext);
        const bytes = new Uint8Array(plain);
        if (!new TextDecoder().decode(bytes.slice(0, 15)).startsWith('SQLite format 3')) {
            throw new Error('Decryption produced no valid SQLite header — wrong password?');
        }
        return bytes;
    };

    // ============================================================
    // Upload + introspection
    // ============================================================
    const onFilePicked = async (event) => {
        const f = event.target.files && event.target.files[0];
        if (f) await loadFile(f);
        event.target.value = '';
    };

    const loadFile = async (file) => {
        state.parsing = true;
        state.lastResult = null;
        try {
            const buffer = await file.arrayBuffer();
            let bytes = new Uint8Array(buffer);
            const header = new TextDecoder().decode(bytes.slice(0, 6));
            const looksEncrypted = !header.startsWith('SQLite');
            if (state.encrypted || looksEncrypted) {
                if (!state.password) throw new Error('This file is not a plain SQLite database. Tick "Encrypted file" and enter the decryption password.');
                bytes = await decryptAppDb(buffer, state.password);
            }
            const SQL = await initSqlWasm();
            if (srcDb) { try { srcDb.close(); } catch { /* ignore */ } }
            srcDb = new SQL.Database(bytes);
            state.file = { name: file.name, size: formatBytes(file.size) };
            await analyze();
            state.step = 2;
        } catch (err) {
            error.value = 'Divine Pearl: ' + err.message;
        } finally {
            state.parsing = false;
        }
    };

    const tableInfo = (name) => {
        const countRes = srcDb.exec(`SELECT COUNT(*) FROM "${name}"`);
        const rowCount = countRes[0].values[0][0];
        const infoRes = srcDb.exec(`PRAGMA table_info("${name}")`);
        const colNames = infoRes.length ? infoRes[0].values.map(r => r[1]) : [];
        return { name, rowCount, colNames };
    };

    const loadRows = (table) => {
        const rows = [];
        const stmt = srcDb.prepare(`SELECT * FROM "${table}"`);
        while (stmt.step()) rows.push(stmt.getAsObject());
        stmt.free();
        return rows;
    };

    const countFilled = (rows, col) =>
        rows.reduce((n, r) => n + (clean(r[col]) != null ? 1 : 0), 0);

    // ============================================================
    // Analysis — detect tables, languages, gaps, extra columns
    // ============================================================
    const analyze = async () => {
        const namesRes = srcDb.exec("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name");
        const names = (namesRes.length ? namesRes[0].values.map(r => r[0]) : []).filter(n => !FTS_TABLE_FILTER.test(n));

        // Detect Category / Item tables by their columns
        let catTable = null, itemTable = null;
        const infos = {};
        for (const n of names) {
            try { infos[n] = tableInfo(n); } catch { /* skip */ }
        }
        for (const n of names) {
            const cols = infos[n].colNames.map(c => c.toLowerCase());
            if (!catTable && cols.includes('code') && cols.some(c => c === 'parentcode' || c === 'parent_id')) catTable = n;
            else if (!itemTable && cols.some(c => c === 'categorycode' || c === 'category_id') && cols.some(c => c === 'arabic' || c === 'translation' || c === 'content')) itemTable = n;
        }
        // Fallback: name-based guess
        if (!catTable) catTable = names.find(n => /categor/i.test(n)) || null;
        if (!itemTable) itemTable = names.find(n => /^items?$|dua|hadith|ziyarat/i.test(n)) || null;
        if (!catTable) throw new Error('Could not find a Category table (needs "code" + "parentCode" columns) in this file.');

        state.categoryTable = catTable;
        state.itemTable = itemTable;
        catRows = loadRows(catTable);
        itemRows = itemTable ? loadRows(itemTable) : [];

        // Detect languages from prefixed columns (ur_name, ro_translation, …)
        const langCodes = new Set();
        const scanCols = (cols) => {
            for (const c of cols) {
                const m = String(c).match(LANG_COL_RE);
                if (m) langCodes.add(m[1].toLowerCase());
            }
        };
        scanCols(infos[catTable].colNames);
        if (itemTable) scanCols(infos[itemTable].colNames);
        // Base (unprefixed) name/translation columns = English in Divine Pearls format
        const catCols = infos[catTable].colNames.map(c => c.toLowerCase());
        const itemCols = itemTable ? infos[itemTable].colNames.map(c => c.toLowerCase()) : [];
        const hasBase = catCols.includes('name') || itemCols.includes('translation');
        if (hasBase) langCodes.add('en');

        const langName = (code) => {
            const l = (languages.value || []).find(x => x.code === code);
            if (l) return l.name;
            const known = { en: 'English', ur: 'Urdu', ro: 'Roman Urdu', az: 'Azerbaijani', ar: 'Arabic', gu: 'Gujarati', fr: 'French', hi: 'Hindi' };
            return known[code] || code.toUpperCase();
        };

        const found = [...langCodes].filter(c => c !== 'ar').sort().map(code => {
            const nameCol = code === 'en' ? 'name' : `${code}_name`;
            const trCol = code === 'en' ? 'translation' : `${code}_translation`;
            const catHas = catCols.includes(nameCol);
            const itemHas = itemCols.includes(trCol);
            return {
                code,
                name: langName(code),
                catFilled: catHas ? countFilled(catRows, nameCol) : 0,
                catTotal: catRows.length,
                itemFilled: itemHas ? countFilled(itemRows, trCol) : 0,
                itemTotal: itemRows.length,
                inFile: catHas || itemHas,
            };
        });
        state.foundLangs = found.filter(l => l.inFile);

        // CMS languages missing from the file
        const cmsLangs = (languages.value || []).filter(l => l.code !== 'ar');
        state.missingLangs = cmsLangs
            .filter(l => !state.foundLangs.some(f => f.code === l.code))
            .map(l => ({ code: l.code, name: l.name }));

        // Extra (unmapped) columns the user may want to keep
        const knownCatCols = new Set(['id', 'code', 'parentcode', 'parent_code', 'name', 'istrans', 'localmp3', 'onlinemp3', 'name_normalized', 'favcode', 'isfavourite']);
        const knownItemCols = new Set(['id', 'quoteid', 'categorycode', 'arabic', 'translation', 'transliteration', 'content', 'isvisible']);
        const extras = [];
        const pushExtra = (table, col, rows) => {
            const filled = countFilled(rows, col);
            if (filled === 0) return; // completely empty → silently ignore
            extras.push({ key: `${table}.${col}`, table, col, filled, total: rows.length, action: 'ignore' });
        };
        for (const c of infos[catTable].colNames) {
            const lc = c.toLowerCase();
            if (knownCatCols.has(lc) || LANG_COL_RE.test(c)) continue;
            pushExtra(catTable, c, catRows);
        }
        for (const c of (itemTable ? infos[itemTable].colNames : [])) {
            const lc = c.toLowerCase();
            if (knownItemCols.has(lc) || LANG_COL_RE.test(c)) continue;
            pushExtra(itemTable, c, itemRows);
        }
        state.extraCols = extras;

        // Default plan: import everything found (with English gap-filling on),
        // leave missing languages as-is.
        const plan = {};
        for (const l of state.foundLangs) plan[l.code] = { import: true, fillGaps: true };
        for (const l of state.missingLangs) plan[l.code] = { import: false, missing: 'skip' };
        state.plan = plan;
        state.scan = null;
        state.lastResult = null;
    };

    // ============================================================
    // Plan helpers (bound to UI)
    // ============================================================
    const toggleLang = (code) => {
        state.plan[code].import = !state.plan[code].import;
        state.scan = null;
    };
    const toggleFillGaps = (code) => {
        state.plan[code].fillGaps = !state.plan[code].fillGaps;
        state.scan = null;
    };
    const setMissingOption = (code, option) => {
        state.plan[code].missing = option;
        state.plan[code].import = option !== 'skip';
        state.scan = null;
    };
    const setExtraAction = (key, action) => {
        const e = state.extraCols.find(x => x.key === key);
        if (e) e.action = action;
    };

    const selectedFound = computed(() => state.foundLangs.filter(l => state.plan[l.code]?.import));
    const selectedMissing = computed(() => state.missingLangs.filter(l => (state.plan[l.code]?.missing || 'skip') !== 'skip'));
    const templateLang = computed(() => {
        // Structure source for copy/empty jobs — prefer English
        if (selectedFound.value.some(l => l.code === 'en')) return 'en';
        return selectedFound.value[0]?.code || null;
    });
    const addedCols = computed(() => state.extraCols.filter(e => e.action === 'add'));

    // True when a previous (interrupted) run left work behind, so the next
    // click resumes instead of starting over.
    const hasResumableProgress = computed(() =>
        (state.lastResult && !state.lastResult.ok) ||
        state.history.some(b => b.status === 'failed' || b.status === 'in_progress'));

    const planSummary = computed(() => {
        const lines = [];
        for (const l of selectedFound.value) {
            const p = state.plan[l.code];
            const items = p.fillGaps ? l.itemTotal : l.itemFilled;
            lines.push({
                code: l.code, label: l.name,
                cats: l.catTotal, items,
                note: p.fillGaps && l.itemFilled < l.itemTotal
                    ? `${(l.itemTotal - l.itemFilled).toLocaleString()} items will use English text as fallback`
                    : null
            });
        }
        for (const l of selectedMissing.value) {
            const opt = state.plan[l.code].missing;
            lines.push({
                code: l.code, label: l.name,
                cats: '—', items: '—',
                note: opt === 'copy' ? 'Structure copied from ' + (templateLang.value || '…').toUpperCase() + ' with English placeholder text'
                    : 'Structure created empty (fill in translations later)'
            });
        }
        return lines;
    });

    // ============================================================
    // Quick quality scan (runs when entering the review step)
    // ============================================================
    const runScan = async () => {
        state.scanning = true;
        try {
            const mojibakeRe = /Ã[\u0080-\u00BF]|Â[\u0080-\u00BF]/;
            let corrupt = 0, html = 0, orphanCodes = 0;
            const catCodes = new Set(catRows.map(r => clean(r.code)).filter(Boolean).map(String));
            const check = (v) => {
                if (typeof v !== 'string') return;
                if (v.includes('\uFFFD')) corrupt++;
                else if (mojibakeRe.test(v)) corrupt++;
                if (/<[a-z][\s\S]*?>/i.test(v)) html++;
            };
            for (const r of catRows) { check(r.name); }
            for (const r of itemRows) {
                check(r.arabic); check(r.translation);
                const cc = clean(r.categoryCode ?? r.category_code);
                if (cc != null && !catCodes.has(String(cc))) orphanCodes++;
            }
            state.scan = { corrupt, html, orphanCodes, done: true };
            state.step = 3;
        } catch (err) {
            error.value = 'Scan failed: ' + err.message;
        } finally {
            state.scanning = false;
        }
    };

    // ============================================================
    // Registry (Turso tables) — same schema as before
    // ============================================================
    const ensureRegistry = async () => {
        await dbExecute(`CREATE TABLE IF NOT EXISTS divine_pearl_imports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id TEXT NOT NULL UNIQUE,
            source_file TEXT,
            source_table TEXT,
            target_table TEXT NOT NULL,
            target_language TEXT,
            mode TEXT,
            parent_batch_id TEXT,
            mapping_json TEXT,
            row_count INTEGER DEFAULT 0,
            backed_up_rows INTEGER DEFAULT 0,
            status TEXT DEFAULT 'completed',
            created_by TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )`);
        await dbExecute(`CREATE TABLE IF NOT EXISTS divine_pearl_import_rows (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id TEXT NOT NULL,
            target_table TEXT NOT NULL,
            inserted_id INTEGER NOT NULL
        )`);
        await dbExecute(`CREATE INDEX IF NOT EXISTS idx_dp_rows_batch ON divine_pearl_import_rows(batch_id)`);
        await dbExecute(`CREATE TABLE IF NOT EXISTS divine_pearl_code_map (
            batch_id TEXT NOT NULL,
            source_code TEXT NOT NULL,
            new_id INTEGER NOT NULL,
            PRIMARY KEY (batch_id, source_code)
        )`);
    };

    const fetchHistory = async () => {
        try {
            const res = await dbExecute("SELECT * FROM divine_pearl_imports ORDER BY id DESC LIMIT 50");
            state.history = res.rows;
        } catch { state.history = []; }
    };

    // ============================================================
    // Backup snapshot
    // ============================================================
    const snapshotTable = async (tableName, batchId) => {
        const res = await withRetry(() => dbExecute(`SELECT * FROM ${tableName}`));
        const rows = res.rows;
        const SQL = await initSqlWasm();
        const bkp = new SQL.Database();
        if (rows.length > 0) {
            const cols = Object.keys(rows[0]);
            bkp.run(`CREATE TABLE "${tableName}" (${cols.map(c => `"${c}"`).join(', ')})`);
            const stmt = bkp.prepare(`INSERT INTO "${tableName}" VALUES (${cols.map(() => '?').join(',')})`);
            for (const r of rows) stmt.run(cols.map(c => r[c] ?? null));
            stmt.free();
        } else {
            bkp.run(`CREATE TABLE "${tableName}" (placeholder INTEGER)`);
        }
        downloadFile(bkp.export(), `divine_pearl_backup_${tableName}_${batchId}.sqlite`);
        bkp.close();
        return rows.length;
    };

    // ============================================================
    // New-column support ("import as new column")
    // ============================================================
    const existingColumns = async (table) => {
        try {
            const res = await dbExecute(`SELECT * FROM ${table} LIMIT 1`);
            return (res.columns || []).map(c => String(c).toLowerCase());
        } catch { return []; }
    };

    const ensureExtraColumns = async () => {
        // Returns map: key -> new column name actually present on the target table
        const present = { categories: await existingColumns('categories'), item_translations: await existingColumns('item_translations') };
        const map = {};
        for (const e of addedCols.value) {
            const target = e.table === state.categoryTable ? 'categories' : 'item_translations';
            const newCol = sanitizeCol(e.col);
            if (!present[target].includes(newCol.toLowerCase())) {
                await execRetry(`ALTER TABLE ${target} ADD COLUMN ${newCol} TEXT`);
            }
            map[e.key] = { target, newCol, sourceCol: e.col };
        }
        return map;
    };

    // ============================================================
    // Import engine
    // ============================================================
    const newBatchId = (tag) => `dp_${Date.now()}_${tag}_${Math.random().toString(36).slice(2, 6)}`;

    const getMaxId = async (table) => {
        const res = await withRetry(() => dbExecute(`SELECT MAX(id) AS m FROM ${table}`));
        return (res.rows[0] && res.rows[0].m) || 0;
    };

    // --- Retry helpers: transient network errors ("Load failed", fetch drops,
    // --- Turso 5xx) are retried with backoff before surfacing to the user.
    const withRetry = async (fn, attempts = 4) => {
        let lastErr;
        for (let a = 1; a <= attempts; a++) {
            try { return await fn(); }
            catch (err) {
                lastErr = err;
                const msg = String(err?.message || err);
                const transient = /load failed|fetch|network|timeout|aborted|socket|50[0-9]|temporar/i.test(msg);
                if (!transient || a === attempts) throw err;
                await new Promise(r => setTimeout(r, 1000 * Math.pow(2, a - 1)));
            }
        }
        throw lastErr;
    };
    const execRetry = (stmt) => withRetry(() => dbExecute(stmt));
    const batchRetry = (stmts) => withRetry(() => dbBatch(stmts));

    // --- Batch lifecycle: a batch is registered as 'in_progress' BEFORE any
    // --- rows are written, and inserted ids are recorded per chunk. That way a
    // --- crash mid-import still leaves an undoable, resumable record.
    const startBatch = async (batchId, targetTable, lang, mode, backedUp, parentBatch, extra) => {
        await execRetry({
            sql: `INSERT INTO divine_pearl_imports
                  (batch_id, source_file, source_table, target_table, target_language, mode, parent_batch_id, mapping_json, row_count, backed_up_rows, status, created_by)
                  VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, 'in_progress', ?)`,
            args: [
                batchId, state.file.name,
                targetTable === 'categories' ? state.categoryTable : state.itemTable,
                targetTable, lang, mode, parentBatch || null,
                JSON.stringify(extra || {}), backedUp,
                currentUser.value?.email || 'unknown'
            ]
        });
    };

    const finishBatch = async (batchId, status, rowCount) => {
        await execRetry({
            sql: 'UPDATE divine_pearl_imports SET status = ?, row_count = ? WHERE batch_id = ?',
            args: [status, rowCount, batchId]
        });
    };

    // --- Write data stmts + their registry rows together, chunk by chunk.
    // --- On transient failure we verify which ids already landed (the server
    // --- may have committed while the response was lost) and only retry the rest.
    const writeTracked = async (batchId, targetTable, stmts, insertedIds, setProgress, label) => {
        const total = stmts.length;
        let i = 0;
        while (i < total) {
            const chunk = stmts.slice(i, i + CHUNK_SIZE);
            const chunkIds = insertedIds.slice(i, i + CHUNK_SIZE);
            try {
                await withRetry(async () => {
                    // Filter out ids that already exist (safe re-entry after a lost response)
                    const check = await dbExecute({
                        sql: `SELECT id FROM ${targetTable} WHERE id IN (${chunkIds.map(() => '?').join(',')})`,
                        args: chunkIds
                    });
                    const existing = new Set(check.rows.map(r => r.id));
                    const keep = chunk.map((s, idx) => existing.has(chunkIds[idx]) ? null : { s, id: chunkIds[idx] }).filter(Boolean);
                    if (keep.length === 0) return;
                    const recStmts = keep.map(k => ({
                        sql: 'INSERT INTO divine_pearl_import_rows (batch_id, target_table, inserted_id) VALUES (?, ?, ?)',
                        args: [batchId, targetTable, k.id]
                    }));
                    await dbBatch([...keep.map(k => k.s), ...recStmts]);
                });
            } catch (err) {
                throw err;
            }
            i += CHUNK_SIZE;
            setProgress(`${label} ${Math.min(i, total).toLocaleString()} of ${total.toLocaleString()}`,
                Math.round((Math.min(i, total) / Math.max(total, 1)) * 100));
        }
    };

    const topoSortCategories = (rows) => {
        const byCode = new Map(rows.filter(r => clean(r.code) != null).map(r => [String(clean(r.code)), r]));
        const placed = new Set();
        const sorted = [];
        const isRoot = (r) => {
            const pc = clean(r.parentCode ?? r.parent_code);
            return pc == null || !byCode.has(String(pc));
        };
        let queue = rows.filter(isRoot);
        let guard = 0;
        while (queue.length && guard++ < 200) {
            const next = [];
            for (const r of queue) {
                if (placed.has(r)) continue;
                placed.add(r);
                sorted.push(r);
            }
            for (const r of rows) {
                if (placed.has(r)) continue;
                const pc = String(clean(r.parentCode ?? r.parent_code));
                if (byCode.has(pc) && placed.has(byCode.get(pc))) next.push(r);
            }
            queue = next;
        }
        for (const r of rows) if (!placed.has(r)) sorted.push(r);
        return sorted;
    };

    // --- Import categories for one language found in the file.
    // --- Returns { insertedIds, records } where records feed clone jobs.
    const importFoundCategories = async (lang, extraColMap, setProgress) => {
        const batchId = newBatchId(`${lang}_cats`);
        const backedUp = await snapshotTable('categories', batchId);
        const baseId = await getMaxId('categories');

        // Hang under the language's existing root if there is one
        let rootParentId = null;
        const rootRes = await execRetry({
            sql: 'SELECT id FROM categories WHERE language_code = ? AND parent_id IS NULL ORDER BY id LIMIT 1',
            args: [lang]
        });
        if (rootRes.rows.length > 0) {
            rootParentId = rootRes.rows[0].id;
        } else {
            const langRow = (languages.value || []).find(l => l.code === lang);
            const rootId = baseId + 1;
            await execRetry({
                sql: `INSERT INTO categories (id, parent_id, sequence, lang_name, english_name, is_trans, is_last_level, language_code)
                      VALUES (?, NULL, 1, ?, ?, 0, 0, ?)`,
                args: [rootId, langRow ? langRow.name : lang, `Divine Pearl (${lang})`, lang]
            });
            rootParentId = rootId;
        }

        const sorted = topoSortCategories(catRows);
        const codeToNewId = new Map();
        const insertedIds = [];
        const records = [];
        let nextId = (await getMaxId('categories')) + 1;
        const seqCounter = new Map();
        const referencedCodes = new Set(
            catRows.map(r => clean(r.parentCode ?? r.parent_code)).filter(Boolean).map(String));

        const catExtras = Object.values(extraColMap).filter(e => e.target === 'categories');
        const extraSelect = catExtras.map(e => e.newCol).join(catExtras.length ? ', ' : '');
        const extraPlaceholders = catExtras.map(() => '?').join(catExtras.length ? ', ' : '');

        const stmts = [];
        for (const row of sorted) {
            const id = nextId++;
            const pc = clean(row.parentCode ?? row.parent_code);
            let parentId = (pc != null && codeToNewId.has(String(pc))) ? codeToNewId.get(String(pc)) : rootParentId;
            const parentKey = parentId;
            const seq = (seqCounter.get(parentKey) || 0) + 1;
            seqCounter.set(parentKey, seq);
            const code = clean(row.code);
            const englishName = clean(row.name) || code || `Category ${id}`;
            const langName = clean(row[`${lang}_name`]) || englishName; // categories always need a display name
            const isTrans = (clean(row[`${lang}_isTrans`]) ?? clean(row.isTrans)) ? 1 : 0;
            const isLastLevel = code != null && referencedCodes.has(String(code)) ? 0 : 1;

            const extraVals = catExtras.map(e => clean(row[e.sourceCol]));
            stmts.push({
                sql: `INSERT INTO categories (id, parent_id, sequence, lang_name, english_name, audio_url, local_audio_url, is_trans, is_last_level, language_code${catExtras.length ? ', ' + extraSelect : ''})
                      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?${catExtras.length ? ', ' + extraPlaceholders : ''})`,
                args: [id, parentId, seq, langName, englishName,
                    clean(row.onlineMp3), clean(row.localMp3),
                    isTrans, isLastLevel, lang, ...extraVals]
            });
            insertedIds.push(id);
            if (code != null) codeToNewId.set(String(code), id);
            records.push({ code, parentCode: pc != null ? String(pc) : null, newId: id, parentId, sequence: seq, englishName, langName, isTrans, isLastLevel,
                audioUrl: clean(row.onlineMp3), localAudioUrl: clean(row.localMp3),
                extras: Object.fromEntries(catExtras.map(e => [e.newCol, clean(row[e.sourceCol])])) });
        }

        const total = stmts.length;
        await startBatch(batchId, 'categories', lang, 'from-file', backedUp, null, { extraColumns: catExtras.map(e => e.newCol) });
        try {
            await writeTracked(batchId, 'categories', stmts, insertedIds, setProgress, `Adding ${lang} categories…`);
        } catch (err) {
            await finishBatch(batchId, 'failed', insertedIds.length).catch(() => {});
            throw err;
        }

        // Persist code map + registry
        const mapStmts = [...codeToNewId.entries()].map(([code, id]) => ({
            sql: 'INSERT INTO divine_pearl_code_map (batch_id, source_code, new_id) VALUES (?, ?, ?)',
            args: [batchId, code, id]
        }));
        for (let i = 0; i < mapStmts.length; i += 500) await batchRetry(mapStmts.slice(i, i + 500));
        await finishBatch(batchId, 'completed', insertedIds.length);
        return { batchId, insertedIds, records, codeToNewId };
    };

    // --- Import items for one language found in the file.
    const importFoundItems = async (lang, catResult, extraColMap, setProgress) => {
        const batchId = newBatchId(`${lang}_items`);
        const backedUp = await snapshotTable('item_translations', batchId);
        const fillGaps = state.plan[lang].fillGaps;
        const baseId = await getMaxId('item_translations');
        const langRow = (languages.value || []).find(l => l.code === lang);
        const langTitle = langRow ? langRow.name : lang;

        const itemExtras = Object.values(extraColMap).filter(e => e.target === 'item_translations');
        const extraSelect = itemExtras.map(e => e.newCol).join(itemExtras.length ? ', ' : '');
        const extraPlaceholders = itemExtras.map(() => '?').join(itemExtras.length ? ', ' : '');

        const insertedIds = [];
        const records = [];
        const seqCounter = new Map();
        let nextId = baseId;
        let skipped = 0;
        const stmts = [];

        for (const row of itemRows) {
            const cc = clean(row.categoryCode ?? row.category_code);
            const categoryId = cc != null ? (catResult.codeToNewId.get(String(cc)) ?? null) : null;
            if (categoryId == null) { skipped++; continue; }

            const langTr = clean(row[`${lang}_translation`]);
            const baseTr = clean(row.translation);
            const translation = langTr || (fillGaps ? baseTr : null);
            if (!fillGaps && !langTr) { skipped++; continue; } // only import items that have this language's text

            nextId++;
            const seq = (seqCounter.get(categoryId) || 0) + 1;
            seqCounter.set(categoryId, seq);
            const arabic = clean(row.arabic);
            const translit = clean(row[`${lang}_transliteration`]) || clean(row.transliteration);
            const isVisible = (clean(row.isVisible) ?? 1) ? 1 : 0;
            const extraVals = itemExtras.map(e => clean(row[e.sourceCol]));

            stmts.push({
                sql: `INSERT INTO item_translations (id, category_id, sequence, language_title, arabic, translation, transliteration, is_visible, english${itemExtras.length ? ', ' + extraSelect : ''})
                      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?${itemExtras.length ? ', ' + extraPlaceholders : ''})`,
                args: [nextId, categoryId, seq, langTitle, arabic, translation, translit, isVisible, baseTr, ...extraVals]
            });
            insertedIds.push(nextId);
            records.push({ categoryCode: cc, sequence: seq, arabic, translation, translit, isVisible, english: baseTr,
                extras: Object.fromEntries(itemExtras.map(e => [e.newCol, clean(row[e.sourceCol])])) });
        }

        const total = stmts.length;
        await startBatch(batchId, 'item_translations', lang, 'from-file', backedUp, catResult.batchId,
            { skipped, extraColumns: itemExtras.map(e => e.newCol) });
        try {
            await writeTracked(batchId, 'item_translations', stmts, insertedIds, setProgress, `Adding ${lang} items…`);
        } catch (err) {
            await finishBatch(batchId, 'failed', insertedIds.length).catch(() => {});
            throw err;
        }
        await finishBatch(batchId, 'completed', insertedIds.length);
        return { batchId, insertedIds, records, skipped };
    };

    // --- Clone a structure for a language NOT in the file (copy / empty).
    const importClonedLang = async (lang, mode, template, setProgress) => {
        // mode: 'copy' (English placeholders) | 'empty' (blank text)
        const langRow = (languages.value || []).find(l => l.code === lang);
        const langTitle = langRow ? langRow.name : lang;

        // Categories
        const catBatch = newBatchId(`${lang}_cats_${mode}`);
        const catBackedUp = await snapshotTable('categories', catBatch);
        let nextCatId = (await getMaxId('categories')) + 1;

        let rootParentId = null;
        const rootRes = await execRetry({
            sql: 'SELECT id FROM categories WHERE language_code = ? AND parent_id IS NULL ORDER BY id LIMIT 1',
            args: [lang]
        });
        if (rootRes.rows.length > 0) {
            rootParentId = rootRes.rows[0].id;
        } else {
            const rootId = nextCatId++;
            await execRetry({
                sql: `INSERT INTO categories (id, parent_id, sequence, lang_name, english_name, is_trans, is_last_level, language_code)
                      VALUES (?, NULL, 1, ?, ?, 0, 0, ?)`,
                args: [rootId, langTitle, `Divine Pearl (${lang})`, lang]
            });
            rootParentId = rootId;
        }

        const tmplCodeToCloneId = new Map(); // template code -> clone category id
        const catInserted = [];
        const catStmts = [];
        // template.records are already in topological order
        for (const rec of template.catRecords) {
            const id = nextCatId++;
            const parentId = (rec.parentCode != null && tmplCodeToCloneId.has(rec.parentCode))
                ? tmplCodeToCloneId.get(rec.parentCode)
                : rootParentId;
            const langName = mode === 'copy' ? rec.englishName : null;
            const extraCols = Object.keys(rec.extras || {});
            catStmts.push({
                sql: `INSERT INTO categories (id, parent_id, sequence, lang_name, english_name, audio_url, local_audio_url, is_trans, is_last_level, language_code${extraCols.length ? ', ' + extraCols.join(', ') : ''})
                      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?${extraCols.length ? ', ' + extraCols.map(() => '?').join(', ') : ''})`,
                args: [id, parentId, rec.sequence, langName, rec.englishName,
                    rec.audioUrl, rec.localAudioUrl, rec.isTrans, rec.isLastLevel, lang,
                    ...extraCols.map(c => (rec.extras || {})[c] ?? null)]
            });
            catInserted.push(id);
            if (rec.code != null) tmplCodeToCloneId.set(String(rec.code), id);
        }
        await startBatch(catBatch, 'categories', lang, mode, catBackedUp, null, { template: template.lang });
        try {
            await writeTracked(catBatch, 'categories', catStmts, catInserted, setProgress, `Building ${lang} category structure…`);
        } catch (err) {
            await finishBatch(catBatch, 'failed', catInserted.length).catch(() => {});
            throw err;
        }
        await finishBatch(catBatch, 'completed', catInserted.length);

        // Items
        const itemBatch = newBatchId(`${lang}_items_${mode}`);
        const itemBackedUp = await snapshotTable('item_translations', itemBatch);
        let nextItemId = (await getMaxId('item_translations')) + 1;
        const itemInserted = [];
        const itemStmts = [];
        for (const rec of template.itemRecords) {
            const categoryId = tmplCodeToCloneId.get(String(rec.categoryCode));
            if (categoryId == null) continue;
            const id = nextItemId++;
            const translation = mode === 'copy' ? (rec.english || rec.translation) : null;
            const extraCols = Object.keys(rec.extras || {});
            itemStmts.push({
                sql: `INSERT INTO item_translations (id, category_id, sequence, language_title, arabic, translation, transliteration, is_visible, english${extraCols.length ? ', ' + extraCols.join(', ') : ''})
                      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?${extraCols.length ? ', ' + extraCols.map(() => '?').join(', ') : ''})`,
                args: [id, categoryId, rec.sequence, langTitle, rec.arabic, translation,
                    mode === 'copy' ? rec.translit : null, rec.isVisible ?? 1, rec.english,
                    ...extraCols.map(c => (rec.extras || {})[c] ?? null)]
            });
            itemInserted.push(id);
        }
        await startBatch(itemBatch, 'item_translations', lang, mode, itemBackedUp, catBatch, { template: template.lang });
        try {
            await writeTracked(itemBatch, 'item_translations', itemStmts, itemInserted, setProgress, `Building ${lang} item structure…`);
        } catch (err) {
            await finishBatch(itemBatch, 'failed', itemInserted.length).catch(() => {});
            throw err;
        }
        await finishBatch(itemBatch, 'completed', itemInserted.length);

        return { cats: catInserted.length, items: itemInserted.length };
    };

    // --- Orchestrator: one click imports every selected language.
    // --- Resumable: completed batches from a previous (interrupted) run are
    // --- detected and reused; interrupted batches are undone and re-run.
    const runImport = async () => {
        if (state.importing) return;
        if (selectedFound.value.length === 0 && selectedMissing.value.length === 0) {
            error.value = 'Divine Pearl: select at least one language to import.';
            return;
        }
        if (selectedMissing.value.length > 0 && !templateLang.value) {
            error.value = 'Divine Pearl: copying/creating structure needs at least one language imported from the file (English is preferred).';
            return;
        }
        state.importing = true;
        state.lastResult = null;
        error.value = null;
        const results = [];
        try {
            await ensureRegistry();
            await fetchHistory();
            const extraColMap = await ensureExtraColumns();

            // Clean up interrupted (failed / in_progress) batches from earlier runs
            const interrupted = state.history.filter(b => b.status === 'failed' || b.status === 'in_progress');
            for (const b of interrupted) {
                state.progress = { message: `Cleaning up interrupted ${b.target_language} ${b.target_table} import…`, percent: 0 };
                await undoBatchRows(b);
            }
            if (interrupted.length > 0) await fetchHistory();

            // Clean up ORPHAN rows: rows written by an older version of the
            // importer that crashed before it could record them. Any row that
            // belongs to an imported Divine Pearl category but is not tracked
            // in the registry can only be debris from an interrupted run.
            for (const b of state.history.filter(b => b.target_table === 'categories' && b.status === 'completed')) {
                state.progress = { message: `Checking ${b.target_language} for leftover rows…`, percent: 0 };
                await execRetry({
                    sql: `DELETE FROM item_translations
                          WHERE category_id IN (SELECT new_id FROM divine_pearl_code_map WHERE batch_id = ?)
                            AND id NOT IN (SELECT inserted_id FROM divine_pearl_import_rows)`,
                    args: [b.batch_id]
                });
            }

            // Jobs: file languages first (English first so it can serve as template)
            const ordered = [...selectedFound.value].sort((a, b) => (a.code === 'en' ? -1 : b.code === 'en' ? 1 : 0));
            let template = null;
            const totalJobs = ordered.length + selectedMissing.value.length;
            let jobNo = 0;

            for (const l of ordered) {
                jobNo++;
                const base = Math.round(((jobNo - 1) / totalJobs) * 100);
                const span = Math.round(100 / totalJobs);
                const setProgress = (msg, pct) => {
                    state.progress = { message: msg, percent: Math.min(99, base + Math.round((pct / 100) * span)) };
                };

                // Resume: reuse completed category batch if present
                let catResult;
                const doneCats = findCompletedBatch('categories', l.code, 'from-file');
                if (doneCats) {
                    setProgress(`Reusing ${l.name} categories from earlier run…`, 10);
                    catResult = await rebuildCatResult(doneCats);
                } else {
                    catResult = await importFoundCategories(l.code, extraColMap, setProgress);
                }

                // Resume: reuse completed item batch if present
                let itemResult;
                const doneItems = findCompletedBatch('item_translations', l.code, 'from-file', catResult.batchId);
                if (doneItems) {
                    setProgress(`Reusing ${l.name} items from earlier run…`, 90);
                    itemResult = await rebuildItemResult(doneItems, catResult);
                } else {
                    itemResult = await importFoundItems(l.code, catResult, extraColMap, setProgress);
                }

                results.push({ lang: l.name, code: l.code, cats: catResult.insertedIds.length, items: itemResult.insertedIds.length, skipped: itemResult.skipped,
                    resumed: !!(catResult.resumed || itemResult.resumed) });
                if (l.code === templateLang.value) {
                    template = {
                        lang: l.code,
                        rootParentId: catResult.records.length ? catResult.records[0].parentId : null,
                        catRecords: catResult.records,
                        itemRecords: itemResult.records,
                    };
                }
            }

            // Clone jobs for languages missing from the file
            if (selectedMissing.value.length > 0 && !template) {
                // Template language was not imported in this run — import it now as structure source
                const tLang = templateLang.value || 'en';
                const setProgress = (msg, pct) => { state.progress = { message: msg, percent: Math.min(99, pct) }; };
                const doneCats = findCompletedBatch('categories', tLang, 'from-file');
                const catResult = doneCats ? await rebuildCatResult(doneCats) : await importFoundCategories(tLang, extraColMap, setProgress);
                const doneItems = findCompletedBatch('item_translations', tLang, 'from-file', catResult.batchId);
                const itemResult = doneItems ? await rebuildItemResult(doneItems, catResult) : await importFoundItems(tLang, catResult, extraColMap, setProgress);
                results.push({ lang: tLang.toUpperCase(), code: tLang, cats: catResult.insertedIds.length, items: itemResult.insertedIds.length, skipped: itemResult.skipped, auto: true });
                template = { lang: tLang, rootParentId: null, catRecords: catResult.records, itemRecords: itemResult.records };
            }
            for (const l of selectedMissing.value) {
                jobNo++;
                const mode = state.plan[l.code].missing; // 'copy' | 'empty'
                const base = Math.round(((jobNo - 1) / totalJobs) * 100);
                const span = Math.round(100 / totalJobs);
                const setProgress = (msg, pct) => {
                    state.progress = { message: msg, percent: Math.min(99, base + Math.round((pct / 100) * span)) };
                };
                // Resume: skip if this clone already completed
                const doneCloneCats = findCompletedBatch('categories', l.code, mode);
                const doneCloneItems = doneCloneCats ? findCompletedBatch('item_translations', l.code, mode, doneCloneCats.batch_id) : null;
                if (doneCloneCats && doneCloneItems) {
                    results.push({ lang: l.name, code: l.code, cats: doneCloneCats.row_count, items: doneCloneItems.row_count, mode, resumed: true });
                    continue;
                }
                const res = await importClonedLang(l.code, mode, template, setProgress);
                results.push({ lang: l.name, code: l.code, cats: res.cats, items: res.items, mode });
            }

            state.lastResult = { ok: true, results };
            await fetchHistory();
            if (typeof fetchAllCategories === 'function') await fetchAllCategories();
        } catch (err) {
            error.value = 'Divine Pearl import stopped: ' + err.message +
                ' — nothing is lost. Click “Import Now” again to resume where it stopped, or use Undo in History below.';
            state.lastResult = { ok: false, message: err.message, results };
            try { await fetchHistory(); } catch { /* ignore */ }
        } finally {
            state.importing = false;
            state.progress = { message: '', percent: 0 };
        }
    };

    // ============================================================
    // Rollback (Undo)
    // ============================================================
    const deleteInChunks = async (table, ids) => {
        for (let i = 0; i < ids.length; i += 500) {
            const chunk = ids.slice(i, i + 500);
            await execRetry({
                sql: `DELETE FROM ${table} WHERE id IN (${chunk.map(() => '?').join(',')})`,
                args: chunk
            });
        }
    };

    // Delete exactly the rows a batch inserted + its registry entries.
    const undoBatchRows = async (batch) => {
        const res = await execRetry({
            sql: 'SELECT inserted_id FROM divine_pearl_import_rows WHERE batch_id = ?',
            args: [batch.batch_id]
        });
        const ids = res.rows.map(r => r.inserted_id);
        if (ids.length > 0) await deleteInChunks(batch.target_table, ids);
        await execRetry({ sql: 'DELETE FROM divine_pearl_import_rows WHERE batch_id = ?', args: [batch.batch_id] });
        await execRetry({ sql: 'DELETE FROM divine_pearl_code_map WHERE batch_id = ?', args: [batch.batch_id] });
        await execRetry({ sql: "UPDATE divine_pearl_imports SET status = 'rolled_back' WHERE batch_id = ?", args: [batch.batch_id] });
    };

    const rollbackBatch = async (batch) => {
        const label = `${batch.target_language || ''} ${batch.target_table}`.trim();
        if (!confirm(`Undo this import?\n\n${label} — ${(batch.row_count || 0).toLocaleString()} rows will be deleted.\n(If this is a category import, its item import is undone too.)`)) return;
        state.rollingBack = batch.batch_id;
        try {
            await ensureRegistry();
            const targets = [batch];
            if (batch.target_table === 'categories') {
                const depRes = await execRetry({
                    sql: "SELECT * FROM divine_pearl_imports WHERE parent_batch_id = ? AND status IN ('completed', 'failed', 'in_progress')",
                    args: [batch.batch_id]
                });
                targets.push(...depRes.rows);
            }
            for (const b of targets) await undoBatchRows(b);
            await fetchHistory();
            if (typeof fetchAllCategories === 'function') await fetchAllCategories();
        } catch (err) {
            error.value = 'Undo failed: ' + err.message;
        } finally {
            state.rollingBack = null;
        }
    };

    // ============================================================
    // Resume support — rebuild results from completed batches
    // ============================================================
    const findCompletedBatch = (table, lang, mode, parentBatchId = null) => {
        return state.history.find(b =>
            b.target_table === table && b.target_language === lang && b.mode === mode &&
            b.status === 'completed' && (parentBatchId == null || b.parent_batch_id === parentBatchId)
        ) || null;
    };

    const rebuildCatResult = async (batch) => {
        const rowsRes = await execRetry({
            sql: `SELECT r.inserted_id, c.parent_id, c.sequence, c.lang_name, c.english_name, c.audio_url, c.local_audio_url, c.is_trans, c.is_last_level
                  FROM divine_pearl_import_rows r JOIN categories c ON c.id = r.inserted_id
                  WHERE r.batch_id = ? ORDER BY r.inserted_id`,
            args: [batch.batch_id]
        });
        const mapRes = await execRetry({
            sql: 'SELECT source_code, new_id FROM divine_pearl_code_map WHERE batch_id = ?',
            args: [batch.batch_id]
        });
        const codeToNewId = new Map(mapRes.rows.map(r => [String(r.source_code), r.new_id]));
        const idToCode = new Map([...codeToNewId.entries()].map(([c, id]) => [id, c]));
        const records = rowsRes.rows.map(r => ({
            code: idToCode.get(r.inserted_id) ?? null,
            parentCode: r.parent_id != null ? (idToCode.get(r.parent_id) ?? null) : null,
            newId: r.inserted_id, parentId: r.parent_id, sequence: r.sequence,
            englishName: r.english_name, langName: r.lang_name, isTrans: r.is_trans, isLastLevel: r.is_last_level,
            audioUrl: r.audio_url, localAudioUrl: r.local_audio_url, extras: {}
        }));
        return { batchId: batch.batch_id, insertedIds: rowsRes.rows.map(r => r.inserted_id), records, codeToNewId, resumed: true };
    };

    const rebuildItemResult = async (batch, catResult) => {
        const rowsRes = await execRetry({
            sql: `SELECT r.inserted_id, t.category_id, t.sequence, t.arabic, t.translation, t.transliteration, t.is_visible, t.english
                  FROM divine_pearl_import_rows r JOIN item_translations t ON t.id = r.inserted_id
                  WHERE r.batch_id = ? ORDER BY r.inserted_id`,
            args: [batch.batch_id]
        });
        const idToCode = new Map([...catResult.codeToNewId.entries()].map(([c, id]) => [id, c]));
        const records = rowsRes.rows.map(r => ({
            categoryCode: idToCode.get(r.category_id) ?? null,
            sequence: r.sequence, arabic: r.arabic, translation: r.translation,
            translit: r.transliteration, isVisible: r.is_visible, english: r.english, extras: {}
        }));
        return { batchId: batch.batch_id, insertedIds: rowsRes.rows.map(r => r.inserted_id), records, skipped: 0, resumed: true };
    };

    // ============================================================
    // Entry + reset
    // ============================================================
    const onEnter = async () => {
        try {
            await ensureRegistry();
            await fetchHistory();
            if (typeof fetchLanguages === 'function') await fetchLanguages();
        } catch (err) {
            error.value = 'Divine Pearl init failed: ' + err.message;
        }
    };

    const reset = () => {
        if (srcDb) { try { srcDb.close(); } catch { /* ignore */ } }
        srcDb = null;
        catRows = [];
        itemRows = [];
        Object.assign(state, {
            step: 1, file: { name: null, size: null }, encrypted: false, password: '',
            categoryTable: null, itemTable: null, foundLangs: [], missingLangs: [],
            extraCols: [], plan: {}, scan: null, lastResult: null,
        });
    };

    return reactive({
        state, selectedFound, selectedMissing, planSummary, addedCols, templateLang, hasResumableProgress,
        onFilePicked, loadFile, toggleLang, toggleFillGaps, setMissingOption, setExtraAction,
        runScan, runImport, rollbackBatch, onEnter, reset, truncate,
    });
}
