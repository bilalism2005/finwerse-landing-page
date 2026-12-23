// The new probability scores on the stock screen (spec/capabilities/probability-scores.md rules 62 and 65), first on the
// stock screen with its own Short / Medium / Long tabs (owner 2026-12-24). Short plain words for a total beginner (owner
// 2026-12-24): the period once under the tabs, "Went up 3.1% or more", "Accuracy 58%", "Beat most stocks / 58 of 100 times
// / others 50". Rings show the same numbers. The day's rank is one small line at the end. Every element keeps its full
// plain-language sentence as its accessibility label (platform rule 4). Words and data come from src/probability/lines.ts.
import { useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';
import Animated, { FadeIn, ReduceMotion } from 'react-native-reanimated';
import { getStockProbability } from '../../src/api/stockService';
import { useCached } from '../../src/cache/cache';
import { CARD_TITLE, accuracyLine, rankLine, visualFor } from '../../src/probability/lines';
import type { VisualStat } from '../../src/probability/lines';
import { formatAsOf } from '../../src/chat/format';
import type { ThemeTokens } from '../../src/theme/tokens';
import type { Timeframe } from '../../src/store';
import { Ring } from '../ui/Ring';
import { SegmentedControl } from '../ui/SegmentedControl';

const TABS: { value: Timeframe; label: string }[] = [
  { value: 'short', label: 'Short' }, { value: 'medium', label: 'Medium' }, { value: 'long', label: 'Long' },
];

/** Good / bad / neutral colour of a stat, against the average stock (or, for a move row, by its direction). */
function toneOf(st: VisualStat, t: ThemeTokens): string {
  if (st.valueText) return st.higherIsBetter ? t.positive : t.negative;
  const diff = st.avg != null ? st.value - st.avg : st.accuracy ? (st.value >= 60 ? (st.higherIsBetter ? 2 : -2) : 0) : 0;
  const good = st.higherIsBetter ? diff >= 2 : diff <= -2;
  const bad = st.higherIsBetter ? diff <= -2 : diff >= 2;
  return good ? t.positive : bad ? t.negative : t.accent;
}

/** A translucent version of a #rrggbb token for tinted tiles. */
const tint = (hex: string, alpha: string) => (/^#[0-9a-f]{6}$/i.test(hex) ? `${hex}${alpha}` : hex);

export function ProbabilityCard({ symbol, initialTimeframe, tokens }: { symbol: string; initialTimeframe: Timeframe; tokens: ThemeTokens }) {
  const [timeframe, setTimeframe] = useState<Timeframe>(initialTimeframe);
  // Shown at once from the saved copy, and checked with the server on every open (a cheap 304 when unchanged). The key
  // carries the row layout version: an app update never shows a copy saved in an older layout.
  const q = useCached(`prob:v4:${symbol.toUpperCase()}`, () => getStockProbability(symbol), 0);
  const s = styles(tokens);
  // While the first copy loads, hold the card's place so the screen does not jump when it arrives (owner 2026-12-24: the
  // page seemed to scroll by itself). A stock with no rows at all shows no card.
  if (!q.data) return q.loading ? <View style={[s.card, s.placeholder]} accessible accessibilityRole="progressbar" accessibilityLabel="Loading what happened before" /> : null;
  if (!q.data.timeframes.length) return null;
  const row = q.data.timeframes.find((t) => t.timeframe === timeframe);
  const v = row ? visualFor(row, q.data.score_date ? formatAsOf(q.data.score_date) : null) : null;
  const move = v?.stats.find((st) => st.key !== 'most' && st.key !== 'nifty');
  const pair = v?.stats.filter((st) => st.key === 'most' || st.key === 'nifty') ?? [];

  return (
    <View style={s.card}>
      <View style={s.headRow}>
        <Text style={s.title} accessibilityRole="header" maxFontSizeMultiplier={1.6}>{CARD_TITLE}</Text>
        <View style={s.badge}><Text style={s.badgeText}>NEW</Text></View>
      </View>
      <SegmentedControl options={TABS} value={timeframe} onChange={setTimeframe} tokens={tokens} style={{ backgroundColor: tokens.secondarySurface }} />
      {v ? <Text style={s.period}>{v.period}</Text> : null}

      {!v ? <Text style={s.empty}>No numbers for this period yet.</Text> : (
        <Animated.View key={timeframe} entering={FadeIn.duration(150).reduceMotion(ReduceMotion.System)} style={s.body}>
          {move ? <MoveTile st={move} s={s} t={tokens} /> : null}

          {pair.length ? (
            <View style={s.pairRow}>
              {pair.map((st) => <RingTile key={st.key} st={st} s={s} t={tokens} />)}
            </View>
          ) : null}

          {v.chips.map((c) => (
            <View key={c.key} style={s.chip} accessible accessibilityLabel={c.a11y}>
              <Text style={s.chipHead}>
                {c.dir === 'up' ? '▲ ' : c.dir === 'down' ? '▼ ' : ''}{c.head ?? c.label} <Text style={s.chipBig}>{c.big ?? c.value}</Text>
              </Text>
              {c.tail ? <Text style={s.chipTail}>{c.tail}</Text> : null}
            </View>
          ))}

          <View style={s.bottom}>
            {v.rank ? <Text style={s.rankLine} accessible accessibilityLabel={v.rank.a11y}>{rankLine(v.rank.rank, v.rank.total)}</Text> : null}
            <Text style={s.foot}>{v.foot}</Text>
          </View>
        </Animated.View>
      )}
    </View>
  );
}

function MoveTile({ st, s, t }: { st: VisualStat; s: ReturnType<typeof styles>; t: ThemeTokens }) {
  const color = toneOf(st, t);
  return (
    <View style={[s.moveTile, { backgroundColor: tint(color, '1F'), borderColor: tint(color, '40') }]} accessible accessibilityLabel={st.a11y}>
      <Text style={s.moveHead}>{st.higherIsBetter ? '▲' : '▼'}  {st.head ?? st.label}</Text>
      <Text style={[s.moveBig, { color }]}>{st.big ?? st.valueText ?? `${st.value} of 100`}</Text>
      {st.tail ? <Text style={s.moveTail}>{st.tail}</Text> : null}
      {st.accuracy ? (
        <View style={[s.rightRow, { borderTopColor: tint(color, '40') }]}>
          <Ring value={st.accuracy.cameTrue} size={44} stroke={5} color={color} track={t.secondarySurface} textColor={t.textPrimary} />
          <Text style={s.rightText}>{accuracyLine(st.accuracy.cameTrue)}</Text>
        </View>
      ) : null}
    </View>
  );
}

function RingTile({ st, s, t }: { st: VisualStat; s: ReturnType<typeof styles>; t: ThemeTokens }) {
  const color = toneOf(st, t);
  return (
    <View style={s.ringTile} accessible accessibilityLabel={st.a11y}>
      <Ring value={st.value} size={60} stroke={6} color={color} track={t.canvas} textColor={t.textPrimary}
        tick={st.avg} tickColor={t.textSecondary} />
      <Text style={s.ringHead}>{st.head ?? st.label}</Text>
      <Text style={s.ringTail}>{st.big ?? `${st.value} of 100`} {st.tail ?? ''}</Text>
    </View>
  );
}

function styles(t: ThemeTokens) {
  return StyleSheet.create({
    card: { padding: 16, borderRadius: 20, backgroundColor: t.elevatedSurface, gap: 14, marginBottom: 16 },
    headRow: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', gap: 8 },
    title: { fontSize: 17, fontWeight: '700', color: t.textPrimary, flexShrink: 1 },
    badge: { paddingHorizontal: 8, paddingVertical: 3, borderRadius: 999, backgroundColor: t.secondarySurface },
    badgeText: { fontSize: 10, fontWeight: '700', letterSpacing: 0.6, color: t.accent },
    empty: { fontSize: 13, color: t.textSecondary },
    placeholder: { height: 420, opacity: 0.6 },
    period: { fontSize: 13, fontWeight: '600', color: t.textSecondary, marginTop: -6 },
    body: { gap: 12 },
    moveTile: { padding: 14, borderRadius: 16, borderWidth: 1, gap: 2 },
    moveHead: { fontSize: 15, fontWeight: '600', color: t.textPrimary },
    moveBig: { fontSize: 38, fontWeight: '800', fontVariant: ['tabular-nums'], letterSpacing: -0.5 },
    moveTail: { fontSize: 15, color: t.textPrimary },
    rightRow: { flexDirection: 'row', alignItems: 'center', gap: 12, marginTop: 10, paddingTop: 10, borderTopWidth: 1 },
    rightText: { flex: 1, fontSize: 16, fontWeight: '700', color: t.textPrimary },
    pairRow: { flexDirection: 'row', gap: 10 },
    ringTile: { flex: 1, alignItems: 'center', gap: 6, paddingVertical: 14, paddingHorizontal: 10, borderRadius: 16, backgroundColor: t.secondarySurface },
    ringHead: { fontSize: 14, fontWeight: '600', color: t.textPrimary, textAlign: 'center' },
    ringTail: { fontSize: 12, color: t.textSecondary, textAlign: 'center', fontVariant: ['tabular-nums'] },
    chip: { flexDirection: 'row', flexWrap: 'wrap', alignItems: 'baseline', justifyContent: 'space-between', columnGap: 8, rowGap: 2, padding: 12, borderRadius: 14, backgroundColor: t.secondarySurface },
    chipHead: { fontSize: 14, color: t.textPrimary },
    chipBig: { fontSize: 17, fontWeight: '700', color: t.textPrimary, fontVariant: ['tabular-nums'] },
    chipTail: { fontSize: 12, color: t.textSecondary },
    bottom: { gap: 4, marginTop: 2 },
    rankLine: { fontSize: 12, color: t.textSecondary },
    foot: { fontSize: 11, color: t.textTertiary },
  });
}
