// The new probability scores on the stock screen (spec/capabilities/probability-scores.md rules 62 and 65), first on the
// stock screen with its own Short / Medium / Long tabs (owner 2026-12-24). Short plain words for a total beginner (owner
// 2026-12-24): the period once under the tabs, "Beat most stocks / 58 of 100 times / others 50". Rings show the same numbers. The day's rank is one small line at the end. Every element keeps its full
// plain-language sentence as its accessibility label (platform rule 4). Words and data come from src/probability/lines.ts.
// Rule 72 (owner 2027-01-02): every period with move numbers shows BOTH tiles, rise first, as price levels, in neutral
// colours (neither side is good or bad), and a "Check the live price" button that makes one request per tap.
import { useEffect, useMemo, useRef, useState } from 'react';
import { AccessibilityInfo, Platform, Pressable, StyleSheet, Text, useWindowDimensions, View } from 'react-native';
import { useAuth } from '@finwerse/shared';
import Animated, { FadeIn, ReduceMotion } from 'react-native-reanimated';
import { getLivePrice, getStockProbability, LivePriceError } from '../../src/api/stockService';
import { useCached } from '../../src/cache/cache';
import { probabilityKey, PROBABILITY_MAX_AGE } from '../../src/stock/warm';
import {
  CARD_TITLE, LIVE_BUTTON, LIVE_STALE, PAST_ACCURACY, liveDistance, liveErrorText, liveNowLine, moveLinesFor, rankLine, visualFor,
} from '../../src/probability/lines';
import type { LivePrice, MoveLines, MoveSide, VisualStat } from '../../src/probability/lines';
import { formatAsOf } from '../../src/chat/format';
import type { ThemeTokens } from '../../src/theme/tokens';
import type { Timeframe } from '../../src/store';
import { Ring } from '../ui/Ring';
import { SegmentedControl } from '../ui/SegmentedControl';
import { CARD, CARD_GAP, SPACE, TILE } from '../../src/theme/layout';

const TABS: { value: Timeframe; label: string }[] = [
  // Owner 2026-12-24: the tabs say how long, not Short / Medium / Long (same three buckets, platform rule 3)
  { value: 'short', label: '2 weeks' }, { value: 'medium', label: '1.5 months' }, { value: 'long', label: '6 months' },
];

// At the largest text sizes the two move tiles stack, rise above fall (spec/ui.md); also on very narrow screens.
const STACK_FONT_SCALE = 1.3;
const STACK_WIDTH = 340;

