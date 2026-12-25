// The new probability scores on the stock screen (spec/capabilities/probability-scores.md rules 62 and 65), first on the
// stock screen with its own Short / Medium / Long tabs (owner 2026-12-24). Short plain words for a total beginner (owner
// 2026-12-24): the period once under the tabs, "Went up 3.1% or more", "Accuracy 58%", "Beat most stocks / 58 of 100 times
// / others 50". Rings show the same numbers. The day's rank is one small line at the end. Every element keeps its full
// plain-language sentence as its accessibility label (platform rule 4). Words and data come from src/probability/lines.ts.
import { useMemo, useState } from 'react';
import { StyleSheet, Text, View } from 'react-native';
import Animated, { FadeIn, ReduceMotion } from 'react-native-reanimated';
import { getStockProbability } from '../../src/api/stockService';
import { useCached } from '../../src/cache/cache';
import { probabilityKey, PROBABILITY_MAX_AGE } from '../../src/stock/warm';
import { CARD_TITLE, rankLine, visualFor } from '../../src/probability/lines';
import type { VisualStat } from '../../src/probability/lines';
import { formatAsOf } from '../../src/chat/format';
import type { ThemeTokens } from '../../src/theme/tokens';
import type { Timeframe } from '../../src/store';
import { Ring } from '../ui/Ring';
import { SegmentedControl } from '../ui/SegmentedControl';
import { CARD, CARD_GAP, TILE } from '../../src/theme/layout';

