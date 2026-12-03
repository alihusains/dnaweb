#!/usr/bin/env node
/**
 * Content-loading smoke test for the ShiaEssentials CMS.
 *
 * Regression guard for the bug where opening a leaf category via the UI showed
 * "No content available" even though rows existed in `item_translations`
 * (due to syncRoute skipping the load after viewTranslations had already set
 * showTranslationsFor).
 *
 * Checks:
 *   1. Click-through navigation into a leaf category renders the expected rows
 *   2. Switching to an empty category clears stale rows and shows the empty state
 *   3. Browser Back re-loads the previous category's content rows
 *   4. Rapid navigation (hash change while loading) converges on the last hash
 *   5. Deep links render rows directly
 *
 * Prerequisites:
 *   - App served locally:            node serve.cjs
 *   - Playwright:                    npm i -D playwright && npx playwright install chromium
 *
 * Run:
 *   node tests/smoke-content-loading.cjs
 *
 * Environment overrides:
 *   BASE_URL         default http://localhost:8080
 *   SMOKE_EMAIL      default test@local.com
 *   SMOKE_PASSWORD   default test@123
 *   SMOKE_LANG       working language to select, default Urdu
 *   SMOKE_PATH       pipe-separated folder path to a leaf WITH content
 *                    default The Holy Quran|Juzz Wise|Juzz : 30
 *   SMOKE_ROWS       expected row count for that leaf, default 681
 *   SMOKE_EMPTY_ID   a leaf category id with NO content rows, default 2001497
 *   SMOKE_CATEGORY_ID  leaf category id used for deep-link/rapid-nav checks, default 2000185
 */
const { chromium } = require('playwright');

const BASE_URL = process.env.BASE_URL || 'http://localhost:8080';
const EMAIL = process.env.SMOKE_EMAIL || 'test@local.com';
const PASSWORD = process.env.SMOKE_PASSWORD || 'test@123';
const LANG = process.env.SMOKE_LANG || 'Urdu';
const PATH = (process.env.SMOKE_PATH || 'The Holy Quran|Juzz Wise|Juzz : 30').split('|');
const EXPECTED_ROWS = parseInt(process.env.SMOKE_ROWS || '681', 10);
const EMPTY_ID = process.env.SMOKE_EMPTY_ID || '2001497';
const CATEGORY_ID = process.env.SMOKE_CATEGORY_ID || '2000185';

const SLEEP = ms => new Promise(r => setTimeout(r, ms));
let failures = 0;
const check = (label, cond, extra = '') => {
    console.log(`${cond ? 'PASS' : 'FAIL'}  ${label}${extra ? `  [${extra}]` : ''}`);
    if (!cond) failures++;
};

/** Atomic snapshot of the translations view (single page.evaluate => consistent). */
const snapshot = page => page.evaluate(() => {
    const h3 = [...document.querySelectorAll('h3')].find(e => e.textContent.includes('Preview Grid'));
    const m = h3 && h3.textContent.match(/\((\d+) rows\)/);
    const transView = document.querySelector('div.max-w-\\[98\\%\\]');
    const h2 = transView ? transView.querySelector('h2') : null;
    const emptyEl = [...document.querySelectorAll('p')].find(e => e.textContent.includes('No content rows found'));
    const loadingEl = [...document.querySelectorAll('p')].find(e => e.textContent.includes('Loading content'));
    return {
        hash: location.hash,
        rows: m ? parseInt(m[1], 10) : null,
        tbody: document.querySelectorAll('table tbody tr').length,
        title: h2 ? h2.textContent.trim() : '',
        empty: emptyEl ? emptyEl.textContent.replace(/\s+/g, ' ').trim() : '',
        loading: !!loadingEl
    };
});

const waitFor = async (page, pred, timeoutMs, label) => {
    const start = Date.now();
    let last = null;
    while (Date.now() - start < timeoutMs) {
        last = await snapshot(page);
        if (pred(last)) return last;
        await SLEEP(500);
    }
    console.log(`(timeout waiting: ${label}; last state ${JSON.stringify(last)})`);
    return last;
};