/** Good / bad / neutral colour of a stat, against the average stock. */
function toneOf(st: VisualStat, t: ThemeTokens): string {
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
  const { session } = useAuth();
  const { fontScale, width } = useWindowDimensions();
  const live = useLivePrice(symbol);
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
  const moves = row ? moveLinesFor(row, q.data) : null;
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
          {moves ? <MoveLinesBlock m={moves} stack={fontScale >= STACK_FONT_SCALE || width < STACK_WIDTH} s={s} t={tokens} /> : null}
          {moves && session ? <LivePriceRow live={live} levels={moves.levels} s={s} t={tokens} /> : null}
          {!moves && move ? <MoveTile st={move} s={s} t={tokens} /> : null}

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
      <Text style={[s.baseLine, hide]}>From 0 (close on 1 Jan 2027)</Text>
      <View style={s.moveRow}>
        {[0, 1].map((i) => (
          <View key={i} style={[s.tile, s.sideTile]}>
            <Text style={[s.sideLabel, hide]}>Rose to</Text>
            <View style={[block, { backgroundColor: t.canvas, alignSelf: 'stretch' }]}><Text style={[s.sideBig, hide]}>0</Text></View>
            <Text style={[s.sideChange, hide]}>+0 · +0%</Text>
            <View style={s.accRow}>
              <View style={{ width: 28, height: 28, borderRadius: 14, borderWidth: 4, borderColor: t.canvas }} />
              <View><Text style={[s.accLabel, hide]}>Past accuracy</Text><Text style={[s.accValue, hide]}>0 in 100</Text></View>
            </View>
          </View>
        ))}
      </View>
      <Text style={[s.shared, hide]}>In 60 of 100 similar past cases the price reached at least this level at some point. Both can happen.</Text>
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
  // Older rows without move numbers (rule 70 touch rows, rule 69 went up / went down). Balanced (layout-review 3): the
  // number on the left, its accuracy ring on the right, both centred on one row.
  const color = toneOf(st, t);
  return (
    <View style={[s.tile, s.moveTile, { backgroundColor: tint(color, '1F'), borderColor: tint(color, '40') }]} accessible accessibilityLabel={st.a11y}>
      <View style={s.moveLeft}>
        <Text style={s.moveHead}>{st.head ?? st.label}</Text>
        <Text style={[s.moveBig, { color }]}>{st.big ?? `${st.value} of 100`}</Text>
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

/** Rule 72: the period's base line, the two twin tiles and the shared line, read by a screen reader as one sentence. */
function MoveLinesBlock({ m, stack, s, t }: { m: MoveLines; stack: boolean; s: ReturnType<typeof styles>; t: ThemeTokens }) {
  return (
    <View style={s.moveBlock} accessible accessibilityLabel={m.a11y}>
      {m.baseLine ? <Text style={s.baseLine} maxFontSizeMultiplier={1.6}>{m.baseLine}</Text> : null}
      <View style={stack ? s.moveStack : s.moveRow}>
        <MoveSideTile side={m.rise} s={s} t={t} />
        <MoveSideTile side={m.fall} s={s} t={t} />
      </View>
      <Text style={s.shared} maxFontSizeMultiplier={1.6}>{m.shared}</Text>
    </View>
  );
}

function MoveSideTile({ side, s, t }: { side: MoveSide; s: ReturnType<typeof styles>; t: ThemeTokens }) {
  // One left edge (layout-review 2): the ▲ / ▼ sits in its own fixed-width box, so the words and the numbers under them
  // keep the tile's inner edge. Same neutral colours on both tiles; the ring is the accent, never green / red.
  const [glyph, ...words] = side.label.split(' ');
  return (
    <View style={[s.tile, s.sideTile]}>
      <View style={s.sideLabelRow}>
        <Text style={[s.sideLabel, s.glyph]} maxFontSizeMultiplier={1.6}>{glyph}</Text>
        <Text style={s.sideLabel} maxFontSizeMultiplier={1.6}>{words.join(' ')}</Text>
      </View>
      <Text style={s.sideBig} numberOfLines={1} adjustsFontSizeToFit minimumFontScale={0.5} maxFontSizeMultiplier={1.5}>{side.big}</Text>
      {side.change ? <Text style={s.sideChange} maxFontSizeMultiplier={1.6}>{side.change}</Text> : null}
      {side.cameTrue != null ? (
        <View style={s.accRow}>
          <Ring value={side.cameTrue} size={28} stroke={4} color={t.accent} track={t.dividerStrong} textColor={t.textSecondary} hideValue />
          <View style={{ flexShrink: 1 }}>
            <Text style={s.accLabel} maxFontSizeMultiplier={1.6}>{PAST_ACCURACY}</Text>
            <Text style={s.accValue} maxFontSizeMultiplier={1.6}>{side.accuracy}</Text>
          </View>
        </View>
      ) : null}
    </View>
  );
}

// Android reads the polite live region under the button; iOS needs an explicit announcement (once per result, not on a tab change).
const announce = (lines: (string | null)[]) => {
  if (Platform.OS === 'ios') AccessibilityInfo.announceForAccessibility(lines.filter(Boolean).join('. '));
};

const liveSecondLine = (live: LivePrice, levels: MoveLines['levels']) => {
  const d = liveDistance(live.price, levels);
  return d.stale ? LIVE_STALE : d.text;
};

type LiveState =
  | { kind: 'idle' } | { kind: 'busy'; last: LivePrice | null } | { kind: 'done'; live: LivePrice } | { kind: 'error'; text: string };

/** The live price for the open stock page only: kept in memory, never in the phone cache, gone when the page closes. One
 *  request per tap and none while one is running (rule 72e); never fetched on its own. */
function useLivePrice(symbol: string) {
  const [state, setState] = useState<LiveState>({ kind: 'idle' });
  const inFlight = useRef(false);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => { setState({ kind: 'idle' }); }, [symbol]);
  const check = async (levels: MoveLines['levels']) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setState((prev) => ({ kind: 'busy', last: prev.kind === 'done' ? prev.live : prev.kind === 'busy' ? prev.last : null }));
    try {
      const live = await getLivePrice(symbol);
      if (!alive.current) return;
      setState({ kind: 'done', live });
      announce([liveNowLine(live), liveSecondLine(live, levels)]);
    } catch (e) {
      if (!alive.current) return;
      const text = liveErrorText(e instanceof LivePriceError ? e.status : null);
      setState({ kind: 'error', text });
      announce([text]);
    } finally {
      inFlight.current = false;
    }
  };
  return { state, check };
}