const TABS: { value: Timeframe; label: string }[] = [
  // Owner 2026-12-24: the tabs say how long, not Short / Medium / Long (same three buckets, platform rule 3)
  { value: 'short', label: '2 weeks' }, { value: 'medium', label: '1.5 months' }, { value: 'long', label: '6 months' },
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
  // Shown at once from the saved copy; the rows change once a day, so a copy under 10 minutes old is used as it is (owner
  // 2026-12-24: the card loaded after the rest of the screen). Home starts this request when a finger touches the stock.
  const q = useCached(probabilityKey(symbol), () => getStockProbability(symbol), PROBABILITY_MAX_AGE);
  const s = useMemo(() => styles(tokens), [tokens]);
  // A stock with no rows at all shows no card.
  if (!q.data && !q.loading) return null;
  if (q.data && !q.data.timeframes.length) return null;
  // The title and tabs are drawn from the first frame, and while the first copy loads the body is a placeholder of the same
  // shape and size (owner 2026-12-24: the card grew when it loaded and the tab turned blue late).
  const header = (
    <>
      <View style={s.badge}><Text style={s.badgeText}>NEW</Text></View>
      <Text style={s.title} accessibilityRole="header" maxFontSizeMultiplier={1.6}>{CARD_TITLE}</Text>
      <SegmentedControl options={TABS} value={timeframe} onChange={setTimeframe} tokens={tokens} style={{ backgroundColor: tokens.secondarySurface }} />
    </>
  );
  if (!q.data) return <View style={s.card}>{header}<CardSkeleton s={s} t={tokens} /></View>;
  const row = q.data.timeframes.find((t) => t.timeframe === timeframe);
  const v = row ? visualFor(row, q.data.score_date ? formatAsOf(q.data.score_date) : null) : null;
  const move = v?.stats.find((st) => st.key !== 'most' && st.key !== 'nifty');
  const pair = v?.stats.filter((st) => st.key === 'most' || st.key === 'nifty') ?? [];

  // Alignment pass (owner 2026-12-24): one left edge for everything in the card (no ▲/▼ glyph indenting a line, no
  // centred tiles), equal padding (14) in every tile, the ring tiles' labels given two lines each so their numbers line
  // up, and the NEW pill above the title so the title has the full width.
  return (
    <View style={s.card}>
      {header}

      {!v ? <Text style={s.empty}>No numbers for this period yet.</Text> : (
        <Animated.View key={timeframe} entering={FadeIn.duration(150).reduceMotion(ReduceMotion.System)} style={s.body}>
          {move ? <MoveTile st={move} s={s} t={tokens} /> : null}
          {move?.caption ? <Text style={s.rankLine}>{move.caption}</Text> : null}

          {pair.length ? (
            <View style={s.pairRow}>
              {pair.map((st) => <RingTile key={st.key} st={st} s={s} t={tokens} />)}
            </View>
          ) : null}

          {v.chips.map((c) => (
            <View key={c.key} style={s.chip} accessible accessibilityLabel={c.a11y}>
              <View style={{ flexShrink: 1 }}>
                <Text style={s.chipHead}>{c.head ?? c.label}</Text>
                <Text style={s.chipBig}>{c.big ?? c.value}</Text>
              </View>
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

/** The body's loading shape, built from the real tiles' styles and line heights so the card keeps its size when the numbers
 *  arrive. Text in it is invisible (it only sets the height); the blocks are quiet surface colour, no animation. */
function CardSkeleton({ s, t }: { s: ReturnType<typeof styles>; t: ThemeTokens }) {
  const hide = { color: 'transparent' } as const;
  const block = { backgroundColor: t.secondarySurface, borderRadius: 6 } as const;
  return (
    <View style={s.body} accessible accessibilityRole="progressbar" accessibilityLabel="Loading what happened before">
      <View style={[s.tile, s.moveTile, { backgroundColor: t.secondarySurface, borderColor: t.secondarySurface }]}>
        <View style={s.moveLeft}>
          <Text style={[s.moveHead, hide]}>Went up</Text>
          <View style={[block, { backgroundColor: t.canvas, width: 120 }]}><Text style={[s.moveBig, hide]}>0%</Text></View>
          <Text style={[s.moveTail, hide]}>or more</Text>
        </View>
        <View style={s.moveRight}>
          <View style={{ width: 48, height: 48, borderRadius: 24, borderWidth: 5, borderColor: t.canvas }} />
          <Text style={[s.moveRightLabel, hide]}>Accuracy</Text>
        </View>
      </View>
      <View style={s.pairRow}>
        {[0, 1].map((i) => (
          <View key={i} style={[s.tile, s.ringTile]}>
            <View style={{ width: 56, height: 56, borderRadius: 28, borderWidth: 6, borderColor: t.canvas }} />
            <View style={s.ringHeadBox}><Text style={[s.ringHead, hide]}>Beat most stocks</Text></View>
            <Text style={[s.ringTail, hide]}>times out of 100</Text>
          </View>
        ))}
      </View>
      <View style={s.chip}>
        <View style={{ flexShrink: 1 }}>
          <Text style={[s.chipHead, hide]}>If it fell: usually</Text>
          <Text style={[s.chipBig, hide]}>0%</Text>
        </View>
      </View>
      <View style={s.bottom}>
        <Text style={[s.rankLine, hide]}>Rank 120 of 2,014 today</Text>
        <Text style={[s.foot, hide]}>Test version · Not advice · 24 Dec 2026</Text>
      </View>
    </View>
  );
}

function MoveTile({ st, s, t }: { st: VisualStat; s: ReturnType<typeof styles>; t: ThemeTokens }) {
  // Balanced (layout-review 3): the move on the left, its accuracy ring on the right, both centred on one row.
  const color = toneOf(st, t);
  const up = st.higherIsBetter;
  return (
    <View style={[s.tile, s.moveTile, { backgroundColor: tint(color, '1F'), borderColor: tint(color, '40') }]} accessible accessibilityLabel={st.a11y}>
      <View style={s.moveLeft}>
        <Text style={s.moveHead}>{st.valueText ? (up ? 'Went up' : 'Went down') : (st.head ?? st.label)}</Text>
        <Text style={[s.moveBig, { color }]}>{st.big ?? st.valueText ?? `${st.value} of 100`}</Text>
        {st.valueText ? <Text style={s.moveTail}>or more</Text> : null}
      </View>
      {st.accuracy ? (
        <View style={s.moveRight}>
          {/* owner 2026-12-24: the number once, in the ring ("58%"); the word under it */}
          {/* owner 2026-12-24: the move is the main number, accuracy second (smaller ring, quieter label) */}
          <Ring value={st.accuracy.cameTrue} size={48} stroke={5} color={color} track={t.secondarySurface} textColor={t.textSecondary} suffix="%" />
          <Text style={s.moveRightLabel}>Accuracy</Text>
        </View>
      ) : null}
    </View>
  );
}

function RingTile({ st, s, t }: { st: VisualStat; s: ReturnType<typeof styles>; t: ThemeTokens }) {
  // Twin tiles (layout-review 3): all centred, the label given two lines in both tiles so the numbers line up.
  const color = toneOf(st, t);
  return (
    <View style={[s.tile, s.ringTile]} accessible accessibilityLabel={st.a11y}>
      {/* owner 2026-12-24: the number once (in the ring), no "others" line and no average tick */}
      <Ring value={st.value} size={56} stroke={6} color={color} track={t.canvas} textColor={t.textPrimary} />
      <View style={s.ringHeadBox}><Text style={s.ringHead}>{st.head ?? st.label}</Text></View>
      <Text style={s.ringTail}>{st.big ?? 'times out of 100'}</Text>
      {st.tail ? <Text style={s.ringTail}>{st.tail}</Text> : null}
    </View>
  );
}

function styles(t: ThemeTokens) {
  return StyleSheet.create({
    card: { padding: CARD.padding, borderRadius: CARD.radius, backgroundColor: t.elevatedSurface, gap: CARD.gap, marginBottom: CARD_GAP },
    badge: { alignSelf: 'flex-start', paddingHorizontal: 8, paddingVertical: 3, borderRadius: 999, backgroundColor: t.secondarySurface, marginBottom: -4 },
    badgeText: { fontSize: 10, fontWeight: '700', letterSpacing: 0.6, color: t.accent },
    title: { fontSize: 17, lineHeight: 22, fontWeight: '700', color: t.textPrimary },
    empty: { fontSize: 13, color: t.textSecondary },
    body: { gap: 10 },
    tile: { padding: TILE.padding, borderRadius: TILE.radius },
    moveTile: { flexDirection: 'row', alignItems: 'center', gap: 12, borderWidth: 1, padding: 16 },
    moveLeft: { flex: 1, gap: 2 },
    moveRight: { alignItems: 'center', gap: 4, minWidth: 72 },
    moveRightLabel: { fontSize: 12, fontWeight: '500', color: t.textSecondary },
    moveHead: { fontSize: 15, lineHeight: 20, fontWeight: '600', color: t.textPrimary },
    moveBig: { fontSize: 40, lineHeight: 46, fontWeight: '800', fontVariant: ['tabular-nums'], letterSpacing: -0.5 },
    moveTail: { fontSize: 14, color: t.textSecondary },
    pairRow: { flexDirection: 'row', gap: 10 },
    ringTile: { flex: 1, alignItems: 'center', gap: 4, paddingVertical: 16, backgroundColor: t.secondarySurface },
    ringHeadBox: { minHeight: 38, justifyContent: 'center', marginTop: 8 },
    ringHead: { fontSize: 14, lineHeight: 19, fontWeight: '600', color: t.textPrimary, textAlign: 'center' },
    ringTail: { fontSize: 13, lineHeight: 18, color: t.textSecondary, fontVariant: ['tabular-nums'], textAlign: 'center' },
    chip: { flexDirection: 'row', alignItems: 'flex-end', justifyContent: 'space-between', gap: 12, padding: TILE.padding + 4, borderRadius: TILE.radius, backgroundColor: t.secondarySurface },
    chipHead: { fontSize: 14, lineHeight: 19, color: t.textPrimary },
    chipBig: { fontSize: 20, lineHeight: 26, fontWeight: '700', color: t.textPrimary, fontVariant: ['tabular-nums'] },
    chipTail: { fontSize: 13, lineHeight: 18, color: t.textSecondary, marginBottom: 4 },
    bottom: { gap: 4, marginTop: 2 },
    rankLine: { fontSize: 12, color: t.textSecondary },
    foot: { fontSize: 11, color: t.textTertiary },
  });
}
