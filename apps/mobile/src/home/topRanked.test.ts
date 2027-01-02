// Home top 10 by rank and the stock page without the old scores (spec/capabilities/probability-scores.md rule 73;
// spec/ui.md Home and Stock Detail, 2027-01-02 blocks). Pure functions and source checks; no React Native.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  HELP_BUTTON, HELP_CLOSE, HELP_TITLE, TOP_EMPTY, TOP_ERROR, TOP_HEADING,
  helpCount, helpSentences, parseTopRanked, topBottomLine, topDateLine, topTile,
} from './homeCopy.ts';

const body = {
  timeframe: 'medium', horizon_days: 30, score_date: '2027-01-01', mv_conf: 60, rank_total: 1857,
  items: [
    { symbol: 'ZED', name: 'ZED LIMITED', score_rank: 9, base_close: 50, up_pct: 9.9, up_price: 54.95, mv_conf: 60 },
    { symbol: 'ABC', name: 'ABC LIMITED', score_rank: 1, base_close: 1234.55, up_pct: 4.2, up_price: 1286.4, mv_conf: 60 },
    { symbol: 'MID', name: null, score_rank: 4, base_close: null, up_pct: 4.2, up_price: null, mv_conf: 60 },
  ],
};

test('items keep the server order (never re-sorted by rank, name or rise)', () => {
  const r = parseTopRanked(body, 'medium')!;
  assert.deepEqual(r.items.map((i) => i.symbol), ['ZED', 'ABC', 'MID']);
  assert.equal(r.rank_total, 1857);
  assert.equal(r.mv_conf, 60);
  assert.equal(r.score_date, '2027-01-01');
});

test('a body without items is unusable; a saved copy without rank_total reads as null', () => {
  assert.equal(parseTopRanked({}, 'short'), null);
  assert.equal(parseTopRanked(null, 'short'), null);
  const old = parseTopRanked({ score_date: '2027-01-01', mv_conf: 60, items: [] }, 'long')!;
  assert.equal(old.rank_total, null);
  assert.deepEqual(old.items, []);
});

test('tile with a price: name, ticker, price and the rise level only', () => {
  const t = topTile(parseTopRanked(body, 'medium')!.items[1], '2027-01-01');
  assert.equal(t.title, 'Abc Limited');
  assert.equal(t.subtitle, 'ABC');
  assert.equal(t.price, '\u20B91,234.55');
  assert.equal(t.rise, '\u25B2 \u20B91,286.40 (+4.2%)');
  assert.equal(
    t.a11y,
    'Abc Limited, ABC. Price 1,234 rupees 55 paise, the close on 1 Jan 2027. Rise level 1,286 rupees 40 paise, up 4.2 percent.',
  );
});

test('tile without base_close: no price, "▲ +4.2%", ticker as the title when there is no name', () => {
  const t = topTile(parseTopRanked(body, 'medium')!.items[2], '2027-01-01');
  assert.equal(t.title, 'MID');
  assert.equal(t.subtitle, null);
  assert.equal(t.price, null);
  assert.equal(t.rise, '\u25B2 +4.2%');
  assert.equal(t.a11y, 'MID. Rise level: up 4.2 percent.');
});

test('tile without up_pct: the price stays, no rise line', () => {
  const t = topTile({ symbol: 'X', name: 'X Co', base_close: 10, up_pct: null, up_price: null });
  assert.equal(t.price, '\u20B910.00');
  assert.equal(t.rise, null);
  assert.equal(t.a11y, 'X Co, X. Price 10 rupees.');
});

