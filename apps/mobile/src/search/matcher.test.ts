/**
 * Matcher tests -- spec/capabilities/stock-search.md "Success Criteria -> Matching".
 * Run under plain Node (>= 22.18 / 24, native TypeScript stripping), from apps/mobile:
 *   node --test src/search/matcher.test.ts
 * No dependencies (node:test + node:assert only).
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { search, normalize, stripNoise, displayName, osaDistance, buildIndex, type IndexItem } from './matcher.ts';

const FIXTURE: IndexItem[] = [
  ['ETERNAL', 'ETERNAL LIMITED', ['blinkit', 'zomato'], 1],
  ['RELIANCE', 'RELIANCE INDUSTRIES LIMITED', ['ril'], 1],
  ['RPOWER', 'RELIANCE POWER LIMITED', [], 2],
  ['RELINFRA', 'RELIANCE INFRASTRUCTURE LIMITED', [], 2],
  ['HDFCBANK', 'HDFC BANK LIMITED', ['hdfc'], 1],
  ['HDFCLIFE', 'HDFC LIFE INSURANCE COMPANY LIMITED', [], 1],
  ['HDFCAMC', 'HDFC ASSET MANAGEMENT COMPANY LIMITED', [], 2],
  ['SBIN', 'STATE BANK OF INDIA', ['sbi'], 1],
  ['SBILIFE', 'SBI LIFE INSURANCE COMPANY LIMITED', [], 1],
  ['SBICARD', 'SBI CARDS AND PAYMENT SERVICES LIMITED', [], 2],
  // Both news tier 1 (as in the real DB); TMPV has priority 1 so it ranks first.
  ['TMPV', 'TATA MOTORS PASSENGER VEHICLES LIMITED', ['tata motors'], 1, 1],
  ['TMCV', 'TATA MOTORS LIMITED', ['tata motors'], 1],
  ['TATASTEEL', 'TATA STEEL LIMITED', [], 1],
  ['M&M', 'MAHINDRA & MAHINDRA LIMITED', [], 1],
  ['LT', 'LARSEN & TOUBRO LIMITED', ['l and t'], 1],
  ['BAJAJ-AUTO', 'BAJAJ AUTO LIMITED', [], 1],
  ['NESTLEIND', 'NESTLE INDIA LIMITED', [], 1],
  ['NOBROW', null, [], 3],
  // Tie-break fixtures ("qz" -> all ticker-prefix hits).
  ['QZA', 'ALPHA ONE', [], 2],
  ['QZB', 'BRAVO TWO', [], 1],
  ['QZC', 'CHARLIE THREE', [], 1],
  ['QZLONGER', 'DELTA FOUR', [], 1],
  // Strict-tier fixtures ("abc"): ABCD is a ticker-prefix hit (tier 2, news tier 3); ZZZ has alias "abc" (tier 3, news tier 1).
  ['ABCD', 'DELTA ZZ', [], 3],
  ['ZZZ', 'OMEGA ZZ', ['abc'], 1],
];

const syms = (q: string) => search(FIXTURE, q).map((m) => m.symbol);

test('zomato -> ETERNAL first, via alias', () => {
  const r = search(FIXTURE, 'zomato');
  assert.equal(r[0].symbol, 'ETERNAL');
  assert.equal(r[0].matchedVia, 'alias');
  assert.equal(r[0].alias, 'zomato');
});

test('eternal -> ETERNAL first (tier 1, via ticker)', () => {
  const r = search(FIXTURE, 'eternal');
  assert.equal(r[0].symbol, 'ETERNAL');
  assert.equal(r[0].matchTier, 1);
  assert.equal(r[0].matchedVia, 'ticker');
});

test('relience -> RELIANCE first (fuzzy, distance 1)', () => {
  const r = search(FIXTURE, 'relience');
  assert.equal(r[0].symbol, 'RELIANCE');
  assert.equal(r[0].matchTier, 7);
  assert.equal(r[0].distance, 1);
});

test('transposition typo relaince -> RELIANCE (costs 1)', () => {
  assert.equal(osaDistance('ab', 'ba', 1), 1);
  const r = search(FIXTURE, 'relaince');
  assert.equal(r[0].symbol, 'RELIANCE');
  assert.equal(r[0].distance, 1);
});

test("'reliance ind' and 'reliance industries' -> RELIANCE first", () => {
  assert.equal(syms('reliance ind')[0], 'RELIANCE');
  assert.equal(syms('reliance industries')[0], 'RELIANCE');
});

test("'tata mot' -> TMPV then TMCV", () => {
  const r = syms('tata mot');
  assert.deepEqual(r.slice(0, 2), ['TMPV', 'TMCV']);
});

test('hdfc -> HDFCBANK among results', () => {
  assert.ok(syms('hdfc').includes('HDFCBANK'));
});

test('sbi -> SBIN first (shorter ticker), then SBILIFE, SBICARD (news tier)', () => {
  const r = syms('sbi');
  assert.equal(r[0], 'SBIN');
  // SBILIFE and SBICARD are both 7 chars, news tier 1 beats 2.
  assert.deepEqual(r.slice(0, 3), ['SBIN', 'SBILIFE', 'SBICARD']);
});

test('qxzvb -> empty', () => {
  assert.deepEqual(syms('qxzvb'), []);
});

test('empty / punctuation-only query -> empty', () => {
  assert.deepEqual(syms(''), []);
  assert.deepEqual(syms('   '), []);
  assert.deepEqual(syms('--'), []);
});

test('one-character query returns only tickers beginning with that character', () => {
  const r = search(FIXTURE, 'r');
  assert.ok(r.length > 0);
  for (const m of r) {
    assert.ok(m.symbol.toLowerCase().startsWith('r'), m.symbol);
    assert.ok(m.matchTier <= 2);
  }
  // 'z' must not return ETERNAL (alias 'zomato' starts with z but 1-char is tickers only).
  assert.ok(!syms('z').includes('ETERNAL'));
  assert.deepEqual(syms('z'), ['ZZZ']);
});

test('three-char query never fuzzy; four-char can', () => {
  for (const q of ['hdx', 'rlx', 'sbn', 'xyz']) {
    for (const m of search(FIXTURE, q)) assert.ok(m.matchTier < 7, `${q} -> ${m.symbol}`);
  }
  assert.deepEqual(syms('sbn'), []); // documented 3-char typo gap (rule 15)
  const four = search(FIXTURE, 'hdfx'); // one substitution from "hdfc"
  assert.ok(four.some((m) => m.matchTier === 7 && m.symbol === 'HDFCBANK'));
});

test('strict tier order: tier-2 candidate beats tier-3 even when tier-3 has the better news tier', () => {
  const r = search(FIXTURE, 'abc');
  assert.equal(r[0].symbol, 'ABCD');
  assert.equal(r[0].matchTier, 2);
  assert.equal(r[1].symbol, 'ZZZ');
  assert.equal(r[1].matchTier, 3);
  assert.ok(r[0].tier > r[1].tier);
});

test('ties: news tier, then shorter matched string, then alphabetical; repeatable', () => {
  const r = syms('qz');
  assert.deepEqual(r, ['QZB', 'QZC', 'QZLONGER', 'QZA']);
  for (let i = 0; i < 5; i++) assert.deepEqual(syms('qz'), r);
});

test('M&M, L&T and diacritic/punctuation/case variants behave like the plain form', () => {
  assert.equal(normalize('L&T'), 'lt');
  assert.equal(normalize('M&M'), 'mm');
  assert.equal(normalize('Larsen & Toubro'), 'larsen and toubro');
  assert.equal(syms('M&M')[0], 'M&M');
  assert.equal(syms('mm')[0], 'M&M');
  assert.equal(syms('L&T')[0], 'LT');
  assert.equal(syms('l and t')[0], 'LT');
  assert.equal(syms('bajaj auto')[0], 'BAJAJ-AUTO');
  assert.equal(syms('BAJAJ-AUTO')[0], 'BAJAJ-AUTO');
  const plain = syms('reliance');
  assert.deepEqual(syms('RELIANCE'), plain);
  assert.deepEqual(syms('  Réliance!! '), plain);
  assert.deepEqual(syms('Zómato'), syms('zomato'));
});

test('display name keeps Limited/Industries; stripping is matching-only', () => {
  const r = search(FIXTURE, 'reliance industries')[0];
  assert.equal(r.name, 'RELIANCE INDUSTRIES LIMITED');
  assert.equal(displayName(r.name!), 'Reliance Industries Limited');
  assert.equal(displayName('HDFC BANK LIMITED'), 'HDFC Bank Limited');
  assert.equal(stripNoise('reliance industries limited'), 'reliance');
  assert.equal(stripNoise('limited'), 'limited'); // never to empty
  assert.equal(stripNoise('co ltd'), 'co');
});

test('never more than 10 results', () => {
  const many: IndexItem[] = Array.from({ length: 50 }, (_, i) => [`AB${String(i).padStart(2, '0')}`, `ABC CORP ${i}`, [], 3]);
  assert.equal(search(many, 'ab').length, 10);
  assert.equal(search(many, 'abc').length, 10);
});

test('null-name rows are searchable by ticker; prepared and raw index agree', () => {
  assert.deepEqual(syms('nobr'), ['NOBROW']);
  const prepared = buildIndex(FIXTURE);
  assert.deepEqual(search(prepared, 'sbi').map((m) => m.symbol), syms('sbi'));
});

test('priority beats news tier within a match tier; 4-tuples are tolerated (priority 0)', () => {
  const idx: IndexItem[] = [
    ['PRA', 'ALPHA', [], 1], // 4-tuple, news tier 1
    ['PRB', 'BRAVO', [], 3, 2], // worse news tier but priority 2
    ['PRC', 'CHARLIE', [], 2, 1],
  ];
  const r = search(idx, 'pr');
  assert.deepEqual(r.map((m) => m.symbol), ['PRB', 'PRC', 'PRA']);
  assert.equal(r[2].priority, 0);
  assert.deepEqual(search([['ONLY', 'ONLY CO', [], 1]], 'only').map((m) => m.symbol), ['ONLY']);
});

test('priority never overrides match tier', () => {
  const idx: IndexItem[] = [
    ['WXYZ', 'FIRST', [], 3, 0], // ticker prefix (tier 2)
    ['AAAA', 'OTHER', ['wxy'], 1, 99], // exact alias (tier 3), huge priority
  ];
  const r = search(idx, 'wxy');
  assert.deepEqual(r.map((m) => m.symbol), ['WXYZ', 'AAAA']);
});

// ---------------------------------------------------------------------------
// indexUtils: isValidItems + fetchAllPages
// ---------------------------------------------------------------------------
import { isValidItems, fetchAllPages } from './indexUtils.ts';

test('isValidItems accepts well-formed 4- and 5-element tuples', () => {
  assert.equal(isValidItems(FIXTURE), true);
  assert.equal(isValidItems([['A', null, [], 1], ['B', 'B LTD', ['x'], 2, 5]]), true);
  assert.equal(isValidItems([]), true);
});

test('isValidItems rejects malformed elements', () => {
  assert.equal(isValidItems('nope'), false);
  assert.equal(isValidItems([['A', null, [1], 1]]), false); // alias not string
  assert.equal(isValidItems([['A', null, 'x', 1]]), false); // aliases not array
  assert.equal(isValidItems([['A', null, [], '1']]), false); // tier not number
  assert.equal(isValidItems([['A', 5, [], 1]]), false); // name not string|null
  assert.equal(isValidItems([['A', null, [], 1, 'hi']]), false); // priority not number
  assert.equal(isValidItems([[1, null, [], 1]]), false); // symbol not string
  assert.equal(isValidItems([['A', null, []]]), false); // too short
  assert.equal(isValidItems([null]), false);
});

test('fetchAllPages continues past short pages until an empty page', async () => {
  const data = Array.from({ length: 25 }, (_, i) => i);
  const calls: number[] = [];
  const out = await fetchAllPages(async (from) => {
    calls.push(from);
    return data.slice(from, from + 10 > 20 ? from + 5 : from + 10).slice(0, 7); // server caps at 7 rows
  });
  assert.deepEqual(out, data);
  assert.equal(calls[calls.length - 1], 25);
});

test('fetchAllPages honours the safety cap', async () => {
  let n = 0;
  const out = await fetchAllPages(async () => { n++; return [1]; }, 5);
  assert.equal(n, 5);
  assert.equal(out.length, 5);
});

test('matcher outputs unchanged for fixture queries', () => {
  const idx = buildIndex(FIXTURE);
  assert.equal(search(idx, 'ril')[0].symbol, 'RELIANCE');
  assert.equal(search(idx, 'ril')[0].matchedVia, 'alias');
});

import { buildRowLabel, scoreDisplay } from './rowLabel.ts';

test('scoreDisplay bands the rounded value (65.6 -> 66 green Strong)', () => {
  assert.deepEqual(scoreDisplay(65.6), { rounded: 66, band: 'green', word: 'Strong' });
  assert.equal(scoreDisplay(50)?.word, 'Okayish');
  assert.equal(scoreDisplay(20)?.word, 'Weak');   // design review 2026-12-23: never 'Building' for a weak score
  assert.equal(scoreDisplay(65.4)?.band, 'amber');
  assert.equal(scoreDisplay(39.4)?.band, 'red');
  assert.equal(scoreDisplay(undefined), null);
  assert.equal(scoreDisplay(NaN), null);
});

test('buildRowLabel follows the spec pattern', () => {
  assert.equal(
    buildRowLabel({ symbol: 'RELIANCE', companyName: 'Reliance Industries Limited', alias: 'RIL', score: 66 }),
    'RELIANCE, Reliance Industries Limited, also known as RIL, score 66, Strong'
  );
  assert.equal(buildRowLabel({ symbol: 'ABC', rank: 3 }), 'rank 3, ABC, no score yet');
});

import { coerceScore } from './indexUtils.ts';

test('fetchAllPages stops when a page repeats the first key (server ignoring ranges)', async () => {
  let calls = 0;
  const out = await fetchAllPages(
    async () => { calls++; return [{ k: 'A' }, { k: 'B' }]; },
    100,
    (r) => r.k
  );
  assert.equal(calls, 2);
  assert.equal(out.length, 2);
});

test('fetchAllPages key guard does not stop distinct pages', async () => {
  const pages = [[{ k: 'A' }], [{ k: 'B' }], [{ k: 'C' }], []];
  let i = 0;
  const out = await fetchAllPages(async () => pages[i++], 100, (r) => r.k);
  assert.deepEqual(out.map((r) => r.k), ['A', 'B', 'C']);
});

test('coerceScore preserves null/undefined (no 0 coercion)', () => {
  assert.equal(coerceScore(null), null);
  assert.equal(coerceScore(undefined), null);
  assert.equal(coerceScore(''), null);
  assert.equal(coerceScore('abc'), null);
  assert.equal(coerceScore(0), 0);
  assert.equal(coerceScore('42.5'), 42.5);
  assert.equal(coerceScore(-100), -100);
});

import { applyTopResponse, visibleTop, failureKind, hasRows } from './topStocksState.ts';

test('late old-timeframe response does not affect the new timeframe', () => {
  let m = applyTopResponse({}, 'medium', ['M1', 'M2']); // medium landed first
  m = applyTopResponse(m, 'short', ['S1']); // short's late response
  assert.deepEqual(visibleTop(m, 'medium'), ['M1', 'M2']);
  assert.deepEqual(visibleTop(m, 'short'), ['S1']);
  assert.deepEqual(visibleTop(m, 'long'), []);
});

test('cache then fresh replaces only its own slot', () => {
  let m = applyTopResponse({}, 'short', ['cached']);
  assert.equal(failureKind(m, 'short'), 'refreshFailed');
  m = applyTopResponse(m, 'short', ['fresh1', 'fresh2']);
  assert.deepEqual(visibleTop(m, 'short'), ['fresh1', 'fresh2']);
});

test('failure with no rows is an error; with rows showing it is a soft refresh failure', () => {
  assert.equal(hasRows({}, 'short'), false);
  assert.equal(failureKind({}, 'short'), 'error');
  const m = applyTopResponse({}, 'short', ['x']);
  assert.equal(failureKind(m, 'short'), 'refreshFailed');
  assert.equal(failureKind(m, 'medium'), 'error'); // other timeframe has nothing
});