(async () => {
    const browser = await chromium.launch({ headless: true });
    const page = await browser.newPage();
    const pageErrors = [];
    page.on('pageerror', err => pageErrors.push(String(err)));
    page.on('dialog', d => d.accept());

    try {
        // ---- Login ----
        await page.goto(`${BASE_URL}/`, { waitUntil: 'domcontentloaded', timeout: 60000 });
        await page.waitForSelector('input[type="email"]', { state: 'visible', timeout: 90000 });
        await page.fill('input[type="email"]', EMAIL);
        await page.fill('input[type="password"]', PASSWORD);
        await page.click('button[type="submit"]');
        await page.waitForSelector(`select:has(option:text-is("${LANG}"))`, { state: 'visible', timeout: 60000 });

        // ---- 1. Click-through navigation ----
        await page.locator(`select:has(option:text-is("${LANG}"))`).first().selectOption({ label: LANG });
        await page.waitForTimeout(1000);
        for (let i = 0; i < PATH.length - 1; i++) {
            await page.locator('tr', { hasText: PATH[i] }).first()
                .locator('button:has-text("Open")').first().click();
            await page.waitForTimeout(800);
        }
        await page.locator('tr', { hasText: PATH[PATH.length - 1] }).first()
            .locator('button:has-text("Content / Media")').first().click();
        let s = await waitFor(page, x => x.rows === EXPECTED_ROWS, 60000, 'click-through');
        check('1. click-through renders content rows', s.rows === EXPECTED_ROWS, `got ${s.rows}`);
        check('1. DOM rows match header count', s.tbody === s.rows, `tbody ${s.tbody} / header ${s.rows}`);

        // ---- 2. Empty category: no stale rows, informative empty state ----
        await page.evaluate(id => { window.location.hash = `#/translations/${id}`; }, EMPTY_ID);
        s = await waitFor(page,
            x => x.rows === 0 && x.hash === `#/translations/${EMPTY_ID}` && x.empty.includes(`#${EMPTY_ID}`),
            60000, 'empty category');
        check('2. empty category reports 0 rows', s.rows === 0, `got ${s.rows}`);
        check('2. no stale rows remain', s.tbody === 0, `tbody ${s.tbody}`);
        check(`2. empty state names category #${EMPTY_ID}`, s.empty.includes(`#${EMPTY_ID}`), s.empty.slice(0, 60));

        // ---- 3. Browser Back reloads the previous category ----
        await page.goBack();
        s = await waitFor(page, x => x.rows === EXPECTED_ROWS, 60000, 'back navigation');
        check('3. browser Back reloads previous category', s.rows === EXPECTED_ROWS, `got ${s.rows}`);

        // ---- 4. Rapid navigation converges on the last hash ----
        await page.evaluate(id => { window.location.hash = `#/translations/${id}`; }, EMPTY_ID);
        await SLEEP(80);
        await page.evaluate(id => { window.location.hash = `#/translations/${id}`; }, CATEGORY_ID);
        s = await waitFor(page,
            x => x.hash === `#/translations/${CATEGORY_ID}` && x.rows === EXPECTED_ROWS,
            60000, 'rapid nav');
        check('4. rapid navigation converges on last hash', s.rows === EXPECTED_ROWS, JSON.stringify(s).slice(0, 120));

        // ---- 5. Deep link in a fresh tab ----
        const page2 = await browser.newPage();
        page2.on('dialog', d => d.accept());
        await page2.goto(`${BASE_URL}/#/translations/${CATEGORY_ID}`, { waitUntil: 'domcontentloaded', timeout: 60000 });
        await page2.waitForSelector('input[type="email"]', { state: 'visible', timeout: 90000 });
        await page2.fill('input[type="email"]', EMAIL);
        await page2.fill('input[type="password"]', PASSWORD);
        await page2.click('button[type="submit"]');
        const s2 = await waitFor(page2, x => x.rows === EXPECTED_ROWS, 60000, 'deep link');
        check('5. deep link renders content rows', s2.rows === EXPECTED_ROWS, `got ${s2.rows}`);
        // The first row is not guaranteed to have Arabic (some Urdu rows only
        // carry the translation), so require text in any content column.
        const firstCells = await page2.locator('table tbody tr').first().locator('td').allInnerTexts().catch(() => []);
        const firstText = firstCells.slice(2, 6).map(t => t.trim()).filter(Boolean).join(' | ');
        check('5. first content row has text', firstText.length > 0, firstText.slice(0, 40));
        await page2.close();

        check('No page errors', pageErrors.length === 0, pageErrors.join(' | ').slice(0, 200));
    } catch (e) {
        failures++;
        console.error('SMOKE TEST CRASH:', e.message);
    } finally {
        console.log(failures === 0 ? '\nALL CHECKS PASSED' : `\n${failures} CHECK(S) FAILED`);
        await browser.close();
        process.exit(failures === 0 ? 0 : 1);
    }
})();
