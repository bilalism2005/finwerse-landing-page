import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  alsoMentionedLine, extraSymbols, feedRows, formatStoryDate, freshnessLines, newestDate, sentimentBadge,
} from './newsCopy.ts';

const today = new Date(2026, 11, 27, 10, 0);   // phone's local date: 27 Dec 2026

test('labels only from sentiment_label', () => {
  assert.deepEqual(sentimentBadge('positive'), { word: 'Positive', tone: 'positive' });
  assert.deepEqual(sentimentBadge('neutral'), { word: 'Neutral', tone: 'warning' });
  assert.deepEqual(sentimentBadge('negative'), { word: 'Negative', tone: 'negative' });
  assert.equal(sentimentBadge(null), null);
  assert.equal(sentimentBadge(undefined), null);
  assert.equal(sentimentBadge(0.9), null);    // an old polarity number never becomes a label
});

test('freshness: loading, none, fresh, paused', () => {
  assert.deepEqual(freshnessLines(undefined, today), { subtitle: '', pausedNote: null });
  assert.deepEqual(freshnessLines(null, today), { subtitle: 'No stories yet', pausedNote: null });
  assert.deepEqual(freshnessLines('2026-12-25T18:00:00', today), { subtitle: 'Newest story: 25 Dec 2026', pausedNote: null });
  assert.deepEqual(freshnessLines('2026-12-24T09:00:00Z', today), {
    subtitle: 'Newest story: 24 Dec 2026',
    pausedNote: 'No new stories since 24 Dec 2026. News updates may be paused.',
  });
  assert.equal(freshnessLines('2026-12-01', today).pausedNote, 'No new stories since 1 Dec 2026. News updates may be paused.');
  assert.equal(formatStoryDate('nope'), null);
});

test('newest date of a list', () => {
  assert.equal(newestDate([{ article_date: '2026-11-30T00:00:00' }, { article_date: '2026-12-01T00:00:00' }, {}]), '2026-12-01T00:00:00');
  assert.equal(newestDate([]), null);
});

test('one-stock lists put mentioned rows under "Also mentioned"; not_relevant never shows', () => {
  const rows = feedRows([
    { id: 1, relevance: 'subject' }, { id: 2, relevance: 'mentioned' }, { id: 3, relevance: null },
    { id: 4, relevance: 'not_relevant' }, { id: 5 },
  ]);
  assert.deepEqual(rows.map((r) => (r.kind === 'header' ? r.title : r.item.id)), [1, 3, 5, 'Also mentioned', 2]);
  assert.deepEqual(feedRows([{ id: 1, relevance: 'subject' }]).map((r) => r.kind), ['article']);
});

test('extra symbols and the also-mentioned line', () => {
  assert.deepEqual(extraSymbols('SBIN', ['SBIN', 'PNB', 'BANKBARODA', 'CANBK']), ['PNB', 'BANKBARODA']);
  assert.deepEqual(extraSymbols('SBIN', undefined), []);
  assert.equal(alsoMentionedLine(['HDFCBANK', 'ICICIBANK']), 'Also mentioned: HDFCBANK, ICICIBANK');
  assert.equal(alsoMentionedLine([]), null);
});

test('screens drop the old wording and the numeric article score', () => {
  const news = readFileSync(new URL('../../app/news.tsx', import.meta.url), 'utf8');
  const article = readFileSync(new URL('../../app/article/[id].tsx', import.meta.url), 'utf8');
  assert.doesNotMatch(news, /Real-time|Bullish|Bearish/);
  assert.doesNotMatch(article, /polarity \* 100|Bullish|Bearish/);
});
