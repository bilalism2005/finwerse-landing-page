import { test } from 'node:test';
import assert from 'node:assert/strict';
import { MAX_ASK_CHARS, healthQuestion, prefillText, stockQuestion } from './prefill.ts';
import { SUGGESTIONS } from './copy.ts';

test('ask fills an empty box, trimmed', () => {
  assert.equal(prefillText('', '  Why does TCS have this score for 1-4 months?  '), 'Why does TCS have this score for 1-4 months?');
  assert.equal(prefillText('   ', 'Hi'), 'Hi');
});

test('text the user already typed is never replaced', () => {
  assert.equal(prefillText('my own words', 'Hi'), null);
});

test('nothing to fill for empty, missing or non-text values', () => {
  assert.equal(prefillText('', undefined), null);
  assert.equal(prefillText('', ''), null);
  assert.equal(prefillText('', '   '), null);
  assert.equal(prefillText('', 42), null);
  assert.equal(prefillText('', ['First', 'Second']), 'First');
});

test('ask is capped at 300 characters', () => {
  assert.equal(prefillText('', 'a'.repeat(500))?.length, MAX_ASK_CHARS);
});

test('the questions from Stock Detail and Health', () => {
  assert.equal(stockQuestion('reliance', '1-4 months'), 'Why does RELIANCE have this score for 1-4 months?');
  assert.equal(healthQuestion('Medium (1-4 months)'), 'What is weak in my portfolio for Medium (1-4 months), and why?');
});

test('v2 suggestions are the K1 four, in order', () => {
  assert.deepEqual(SUGGESTIONS, [
    'What is weak in my portfolio?',
    'Review my past trades',
    'Why does Reliance have this score?',
    'What does RSI mean?',
  ]);
});