test('no tile text carries a rank, score, came-true number or band word', () => {
  for (const item of parseTopRanked(body, 'medium')!.items) {
    const t = topTile(item, '2027-01-01');
    const all = [t.title, t.subtitle ?? '', t.price ?? '', t.rise ?? '', t.a11y].join(' ');
    assert.doesNotMatch(all, /\b(rank|score|came true|strong|okayish|weak)\b/i);
    assert.doesNotMatch(all, /#\d/);
  }
});

test('date line and bottom line', () => {
  assert.equal(topDateLine('2027-01-01'), 'From the close on 1 Jan 2027');
  assert.equal(topDateLine('2026-12-31'), 'From the close on 31 Dec 2026');
  assert.equal(topDateLine(null), null);
  assert.equal(
    topBottomLine(60),
    '\u25B2 = the price similar past cases reached at some point in this period (in 60 of 100 cases). Not a recommendation.',
  );
  assert.equal(
    topBottomLine(null),
    '\u25B2 = the price similar past cases reached at some point in this period. Not a recommendation.',
  );
});

test('state texts are the spec wording', () => {
  assert.equal(TOP_HEADING, 'Top 10 stocks by rank');
  assert.equal(TOP_EMPTY, 'No top 10 for this period yet. Please check again later.');
  assert.equal(TOP_ERROR, "Couldn't load the top 10 stocks. Check your connection.");
});

test('help count: rounded down to the nearest 100 with grouping; exact under 100', () => {
  assert.equal(helpCount(1857), '1,800');
  assert.equal(helpCount(1900), '1,900');
  assert.equal(helpCount(2054), '2,000');
  assert.equal(helpCount(100), '100');
  assert.equal(helpCount(57), '57');
  for (const bad of [null, undefined, 0, -5, NaN, 1857.5, Infinity, '1857']) assert.equal(helpCount(bad), null, String(bad));
});

test('help sentence 1 from rank_total, and the no-number line', () => {
  assert.equal(helpSentences(1857)[0], 'Every day after the market closes, we look at about 1,800 stocks.');
  assert.equal(helpSentences(57)[0], 'Every day after the market closes, we look at 57 stocks.');
  for (const bad of [null, undefined, 0, -5, NaN, 1857.5]) {
    assert.equal(helpSentences(bad)[0], 'Every day after the market closes, we look at all the stocks we score.');
  }
  assert.equal(helpSentences(1857).length, 5);
  assert.deepEqual(helpSentences(1857).slice(1), helpSentences(null).slice(1));
  assert.equal(helpSentences(null)[4], 'This is not advice. Any stock can still fall.');
});

test('no number in the help text that is not from rank_total', () => {
  for (const s of helpSentences(null)) assert.doesNotMatch(s.replace('These 10 stocks', ''), /\d/);
});

const BANNED = /\b(buy|buying|sell|selling|avoid|invest|investing|chance|chances|probability|target|stop)\b/i;

test('help title, sentences, button label and hint, and the list lines have no banned word', () => {
  const texts = [
    HELP_TITLE, HELP_CLOSE, HELP_BUTTON.label, HELP_BUTTON.hint, TOP_HEADING, TOP_EMPTY, TOP_ERROR,
    topBottomLine(60), topBottomLine(null), ...helpSentences(1857), ...helpSentences(null),
  ];
  for (const t of texts) assert.doesNotMatch(t, BANNED, t);
});

// The screens have no component test runner; these read the source so a reintroduced score or old endpoint fails here.
const read = (p: string) => readFileSync(new URL(p, import.meta.url), 'utf8');

test('the stock page renders no Overall, Technical or Safety score', () => {
  const src = read('../../app/stock/[symbol].tsx');
  assert.doesNotMatch(src, /\.(overall|technical|safety)\b/);
  assert.doesNotMatch(src, /'(technical|safety|overall)'/);
  assert.doesNotMatch(src, /Finwerse score|Why this score|Price trend|Company finances|scale \u2212100 to 100/);
  assert.match(src, /<ProbabilityCard/);
  assert.match(src, /News mood/);
});

test('Home reads GET /stocks/top-ranked and never GET /stocks/top, with no score column', () => {
  const home = read('../../app/(tabs)/index.tsx');
  const svc = read('../api/stockService.ts');
  assert.match(svc, /\/stocks\/top-ranked\?timeframe=/);
  assert.doesNotMatch(svc, /\/stocks\/top\?/);
  assert.doesNotMatch(home, /getTopStocks|centreBar|Strongest signals|Score -100 to 100|HORIZON_CONTEXT/);
  assert.doesNotMatch(home, /\.sort\(/);
  assert.match(home, /accessibilityLabel=\{HELP_BUTTON\.label\}/);
});