function LivePriceRow({ live, levels, s, t }: {
  live: ReturnType<typeof useLivePrice>; levels: MoveLines['levels']; s: ReturnType<typeof styles>; t: ThemeTokens;
}) {
  const { state, check } = live;
  const busy = state.kind === 'busy';
  // The last result stays on screen while a new check runs.
  const shown = state.kind === 'done' ? state.live : state.kind === 'busy' ? state.last : null;
  // Line 2 is worked out again for the open tab's levels, without a new request, when the tab changes.
  const now = shown ? liveNowLine(shown) : null;
  const second = shown ? liveSecondLine(shown, levels) : null;
  const message = state.kind === 'error' ? state.text : null;
  const label = busy ? LIVE_BUTTON.busy : state.kind === 'idle' ? LIVE_BUTTON.idle : LIVE_BUTTON.again;
  return (
    <View style={s.live}>
      <Pressable
        accessibilityRole="button"
        accessibilityState={{ disabled: busy, busy }}
        disabled={busy}
        onPress={() => void check(levels)}
        style={({ pressed }) => [s.liveButton, pressed && { opacity: 0.6 }]}
      >
        <Text style={[s.liveButtonText, busy && { color: t.textSecondary }]} maxFontSizeMultiplier={1.6}>{label}</Text>
      </Pressable>
      <View accessibilityLiveRegion="polite" style={s.liveLines}>
        {now ? <Text style={s.liveNow} maxFontSizeMultiplier={1.6}>{now}</Text> : null}
        {second ? <Text style={s.liveDist} maxFontSizeMultiplier={1.6}>{second}</Text> : null}
        {message ? <Text style={s.liveDist} maxFontSizeMultiplier={1.6}>{message}</Text> : null}
      </View>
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
    moveBlock: { gap: SPACE.sm },
    baseLine: { fontSize: 13, lineHeight: 18, color: t.textSecondary, fontVariant: ['tabular-nums'] },
    moveRow: { flexDirection: 'row', gap: SPACE.sm },
    moveStack: { gap: SPACE.sm },
    sideTile: { flex: 1, gap: SPACE.xs, backgroundColor: t.secondarySurface },
    sideLabelRow: { flexDirection: 'row', alignItems: 'center' },
    glyph: { width: 16, color: t.textSecondary },
    sideLabel: { fontSize: 14, lineHeight: 19, fontWeight: '600', color: t.textPrimary },
    sideBig: { fontSize: 28, lineHeight: 34, fontWeight: '800', color: t.textPrimary, fontVariant: ['tabular-nums'] },
    sideChange: { fontSize: 13, lineHeight: 18, color: t.textSecondary, fontVariant: ['tabular-nums'] },
    accRow: { flexDirection: 'row', alignItems: 'center', gap: SPACE.sm, marginTop: SPACE.xs },
    accLabel: { fontSize: 12, lineHeight: 16, color: t.textSecondary },
    accValue: { fontSize: 13, lineHeight: 18, fontWeight: '600', color: t.textPrimary, fontVariant: ['tabular-nums'] },
    shared: { fontSize: 13, lineHeight: 18, color: t.textSecondary },
    live: { gap: SPACE.xs },
    liveButton: { minHeight: 44, justifyContent: 'center', alignSelf: 'flex-start' },
    liveButtonText: { fontSize: 15, lineHeight: 20, fontWeight: '600', color: t.accent },
    liveLines: { gap: SPACE.xs },
    liveNow: { fontSize: 15, lineHeight: 20, fontWeight: '600', color: t.textPrimary, fontVariant: ['tabular-nums'] },
    liveDist: { fontSize: 13, lineHeight: 18, color: t.textSecondary, fontVariant: ['tabular-nums'] },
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
