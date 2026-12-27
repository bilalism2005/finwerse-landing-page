import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  HOW_IT_WORKS, SELL_BEFORE_BUY, bucketLine, dateProblem, readAnalyzerError, renameNote, tradeDateProblems,
  weekdayOnOrBefore, zeroCostSentence,
} from './impulseCopy.ts';

const TODAY = '2026-12-27';

test('date checks: form, weekend, future', () => {
  assert.equal(dateProblem('10/01/2025', TODAY), 'Use the form 2025-01-10');
  assert.equal(dateProblem('2025-02-30', TODAY), 'Use the form 2025-01-10');
  assert.equal(dateProblem('2025-01-11', TODAY), '11 Jan 2025 is a Saturday. The market was closed.');
  assert.equal(dateProblem('2025-01-12', TODAY), '12 Jan 2025 is a Sunday. The market was closed.');
  assert.equal(dateProblem('2026-12-28', TODAY), 'This date is in the future.');
  assert.equal(dateProblem('2025-01-10', TODAY), null);
});

test('sale before purchase is shown under the sale date', () => {
  assert.deepEqual(tradeDateProblems('2025-01-10', '2025-01-09', TODAY), { sell_date: SELL_BEFORE_BUY });
  assert.deepEqual(tradeDateProblems('2025-01-10', '2025-01-10', TODAY), {});
});

test('default dates move off weekends', () => {
  assert.equal(weekdayOnOrBefore('2026-12-27'), '2026-12-25');   // Sunday -> Friday
  assert.equal(weekdayOnOrBefore('2026-12-25', 7), '2026-12-18');
});

test('zero cost reasons give one sentence each; unknown gives none', () => {
  assert.match(zeroCostSentence('matched_rule')!, /already matched the score rule/);
  assert.match(zeroCostSentence('no_rule_date')!, /never reached/);
  assert.match(zeroCostSentence('rule_dates_not_better')!, /would not have done better/);
  assert.equal(zeroCostSentence(null), null);
  assert.equal(zeroCostSentence(undefined), null);
});

test('rename note only when the symbol differs', () => {
  assert.equal(renameNote('zomato', 'ETERNAL'), 'You entered ZOMATO. Results are for ETERNAL.');
  assert.equal(renameNote(' infy ', 'INFY'), null);
  assert.equal(renameNote(undefined, 'INFY'), null);
});

test('bucket line', () => {
  assert.equal(bucketLine('medium'), 'Checked as Medium (1-4 months)');
  assert.equal(bucketLine(undefined), null);
});

test('422 not_trading_day goes under the named field', () => {
  const msg = '12 Jan 2025 was a Sunday, so the market was closed. Try 10 Jan 2025 or 13 Jan 2025.';
  const err = { response: { status: 422, data: { detail: { code: 'not_trading_day', trade: 2, field: 'buy_date', date: '2025-01-12', message: msg } } } };
  assert.deepEqual(readAnalyzerError(err), { kind: 'field', trade: 2, field: 'buy_date', message: msg });
  const sbb = { response: { status: 422, data: JSON.stringify({ detail: { code: 'sell_before_buy', trade: 1, message: SELL_BEFORE_BUY } }) } };
  assert.deepEqual(readAnalyzerError(sbb), { kind: 'field', trade: 1, field: 'sell_date', message: SELL_BEFORE_BUY });
});

test('other errors are plain sentences, never a raw body', () => {
  const tooMany = 'Too many trade checks in a short time. Please try again in a few minutes.';
  assert.deepEqual(readAnalyzerError({ response: { status: 429, data: { detail: tooMany } } }), { kind: 'general', message: tooMany });
  assert.equal(readAnalyzerError({ response: { status: 422, data: { detail: [{ loc: ['body'] }] } } }).message,
    "Couldn't check these trades. Please try again.");
  assert.equal(readAnalyzerError({ response: { status: 500, data: '<html>' } }).message, "Couldn't check these trades. Please try again.");
  assert.match(readAnalyzerError({ response: { status: 401 } }).message, /sign in/);
});

test('no judging words on the screen or in its copy (rule I5)', () => {
  const screen = readFileSync(new URL('../../app/impulse.tsx', import.meta.url), 'utf8');
  const copy = readFileSync(new URL('./impulseCopy.ts', import.meta.url), 'utf8');
  for (const text of [screen, copy, HOW_IT_WORKS]) {
    assert.doesNotMatch(text, /avoidable|impulse loss|data-backed/i);
  }
});
