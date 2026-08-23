// ============================================================
// Divine Pearl — External SQLite Import Engine
// ------------------------------------------------------------
// Upload external SQLite files (optionally AES-256-CTR
// encrypted AppDb.dat files), visually map columns onto the
// CMS schema, validate, preview, then batch-import into Turso
// with automatic backup snapshots and per-batch rollback.
//
// Wired into app.js via createDivinePearl(deps). All DB access
// goes through the existing dbExecute/dbBatch wrappers.
// ============================================================

const { reactive, computed } = Vue;

// --- AppDb.dat decryption scheme (verified byte-for-byte against
// --- DatabaseCryptoUtil.java: PBKDF2WithHmacSHA1, 10,000 iterations,
// --- 256-bit key, fixed salt "NamazDuasSalt026", first 16 bytes = IV,
// --- AES/CTR/NoPadding. Password is entered by the user at runtime.
const DP_SALT = new Uint8Array([78, 97, 109, 97, 122, 68, 117, 97, 115, 83, 97, 108, 116, 48, 50, 54]);
const DP_ITERATIONS = 10000;

const CHUNK_SIZE = 100;

// --- Target field definitions ---
const CATEGORY_TARGETS = [
    { key: 'code',            label: 'Code (hierarchy key)',  required: true },
    { key: 'parent_code',     label: 'Parent Code (ref)' },
    { key: 'parent_id',       label: 'Parent ID (direct)',    type: 'int' },
    { key: 'sequence',        label: 'Sequence',              type: 'int' },
    { key: 'lang_name',       label: 'Name (Language)' },
    { key: 'english_name',    label: 'Name (English)',        required: true },
    { key: 'audio_url',       label: 'Audio URL' },
    { key: 'video_url',       label: 'Video URL' },
    { key: 'local_audio_url', label: 'Local Audio URL' },
    { key: 'local_video_url', label: 'Local Video URL' },
    { key: 'is_trans',        label: 'Has Transliteration',   type: 'bool' },
    { key: 'is_last_level',   label: 'Is Last Level',         type: 'bool' },
];

const ITEM_TARGETS = [
    { key: 'category_code',   label: 'Category Code (ref)' },
    { key: 'category_id',     label: 'Category ID (direct)',  type: 'int' },
    { key: 'sequence',        label: 'Sequence',              type: 'int' },
    { key: 'language_title',  label: 'Language Title' },
    { key: 'arabic',          label: 'Arabic' },
    { key: 'transliteration', label: 'Transliteration' },
    { key: 'translation',     label: 'Translation' },
    { key: 'english',         label: 'English' },
    { key: 'is_visible',      label: 'Visible',               type: 'bool' },
];

// Synonym dictionary for auto-mapping (normalized: lowercase, alphanumerics only)
const SYNONYMS = {
    code: ['code', 'catcode', 'codekey'],
    parent_code: ['parentcode', 'parent', 'parentcatcode', 'parentcategory'],
    parent_id: ['parentid', 'parentcatid'],
    sequence: ['sequence', 'seq', 'sortorder', 'sort', 'ordering', 'ordernum'],
    lang_name: ['langname', 'gujname', 'urname', 'roname', 'azname', 'arname', 'localname', 'nativename'],
    english_name: ['englishname', 'enname', 'engname', 'nameen', 'name'],
    audio_url: ['onlinemp3', 'audiourl', 'mp3url', 'onlineaudio'],
    video_url: ['videourl', 'mp4url', 'onlinevideo'],
    local_audio_url: ['localmp3', 'localaudiourl', 'offlineaudio'],
    local_video_url: ['localmp4', 'localvideourl', 'offlinevideo'],
    is_trans: ['istrans', 'hastransliteration', 'transavailable'],
    is_last_level: ['islastlevel', 'isleaf', 'lastlevel'],
    category_code: ['categorycode', 'catcode', 'fkcode'],
    category_id: ['categoryid', 'catid', 'fkcategory'],
    language_title: ['languagetitle', 'itemtitle', 'title'],
    arabic: ['arabic', 'artext', 'arcontent'],
    transliteration: ['transliteration', 'translit', 'romantext'],
    translation: ['translation', 'content', 'maintext', 'body'],
    english: ['english', 'encontent', 'entranslation', 'englishtranslation'],
    is_visible: ['isvisible', 'visible', 'active'],
};

const FTS_TABLE_FILTER = /(_fts|_docsize|_segdir|_segments|_stat$|android_metadata|sqlite_)/i;

const norm = (s) => String(s ?? '').toLowerCase().replace(/[^a-z0-9]/g, '');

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

export function createDivinePearl(deps) {
    const {
        dbExecute, dbBatch, initSqlWasm, downloadFile,
        error, isLoading, currentUser,
        languages, fetchLanguages, allCategories, fetchAllCategories
    } = deps;

    // sql.js handle + raw rows for the uploaded file — deliberately NOT reactive (large objects)
    let srcDb = null;
    let srcRows = [];           // all rows of the selected table (plain objects)

    const state = reactive({
        step: 1,
        file: { name: null, size: null },
        encrypted: false,
        password: '',
        parsing: false,
        tables: [],             // [{ name, rowCount, columns: [{ name, sample, fillRate }] }]
        selectedTable: null,
        targetKind: 'categories',   // 'categories' | 'items'
        mode: 'tree',               // 'tree' (new language tree) | 'attach' (items under existing category)
        targetLanguage: null,       // language code for new tree
        attachParentId: null,       // category id for attach mode
        codeMapBatch: null,         // categories batch_id used to resolve item category codes
        mapping: {},                // targetKey -> sourceColumn
        previewRows: [],
        validation: { errors: [], warnings: [], done: false, running: false },
        importing: false,
        progress: { message: '', percent: 0 },
        history: [],
        codeMapBatches: [],
        lastResult: null,
        rollingBack: null,
    });

    const targetDefs = computed(() => state.targetKind === 'categories' ? CATEGORY_TARGETS : ITEM_TARGETS);
    const currentTable = () => state.tables.find(t => t.name === state.selectedTable) || null;
    const mappedSourceCols = computed(() => new Set(Object.values(state.mapping).filter(Boolean)));
    const ignoredColumns = computed(() => {
        const t = currentTable();
        if (!t) return [];
        return t.columns.filter(c => !mappedSourceCols.value.has(c.name)).map(c => c.name);
    });
    const canImport = computed(() =>
        state.validation.done &&
        state.validation.errors.length === 0 &&
        !state.importing &&
        srcRows.length > 0
    );

    // ============================================================
    // Decryption (AppDb.dat → plain SQLite bytes)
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
    // File loading + introspection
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
            await introspect();
            state.step = 2;
        } catch (err) {
            error.value = 'Divine Pearl: ' + err.message;
        } finally {
            state.parsing = false;
        }
    };

    const introspect = async () => {
        const tables = [];
        const namesRes = srcDb.exec("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name");
        const names = namesRes.length ? namesRes[0].values.map(r => r[0]) : [];
        for (const name of names) {
            if (FTS_TABLE_FILTER.test(name)) continue;
            try {
                const countRes = srcDb.exec(`SELECT COUNT(*) FROM "${name}"`);
                const rowCount = countRes[0].values[0][0];
                const infoRes = srcDb.exec(`PRAGMA table_info("${name}")`);
                const colNames = infoRes.length ? infoRes[0].values.map(r => r[1]) : [];
                const columns = [];
                for (const col of colNames) {
                    let sample = null, filled = 0;
                    try {
                        const sRes = srcDb.exec(`SELECT "${col}" FROM "${name}" WHERE "${col}" IS NOT NULL AND CAST("${col}" AS TEXT) != '' LIMIT 1`);
                        if (sRes.length && sRes[0].values.length) sample = sRes[0].values[0][0];
                        const fRes = srcDb.exec(`SELECT COUNT(*) FROM "${name}" WHERE "${col}" IS NOT NULL AND CAST("${col}" AS TEXT) != ''`);
                        filled = fRes[0].values[0][0];
                    } catch { /* column unreadable */ }
                    columns.push({ name: col, sample, fillRate: rowCount ? Math.round((filled / rowCount) * 100) : 0 });
                }
                tables.push({ name, rowCount, columns });
            } catch { /* skip unreadable table */ }
        }
        state.tables = tables;
        state.selectedTable = null;
        state.previewRows = [];
        state.validation = { errors: [], warnings: [], done: false, running: false };
    };

    // ============================================================
    // Table selection + auto-mapping
    // ============================================================
    const selectTable = (tableName, kind) => {
        state.selectedTable = tableName;
        state.targetKind = kind || state.targetKind;
        loadSourceRows();
        autoMap();
        buildPreview();
        state.validation = { errors: [], warnings: [], done: false, running: false };
        state.step = 3;
    };

    const loadSourceRows = () => {
        srcRows = [];
        const t = currentTable();
        if (!t || !srcDb) return;
        const stmt = srcDb.prepare(`SELECT * FROM "${t.name}"`);
        while (stmt.step()) srcRows.push(stmt.getAsObject());
        stmt.free();
    };

    const autoMap = () => {
        const t = currentTable();
        const mapping = {};
        if (!t) { state.mapping = mapping; return; }
        const used = new Set();
        // Pass 1: exact normalized match on synonym list
        for (const def of targetDefs.value) {
            const syns = SYNONYMS[def.key] || [def.key];
            const hit = t.columns.find(c => !used.has(c.name) && syns.includes(norm(c.name)));
            if (hit) { mapping[def.key] = hit.name; used.add(hit.name); }
        }
        // Pass 2: substring match for remaining (min length 4 to avoid false hits like 'ar')
        for (const def of targetDefs.value) {
            if (mapping[def.key]) continue;
            const nk = norm(def.key);
            if (nk.length < 4) continue;
            const hit = t.columns.find(c => !used.has(c.name) && (norm(c.name).includes(nk) || nk.includes(norm(c.name))) && norm(c.name).length > 2);
            if (hit) { mapping[def.key] = hit.name; used.add(hit.name); }
        }
        // Language-aware refinement: for per-language columns like ur_name / ur_translation,
        // prefer the column prefixed with the selected target language code.
        const lang = state.targetLanguage;
        if (lang) {
            const refine = (defKey, base) => {
                const want = norm(lang) + base;
                const hit = t.columns.find(c => norm(c.name) === want);
                if (!hit) return;
                const current = mapping[defKey];
                if (current === hit.name) return;
                if (current && used.has(hit.name)) return; // already claimed by another field
                if (current) used.delete(current);
                mapping[defKey] = hit.name;
                used.add(hit.name);
            };
            if (state.targetKind === 'categories') {
                refine('lang_name', 'name');
            } else {
                refine('translation', 'translation');
                refine('transliteration', 'transliteration');
                refine('translation', 'content');
            }
        }
        state.mapping = mapping;
    };

    const setTargetLanguage = (code) => {
        state.targetLanguage = code;
        if (state.selectedTable) { autoMap(); buildPreview(); }
    };

    const setTargetKind = (kind) => {
        state.targetKind = kind;
        if (state.selectedTable) {
            autoMap();
            buildPreview();
            state.validation = { errors: [], warnings: [], done: false, running: false };
        }
    };

    // Mapping grid helpers
    const targetKeyForSource = (colName) => Object.keys(state.mapping).find(k => state.mapping[k] === colName) || '';
    const mapColumn = (colName, targetKey) => {
        const existing = Object.keys(state.mapping).find(k => state.mapping[k] === colName);
        if (existing) delete state.mapping[existing];
        if (targetKey) state.mapping[targetKey] = colName;
        buildPreview();
    };

    // ============================================================
    // Transformation
    // ============================================================
    const transformRow = (raw) => {
        const out = {};
        for (const def of targetDefs.value) {
            const src = state.mapping[def.key];
            let v = src ? raw[src] : null;
            if (v != null && def.type === 'int') {
                const n = parseInt(v, 10);
                v = isNaN(n) ? null : n;
            }
            if (v != null && def.type === 'bool') {
                v = (v === 1 || v === '1' || v === true || String(v).toLowerCase() === 'true') ? 1 : 0;
            }
            if (typeof v === 'string') {
                v = v.trim();
                if (v === '') v = null;
            }
            out[def.key] = v ?? null;
        }
        return out;
    };

    const buildPreview = () => {
        state.previewRows = srcRows.slice(0, 5).map(transformRow);
    };

    // ============================================================
    // Validation
    // ============================================================
    const runValidation = async () => {
        state.validation = { errors: [], warnings: [], done: false, running: true };
        try {
            const errors = [];
            const warnings = [];
            const defs = targetDefs.value;

            // Required mappings
            for (const def of defs) {
                if (def.required && !state.mapping[def.key]) {
                    errors.push(`Required field "${def.label}" has no source column mapped.`);
                }
            }
            // Items in tree mode need a way to resolve categories
            if (state.targetKind === 'items' && state.mode === 'tree' &&
                !state.mapping.category_code && !state.mapping.category_id) {
                errors.push('Map either "Category Code (ref)" or "Category ID (direct)" so items can be attached to categories.');
            }
            if (state.targetKind === 'items' && state.mode === 'tree' && !state.codeMapBatch && !state.mapping.category_id) {
                errors.push('Select a completed Category import batch to resolve category codes (or map Category ID directly).');
            }
            if (state.targetKind === 'categories' && state.mode === 'tree' && !state.targetLanguage) {
                errors.push('Select a target language for the new category tree.');
            }
            if (state.targetKind === 'items' && state.mode === 'attach' && !state.attachParentId) {
                errors.push('Select the existing category to attach items to.');
            }

            // Row-level scan
            let emptyRequired = {};
            let fffd = 0, mojibake = 0, html = 0;
            let seqDupes = new Set();
            let seqSeen = new Map();
            let orphanCodes = new Set();
            let codeMap = null;
            if (state.targetKind === 'items' && state.mode === 'tree' && state.codeMapBatch) {
                codeMap = await loadCodeMap(state.codeMapBatch);
            }
            const mojibakeRe = /Ã[\u0080-\u00BF]|Â[\u0080-\u00BF]/;
            const lang = state.targetLanguage;

            for (let i = 0; i < srcRows.length; i++) {
                const row = transformRow(srcRows[i]);
                for (const def of defs) {
                    if (def.required && (row[def.key] == null || row[def.key] === '')) {
                        emptyRequired[def.key] = (emptyRequired[def.key] || 0) + 1;
                    }
                }
                for (const def of defs) {
                    const v = row[def.key];
                    if (typeof v !== 'string') continue;
                    if (v.includes('\uFFFD')) fffd++;
                    if (mojibakeRe.test(v)) mojibake++;
                    if (/<[a-z][\s\S]*?>/i.test(v)) html++;
                }
                // Script checks (warnings only — source DBs may legitimately mix scripts)
                if (typeof row.arabic === 'string' && row.arabic && !/[\u0600-\u06FF]/.test(row.arabic)) {
                    if (!runValidation._arabicWarned) { warnings.push('Some "Arabic" values contain no Arabic script characters.'); runValidation._arabicWarned = true; }
                }
                if (lang === 'gu' && typeof row.lang_name === 'string' && row.lang_name && !/[\u0A80-\u0AFF]/.test(row.lang_name)) {
                    if (!runValidation._guWarned) { warnings.push('Some "Name (Language)" values contain no Gujarati characters for target language Gujarati.'); runValidation._guWarned = true; }
                }
                // Duplicate sequences within import set
                const seqKey = state.targetKind === 'items'
                    ? `${row.category_code ?? row.category_id}|${row.sequence}`
                    : `${row.parent_code ?? row.parent_id}|${row.sequence}`;
                if (row.sequence != null) {
                    if (seqSeen.has(seqKey)) seqDupes.add(seqKey);
                    seqSeen.set(seqKey, true);
                }
                // Orphan category codes for items
                if (state.targetKind === 'items' && state.mode === 'tree' && codeMap && row.category_code != null) {
                    if (!codeMap.has(String(row.category_code))) orphanCodes.add(String(row.category_code));
                }
            }

            for (const [key, count] of Object.entries(emptyRequired)) {
                const def = defs.find(d => d.key === key);
                errors.push(`${count.toLocaleString()} rows have an empty required field "${def.label}".`);
            }
            if (fffd > 0) errors.push(`${fffd.toLocaleString()} values contain corrupt Unicode (U+FFFD replacement character).`);
            if (mojibake > 0) warnings.push(`${mojibake.toLocaleString()} values look like mojibake (mis-decoded UTF-8, e.g. "Ã¢"). Review after import.`);
            if (html > 0) warnings.push(`${html.toLocaleString()} values contain HTML tags (e.g. <font>, <style>). They will be imported as-is.`);
            if (seqDupes.size > 0) warnings.push(`${seqDupes.size.toLocaleString()} duplicate (parent, sequence) pairs inside the import set — auto-sequencing is recommended (leave Sequence unmapped).`);
            if (orphanCodes.size > 0) warnings.push(`${orphanCodes.size.toLocaleString()} item category codes have no match in the selected category import — those rows will be skipped.`);

            state.validation = { errors, warnings, done: true, running: false };
        } catch (err) {
            state.validation = { errors: ['Validation failed: ' + err.message], warnings: [], done: true, running: false };
        }
    };

    // ============================================================
    // Registry (Turso tables)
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
            const res = await dbExecute('SELECT * FROM divine_pearl_imports ORDER BY id DESC LIMIT 50');
            state.history = res.rows;
            state.codeMapBatches = res.rows.filter(r => r.target_table === 'categories' && r.status === 'completed');
        } catch { state.history = []; }
    };

    const loadCodeMap = async (batchId) => {
        const map = new Map();
        let offset = 0;
        const page = 5000;
        for (;;) {
            const res = await dbExecute({
                sql: 'SELECT source_code, new_id FROM divine_pearl_code_map WHERE batch_id = ? LIMIT ? OFFSET ?',
                args: [batchId, page, offset]
            });
            for (const r of res.rows) map.set(String(r.source_code), r.new_id);
            if (res.rows.length < page) break;
            offset += page;
        }
        return map;
    };

    // ============================================================
    // Backup snapshot (download local sqlite of target table)
    // ============================================================
    const snapshotTable = async (tableName, batchId) => {
        const res = await dbExecute(`SELECT * FROM ${tableName}`);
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
    // Import engine
    // ============================================================
    const newBatchId = () => `dp_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;

    const getMaxId = async (table) => {
        const res = await dbExecute(`SELECT MAX(id) AS m FROM ${table}`);
        return (res.rows[0] && res.rows[0].m) || 0;
    };

    const topoSortCategories = (rows) => {
        const byCode = new Map(rows.filter(r => r.code != null).map(r => [String(r.code), r]));
        const placed = new Set();
        const sorted = [];
        const isRoot = (r) => r.parent_code == null || r.parent_code === '' || !byCode.has(String(r.parent_code));
        let queue = rows.filter(isRoot);
        let guard = 0;
        while (queue.length && guard++ < 100) {
            const next = [];
            for (const r of queue) {
                if (placed.has(r)) continue;
                placed.add(r);
                sorted.push(r);
            }
            for (const r of rows) {
                if (!placed.has(r) && r.parent_code != null && placed.has(byCode.get(String(r.parent_code)))) next.push(r);
            }
            queue = next;
        }
        // Cycle leftovers → append as roots (validation already warned about dupes/orphans)
        for (const r of rows) if (!placed.has(r)) sorted.push(r);
        return sorted;
    };

    const runImport = async () => {
        if (!canImport.value) return;
        state.importing = true;
        state.lastResult = null;
        state.progress = { message: 'Preparing…', percent: 0 };
        const batchId = newBatchId();
        const targetTable = state.targetKind === 'categories' ? 'categories' : 'item_translations';
        let insertedIds = [];
        let codeMapEntries = [];
        let skipped = 0;

        try {
            await ensureRegistry();

            // 1. Backup snapshot
            state.progress = { message: `Creating backup snapshot of ${targetTable}…`, percent: 2 };
            const backedUp = await snapshotTable(targetTable, batchId);

            // 2. Transform all rows
            let rows = srcRows.map(transformRow);

            if (state.targetKind === 'categories') {
                insertedIds = await importCategories(rows, batchId, codeMapEntries);
            } else {
                const res = await importItems(rows, batchId);
                insertedIds = res.ids;
                skipped = res.skipped;
            }

            // 3. Registry entry
            await dbExecute({
                sql: `INSERT INTO divine_pearl_imports
                      (batch_id, source_file, source_table, target_table, target_language, mode, parent_batch_id, mapping_json, row_count, backed_up_rows, status, created_by)
                      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'completed', ?)`,
                args: [
                    batchId, state.file.name, state.selectedTable, targetTable,
                    state.targetLanguage || null, state.mode,
                    state.targetKind === 'items' ? (state.codeMapBatch || null) : null,
                    JSON.stringify(state.mapping), insertedIds.length, backedUp,
                    currentUser.value?.email || 'unknown'
                ]
            });

            state.lastResult = { ok: true, batchId, inserted: insertedIds.length, skipped, backedUp };
            await fetchHistory();
        } catch (err) {
            // Best-effort: mark batch failed + rollback anything already inserted
            try {
                if (insertedIds.length > 0) {
                    await deleteInChunks(targetTable, insertedIds);
                }
                await dbExecute({
                    sql: `INSERT OR IGNORE INTO divine_pearl_imports
                          (batch_id, source_file, source_table, target_table, mode, mapping_json, row_count, status, created_by)
                          VALUES (?, ?, ?, ?, ?, ?, 0, 'failed', ?)`,
                    args: [batchId, state.file.name, state.selectedTable, targetTable, state.mode, JSON.stringify(state.mapping), currentUser.value?.email || 'unknown']
                });
            } catch { /* registry write failed — surface original error */ }
            error.value = 'Divine Pearl import failed (changes reverted): ' + err.message;
            state.lastResult = { ok: false, batchId, message: err.message };
        } finally {
            state.importing = false;
            state.progress = { message: '', percent: 0 };
        }
    };

    const recordInserted = async (batchId, targetTable, ids) => {
        const stmts = ids.map(id => ({
            sql: 'INSERT INTO divine_pearl_import_rows (batch_id, target_table, inserted_id) VALUES (?, ?, ?)',
            args: [batchId, targetTable, id]
        }));
        for (let i = 0; i < stmts.length; i += 500) {
            await dbBatch(stmts.slice(i, i + 500));
        }
    };

    const importCategories = async (rows, batchId, codeMapEntries) => {
        const lang = state.targetLanguage;
        const baseId = await getMaxId('categories');

        // Find existing language root (seamless: hang under it if present)
        let rootParentId = null;
        const rootRes = await dbExecute({
            sql: 'SELECT id FROM categories WHERE language_code = ? AND parent_id IS NULL ORDER BY id LIMIT 1',
            args: [lang]
        });
        if (rootRes.rows.length > 0) {
            rootParentId = rootRes.rows[0].id;
        } else {
            // Create a root for the language
            const langRow = (languages.value || []).find(l => l.code === lang);
            const rootId = baseId + 1;
            await dbExecute({
                sql: `INSERT INTO categories (id, parent_id, sequence, lang_name, english_name, is_trans, is_last_level, language_code)
                      VALUES (?, NULL, 1, ?, ?, 0, 0, ?)`,
                args: [rootId, langRow ? langRow.name : lang, `Divine Pearl (${lang})`, lang]
            });
            rootParentId = rootId;
            codeMapEntries.push({ code: '__root__', newId: rootId });
        }

        const sorted = topoSortCategories(rows);
        const codeToNewId = new Map();
        const insertedIds = [];
        let nextId = baseId + (rootParentId > baseId ? 2 : 1);
        const seqCounter = new Map();
        const referencedCodes = new Set(rows.filter(r => r.parent_code != null && r.parent_code !== '').map(r => String(r.parent_code)));

        const stmts = [];
        for (const row of sorted) {
            const id = nextId++;
            let parentId = null;
            if (row.parent_code != null && row.parent_code !== '' && codeToNewId.has(String(row.parent_code))) {
                parentId = codeToNewId.get(String(row.parent_code));
            } else if (row.parent_id != null) {
                parentId = row.parent_id;
            } else {
                parentId = rootParentId;
            }
            const parentKey = parentId ?? 'root';
            const seq = row.sequence != null ? row.sequence : ((seqCounter.get(parentKey) || 0) + 1);
            seqCounter.set(parentKey, seq);
            const isLastLevel = row.is_last_level != null ? row.is_last_level : (referencedCodes.has(String(row.code)) ? 0 : 1);

            stmts.push({
                sql: `INSERT INTO categories (id, parent_id, sequence, lang_name, english_name, audio_url, video_url, local_audio_url, local_video_url, is_trans, is_last_level, language_code)
                      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
                args: [
                    id, parentId, seq,
                    row.lang_name ?? row.english_name, row.english_name,
                    row.audio_url, row.video_url, row.local_audio_url, row.local_video_url,
                    row.is_trans ?? 0, isLastLevel, lang
                ]
            });
            insertedIds.push(id);
            if (row.code != null) {
                codeToNewId.set(String(row.code), id);
                codeMapEntries.push({ code: String(row.code), newId: id });
            }
        }

        // Chunked insert with progress
        const total = stmts.length;
        for (let i = 0; i < total; i += CHUNK_SIZE) {
            await dbBatch(stmts.slice(i, i + CHUNK_SIZE));
            state.progress = {
                message: `Importing categories… ${Math.min(i + CHUNK_SIZE, total).toLocaleString()} / ${total.toLocaleString()}`,
                percent: 5 + Math.round(((i + CHUNK_SIZE) / total) * 80)
            };
        }

        // Persist code map + inserted ids
        const mapStmts = codeMapEntries.map(e => ({
            sql: 'INSERT INTO divine_pearl_code_map (batch_id, source_code, new_id) VALUES (?, ?, ?)',
            args: [batchId, e.code, e.newId]
        }));
        for (let i = 0; i < mapStmts.length; i += 500) {
            await dbBatch(mapStmts.slice(i, i + 500));
        }
        await recordInserted(batchId, 'categories', insertedIds);
        state.progress = { message: 'Finalizing…', percent: 95 };
        return insertedIds;
    };

    const importItems = async (rows, batchId) => {
        const baseId = await getMaxId('item_translations');
        let codeMap = null;
        if (state.mode === 'tree' && state.codeMapBatch) {
            codeMap = await loadCodeMap(state.codeMapBatch);
        }
        const langRow = (languages.value || []).find(l => l.code === state.targetLanguage);
        const defaultTitle = langRow ? langRow.name : (state.targetLanguage || '');

        const insertedIds = [];
        const skipped = { count: 0 };
        const seqCounter = new Map();
        let nextId = baseId;
        const stmts = [];

        for (const row of rows) {
            let categoryId = null;
            if (state.mode === 'attach') {
                categoryId = state.attachParentId;
            } else if (row.category_id != null) {
                categoryId = row.category_id;
            } else if (row.category_code != null && codeMap) {
                categoryId = codeMap.get(String(row.category_code)) ?? null;
            }
            if (categoryId == null) { skipped.count++; continue; }

            nextId++;
            const parentKey = categoryId;
            const seq = row.sequence != null ? row.sequence : ((seqCounter.get(parentKey) || 0) + 1);
            seqCounter.set(parentKey, seq);

            stmts.push({
                sql: `INSERT INTO item_translations (id, category_id, sequence, language_title, arabic, translation, transliteration, is_visible, english)
                      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`,
                args: [
                    nextId, categoryId, seq,
                    row.language_title ?? defaultTitle,
                    row.arabic, row.translation, row.transliteration,
                    row.is_visible ?? 1, row.english
                ]
            });
            insertedIds.push(nextId);
        }

        const total = stmts.length;
        for (let i = 0; i < total; i += CHUNK_SIZE) {
            await dbBatch(stmts.slice(i, i + CHUNK_SIZE));
            state.progress = {
                message: `Importing items… ${Math.min(i + CHUNK_SIZE, total).toLocaleString()} / ${total.toLocaleString()}`,
                percent: 5 + Math.round(((i + CHUNK_SIZE) / Math.max(total, 1)) * 85)
            };
        }
        await recordInserted(batchId, 'item_translations', insertedIds);
        state.progress = { message: 'Finalizing…', percent: 95 };
        return { ids: insertedIds, skipped: skipped.count };
    };

    // ============================================================
    // Rollback
    // ============================================================
    const deleteInChunks = async (table, ids) => {
        for (let i = 0; i < ids.length; i += 500) {
            const chunk = ids.slice(i, i + 500);
            await dbExecute({
                sql: `DELETE FROM ${table} WHERE id IN (${chunk.map(() => '?').join(',')})`,
                args: chunk
            });
        }
    };

    const rollbackBatch = async (batch) => {
        if (!confirm(`Rollback import ${batch.batch_id}?\nThis deletes the ${batch.row_count} imported rows from ${batch.target_table}.`)) return;
        state.rollingBack = batch.batch_id;
        try {
            await ensureRegistry();
            // Cascade: rolling back a categories batch also rolls back item batches that used its code map
            const targets = [batch];
            if (batch.target_table === 'categories') {
                const depRes = await dbExecute({
                    sql: "SELECT * FROM divine_pearl_imports WHERE parent_batch_id = ? AND status = 'completed'",
                    args: [batch.batch_id]
                });
                targets.push(...depRes.rows);
            }
            for (const b of targets) {
                const res = await dbExecute({
                    sql: 'SELECT inserted_id FROM divine_pearl_import_rows WHERE batch_id = ?',
                    args: [b.batch_id]
                });
                const ids = res.rows.map(r => r.inserted_id);
                if (ids.length > 0) await deleteInChunks(b.target_table, ids);
                await dbExecute({ sql: 'DELETE FROM divine_pearl_import_rows WHERE batch_id = ?', args: [b.batch_id] });
                await dbExecute({ sql: 'DELETE FROM divine_pearl_code_map WHERE batch_id = ?', args: [b.batch_id] });
                await dbExecute({ sql: "UPDATE divine_pearl_imports SET status = 'rolled_back' WHERE batch_id = ?", args: [b.batch_id] });
            }
            await fetchHistory();
            if (typeof fetchAllCategories === 'function') await fetchAllCategories();
        } catch (err) {
            error.value = 'Rollback failed: ' + err.message;
        } finally {
            state.rollingBack = null;
        }
    };

    // ============================================================
    // Entry point (called from syncRoute)
    // ============================================================
    const onEnter = async () => {
        try {
            await ensureRegistry();
            await fetchHistory();
            if (typeof fetchLanguages === 'function') await fetchLanguages();
            if (typeof fetchAllCategories === 'function') await fetchAllCategories();
        } catch (err) {
            error.value = 'Divine Pearl init failed: ' + err.message;
        }
    };

    const reset = () => {
        if (srcDb) { try { srcDb.close(); } catch { /* ignore */ } }
        srcDb = null;
        srcRows = [];
        Object.assign(state, {
            step: 1, file: { name: null, size: null }, encrypted: false, password: '',
            tables: [], selectedTable: null, mapping: {}, previewRows: [],
            validation: { errors: [], warnings: [], done: false, running: false },
            lastResult: null, codeMapBatch: null, attachParentId: null,
        });
    };

    return reactive({
        state, targetDefs, ignoredColumns, canImport, mappedSourceCols,
        onFilePicked, loadFile, selectTable, autoMap, setTargetLanguage, setTargetKind,
        targetKeyForSource, mapColumn,
        buildPreview, runValidation, runImport, rollbackBatch, onEnter, reset,
        truncate,
    });
}
