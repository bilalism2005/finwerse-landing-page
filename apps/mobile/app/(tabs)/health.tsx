import { useEffect, useMemo, useState } from 'react';
import Animated, { ReduceMotion, useAnimatedProps, useSharedValue, withTiming } from 'react-native-reanimated';
import { EASE_OUT } from '../../components/ui/PressableScale';
import { SegmentedControl } from '../../components/ui/SegmentedControl';
import { AnimatedBar } from '../../components/ui/AnimatedBar';
import { Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import Svg, { Path } from 'react-native-svg';
import { useRouter } from 'expo-router';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useHealthStore, StockHealthInfo, SectorInfo } from '@/src/store/healthStore';
import { HoldingPeriod } from '@/src/store/portfolioStore';
import { usePortfolioStore } from '@/src/store/portfolioStore';
import { AddHoldingModal } from '@/components/portfolio/AddHoldingModal';
import { PERIOD_NAME, PERIOD_RANGE, periodSegments, periodWithRange } from '@/src/home/homeCopy';
import { healthQuestion } from '@/src/chat/prefill';
import { useResolvedMode, useThemeTokens } from '@/src/store/themeStore';
import type { ThemeTokens } from '@/src/theme/tokens';
import { getBand, getBandColor, getBadgeBackground, getBadgeBorder, badgeInset, Band } from '@/src/theme/score-band';
import { IconSymbol } from '@/components/ui/IconSymbol';

// -100..100 -> 0-100% normalization, same formula as Home's signal-strength bar
// and Stock Detail's pillar bars (spec/ui.md).
function normalizedPercent(score: number): number {
  return Math.max(0, Math.min(100, (score + 100) / 2));
}

// --- Semi-circle gauge geometry ---
const GAUGE_RADIUS = 90;
const GAUGE_STROKE = 16;
const GAUGE_WIDTH = GAUGE_RADIUS * 2 + GAUGE_STROKE;
const GAUGE_HEIGHT = GAUGE_RADIUS + GAUGE_STROKE;
const GAUGE_CX = GAUGE_WIDTH / 2;
const GAUGE_CY = GAUGE_RADIUS + GAUGE_STROKE / 2;

function polarToCartesian(cx: number, cy: number, r: number, angleDeg: number) {
  const angleRad = (angleDeg * Math.PI) / 180;
  return { x: cx + r * Math.cos(angleRad), y: cy - r * Math.sin(angleRad) };
}

// Draws an arc from startAngle to endAngle (standard math degrees, 180 = left, 90 = top, 0 = right).
function describeArc(cx: number, cy: number, r: number, startAngle: number, endAngle: number) {
  const start = polarToCartesian(cx, cy, r, startAngle);
  const end = polarToCartesian(cx, cy, r, endAngle);
  const sweep = startAngle - endAngle;
  const largeArcFlag = sweep > 180 ? 1 : 0;
  return `M ${start.x} ${start.y} A ${r} ${r} 0 ${largeArcFlag} 1 ${end.x} ${end.y}`;
}

const GAUGE_TRACK_PATH = describeArc(GAUGE_CX, GAUGE_CY, GAUGE_RADIUS, 180, 0);

// Owner 2026-12-24: the app-wide band words.
const BAND_WORD: Record<Band, string> = { green: 'Strong', amber: 'Okayish', red: 'Weak' };

const EVIDENCE_ROWS: { key: 'technical_score' | 'safety_score' | 'sentiment_score'; label: string }[] = [
  { key: 'technical_score', label: 'Price trend' },        // owner 2026-12-24: plain names, same as the stock screen
  { key: 'safety_score', label: 'Company finances' },
  { key: 'sentiment_score', label: 'News mood' },
];

// Categorical sector-identity palette — exempt from the single-accent-color/theme-role
// system (spec/ui.md), used only to distinguish diversification-bar segments from each other.
// Colour system 2026-12-24: the dataviz skill's validated categorical order (blue, orange, aqua, yellow, magenta,
// green, violet, red), stepped per theme, replacing the old neon gradient hues. Fixed order, never re-coloured by rank.
const SECTOR_COLORS_DARK = ['#338ced', '#e76624', '#00a888', '#d28e05', '#e24d8b', '#0aac23', '#9887ef', '#eb6263'];
const SECTOR_COLORS_LIGHT = ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17', '#6a4ce2', '#ec4647'];

// The gauge's coloured arc draws itself in on first load and glides to the new value on a timeframe change
// (UI pass 2026-12-22): the full track path with a dash offset, animated on the UI thread; 600 ms ease-out the first
// time (a rare, once-per-visit moment), 300 ms after; off under Reduce Motion.
const AnimatedPath = Animated.createAnimatedComponent(Path);
const ARC_LEN = Math.PI * GAUGE_RADIUS;
function GaugeFill({ fraction, color }: { fraction: number; color: string }) {
  const f = useSharedValue(0);
  const seen = useSharedValue(0);
  useEffect(() => {
    f.set(withTiming(fraction, { duration: seen.get() ? 300 : 600, easing: EASE_OUT, reduceMotion: ReduceMotion.System }));
    seen.set(1);
  }, [fraction, f, seen]);
  const props = useAnimatedProps(() => ({ strokeDashoffset: ARC_LEN * (1 - f.get()) }));
  return (
    <AnimatedPath
      d={GAUGE_TRACK_PATH}
      stroke={color}
      strokeWidth={GAUGE_STROKE}
      strokeLinecap="round"
      fill="none"
      strokeDasharray={[ARC_LEN, ARC_LEN]}
      animatedProps={props}
    />
  );
}

export default function HealthScreen() {
  const router = useRouter();
  const {
    healthData, fetchHealth, error, clearBottleneckReport, generateBottleneckReport,
    bottleneckReport, bottleneckLoading, bottleneckError,
  } = useHealthStore();
  const addHolding = usePortfolioStore((s) => s.addHolding);
  const [addOpen, setAddOpen] = useState(false);
  const [timeframe, setTimeframe] = useState<HoldingPeriod>('medium');
  const tokens = useThemeTokens();
  const mode = useResolvedMode();
  const styles = useMemo(() => createStyles(tokens), [tokens]);
  const BAND_COLOR: Record<Band, string> = {
    green: getBandColor(tokens, 'green'),
    amber: getBandColor(tokens, 'amber'),
    red: getBandColor(tokens, 'red'),
  };

  useEffect(() => {
    fetchHealth(timeframe);
    clearBottleneckReport();   // the report was for the old period
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [timeframe]);

  // H1: add a stock from the empty state without leaving Health; reload the health data after a successful add.
  // AddHoldingModal closes itself only on success (it shows its own error otherwise).
  const submitHolding = async (data: Parameters<typeof addHolding>[0]) => {
    await addHolding(data);
    const err = usePortfolioStore.getState().error;
    if (err) throw new Error(err);
    await fetchHealth(timeframe);
  };

  // H4: "Ask AI about this" fills the question in Ask AI, never sends it (ask-ai-chatbot.md K2).
  const askAboutReport = () => {
    router.navigate({ pathname: '/(tabs)/chat', params: { ask: healthQuestion(periodWithRange(timeframe)) } });
  };

  const renderHorizontalBar = (sectors: SectorInfo[]) => (
    <View style={styles.barContainer}>
      {sectors.map((sec, i) => (
        <View
          key={`${sec.sector}-${i}`}
          style={[styles.barSegment, { flex: sec.weight, backgroundColor: (mode === 'dark' ? SECTOR_COLORS_DARK : SECTOR_COLORS_LIGHT)[i % SECTOR_COLORS_DARK.length] }]}
        />
      ))}
    </View>
  );

  const renderHolding = (item: StockHealthInfo, isLast: boolean) => {
    const band = item.overall_score !== null ? getBand(item.overall_score) : null;
    return (
      <View key={item.stock_symbol} style={[styles.holdingRow, !isLast && styles.rowDivider]}>
        <View style={styles.holdingHeaderRow}>
          <Text style={styles.holdingSymbol}>{item.stock_symbol}</Text>
          <View style={[styles.scoreBadge, { backgroundColor: band ? getBadgeBackground(tokens, band, mode) : tokens.secondarySurface, ...(band ? getBadgeBorder(tokens, band, mode) : null), ...(band ? badgeInset(getBadgeBorder(tokens, band, mode), 12, 4) : null) }]}>
            <Text style={[styles.scoreBadgeText, { color: band ? BAND_COLOR[band] : tokens.textTertiary }]}>
              {item.overall_score !== null ? Math.round(item.overall_score) : 'Not available'}
            </Text>
          </View>
        </View>
        <Text style={styles.holdingMeta}>
          {(item.weight * 100).toFixed(1)}% of portfolio  ·  Price trend {item.technical_score ?? '—'}  ·  Finances{' '}
          {item.safety_score ?? '—'}
        </Text>
      </View>
    );
  };

  const header = (
    <View style={styles.headerRow}>
      <Text style={styles.screenTitle}>Portfolio Health</Text>
    </View>
  );

  const timeframeControl = (
    <>
      <SegmentedControl
        options={periodSegments()}
        value={timeframe}
        onChange={setTimeframe}
        tokens={tokens}
        style={styles.segmentedControl}
      />
      {/* H3: the one period used for every holding, said out loud */}
      <Text style={styles.periodNote} maxFontSizeMultiplier={1.6}>
        Scores here use {PERIOD_NAME[timeframe]} ({PERIOD_RANGE[timeframe]}) for every holding. Your own holding periods are
        not used.
      </Text>
    </>
  );

  // Loading (initial fetch, nothing cached yet), and the momentary state before the first
  // fetch resolves, share one skeleton treatment (design audit, 2026-08-27: these two
  // previously rendered differently -- a skeleton here, a plain spinner+text below -- for
  // what's functionally the same "no data yet" condition, styled two ways by timing alone).
  if (!healthData && !error) {
    return (
      <SafeAreaView style={styles.safeArea} edges={['top']}>
      <ScrollView style={styles.container} contentContainerStyle={styles.content}>
        {header}
        {timeframeControl}
        <View style={styles.gaugeSkeletonWrap}>
          <View style={styles.gaugeSkeletonCircle} />
          <Text style={styles.loadingText}>Analyzing your portfolio…</Text>
        </View>
        <View style={styles.evidenceSection}>
          {[0, 1, 2].map((i) => (
            <View key={i} style={[styles.evidenceRow, i !== 2 && styles.rowDivider]}>
              <View style={styles.evidenceTopRow}>
                <View style={styles.skeletonLabel} />
                <View style={styles.skeletonValue} />
              </View>
            </View>
          ))}
        </View>
      </ScrollView>
      </SafeAreaView>
    );
  }

  // Error — fixes the raw-error-string rendering gap with human copy + tap-to-retry.
  if (error) {
    return (
      <SafeAreaView style={styles.safeArea} edges={['top']}>
      <ScrollView style={styles.container} contentContainerStyle={styles.content}>
        {header}
        {timeframeControl}
        <Pressable style={styles.errorBox} onPress={() => fetchHealth(timeframe)}>
          <Text style={styles.errorText}>Couldn't load your portfolio health. Please try again.</Text>
          <Text style={styles.retryText}>Tap to Retry</Text>
        </Pressable>
      </ScrollView>
      </SafeAreaView>
    );
  }

  // Unreachable given the checks above (healthData is only null when the first check's
  // skeleton already returned), but needed for TS to narrow healthData to non-null below.
  if (!healthData) return null;

  // Empty portfolio — GET /portfolio/health returns an all-zero response, not an error
  // (spec/capabilities/portfolio-health.md). Render an explanatory state instead of a
  // confusing 0/100 gauge with empty evidence rows.
  if (healthData.holdings.length === 0) {
    return (
      <SafeAreaView style={styles.safeArea} edges={['top']}>
      <ScrollView style={styles.container} contentContainerStyle={styles.content}>
        {header}
        {timeframeControl}
        <View style={styles.emptyStateBox}>
          <IconSymbol name="chart.line.uptrend.xyaxis" size={32} color={tokens.textTertiary} />
          <Text style={styles.emptyStateTitle}>You haven't added any holdings yet</Text>
          <Text style={styles.emptyStateSubtitle}>
            Add a stock to see how strong your portfolio is and how spread out it is.
          </Text>
          <Pressable
            onPress={() => setAddOpen(true)}
            style={({ pressed }) => [styles.addFirstBtn, pressed && styles.bottleneckBtnPressed]}
            accessibilityRole="button"
            accessibilityLabel="Add your first stock"
          >
            <IconSymbol name="plus" size={18} color={tokens.onAccent} />
            <Text style={styles.bottleneckBtnText} maxFontSizeMultiplier={1.6}>Add your first stock</Text>
          </Pressable>
        </View>
      </ScrollView>
      <AddHoldingModal visible={addOpen} onClose={() => setAddOpen(false)} tokens={tokens} onSubmit={submitHolding} />
      </SafeAreaView>
    );
  }

  const overallBand = getBand(healthData.overall_score);
  const gaugeFraction = normalizedPercent(healthData.overall_score) / 100;
  const divBand = getBand(healthData.diversification_score);
  const hasSectors = healthData.sectors.length > 0;

  return (
    <SafeAreaView style={styles.safeArea} edges={['top']}>
    <ScrollView style={styles.container} contentContainerStyle={styles.content}>
      {header}
      {timeframeControl}

      {/* Layout pass 2026-12-24: the score, its two halves and its three parts sit in one card, like the stock screen */}
      <View style={styles.scoreCard}>
      {/* Score hero — semi-circle gauge, arc fill proportional to (score + 100) / 2 */}
      <View style={styles.gaugeWrap}>
        <Svg width={GAUGE_WIDTH} height={GAUGE_HEIGHT}>
          <Path d={GAUGE_TRACK_PATH} stroke={tokens.secondarySurface} strokeWidth={GAUGE_STROKE} strokeLinecap="round" fill="none" />
          {gaugeFraction > 0 && <GaugeFill fraction={gaugeFraction} color={BAND_COLOR[overallBand]} />}
        </Svg>
        <View style={styles.gaugeNumeralOverlay}>
          <View style={styles.gaugeScoreRow}>
            <Text style={[styles.gaugeScore, { color: BAND_COLOR[overallBand] }]}>
              {Math.round(healthData.overall_score)}
            </Text>
          </View>
        </View>
      </View>
      <Text style={styles.gaugeScale}>scale −100 to 100</Text>

      <View style={styles.splitScoresRow}>
        <View style={styles.splitBox}>
          <Text style={styles.splitLabel}>Helping</Text>
          <Text style={[styles.splitVal, { color: tokens.positive }]}>{Math.round(healthData.green_score)}</Text>
        </View>
        <View style={styles.splitBox}>
          <Text style={styles.splitLabel}>Holding back</Text>
          <Text style={[styles.splitVal, { color: tokens.negative }]}>{Math.round(healthData.red_score)}</Text>
        </View>
      </View>

      {/* Evidence rows — Technical, Safety, Sentiment */}
      <View style={styles.evidenceSection}>
        {EVIDENCE_ROWS.map((row, index) => {
          const value = healthData[row.key];
          const na = value === null;
          const band = na ? null : getBand(value as number);
          const isLast = index === EVIDENCE_ROWS.length - 1;
          return (
            <View key={row.key} style={[styles.evidenceRow, !isLast && styles.rowDivider]}>
              <View style={styles.evidenceTopRow}>
                <Text style={styles.evidenceLabel}>{row.label}</Text>
                <Text style={[styles.evidenceValue, { color: na ? tokens.textSecondary : BAND_COLOR[band as Band] }]}>
                  {na ? (row.key === 'sentiment_score' ? 'No recent news' : 'Not available') : `${BAND_WORD[band as Band]} ${Math.round(value as number)}`}
                </Text>
              </View>
              {!na && (
                <View style={styles.evidenceBarTrack}>
                  <AnimatedBar
                    percent={normalizedPercent(value as number)}
                    fillStyle={[styles.evidenceBarFill, { backgroundColor: BAND_COLOR[band as Band] }]}
                  />
                </View>
              )}
            </View>
          );
        })}
      </View>
      </View>

      {/* Diversification */}
      <View style={styles.section}>
        <View style={styles.sectionHeaderRow}>
          <Text style={styles.sectionTitle}>Diversification</Text>
          {hasSectors && (
            <Text style={[styles.sectionMetaScore, { color: BAND_COLOR[divBand] }]}>
              {Math.round(healthData.diversification_score)} / 100
            </Text>
          )}
        </View>

        {/* Sector fix 2026-12-24: holdings with no sector are left out by the API; with none known, show only the sentence */}
        {hasSectors && (
        <View style={styles.chartBox}>
          <Text style={styles.chartLabel}>Your mix</Text>
          {renderHorizontalBar(healthData.sectors)}

          <Text style={[styles.chartLabel, { marginTop: 16 }]}>Even mix (10 sectors)</Text>
          {renderHorizontalBar(Array(10).fill({ weight: 0.1, sector: 'Ideal' }))}
        </View>
        )}

        <Text style={styles.sentence}>{healthData.sector_summary_sentence}</Text>
      </View>

      {/* "What's holding your portfolio back" (H2, H4): the report is shown here, nothing is sent to Ask AI */}
      <View style={styles.section}>
        <Pressable
          style={({ pressed }) => [styles.bottleneckBtn, pressed && styles.bottleneckBtnPressed, bottleneckLoading && { opacity: 0.6 }]}
          onPress={() => { void generateBottleneckReport(timeframe); }}
          disabled={bottleneckLoading}
          accessibilityRole="button"
          accessibilityLabel="What's holding your portfolio back"
          accessibilityState={{ disabled: bottleneckLoading, busy: bottleneckLoading }}
        >
          <IconSymbol name="sparkles" size={20} color={tokens.onAccent} />
          <Text style={styles.bottleneckBtnText} maxFontSizeMultiplier={1.6}>What's holding your portfolio back</Text>
        </Pressable>

        {bottleneckLoading || bottleneckReport || bottleneckError ? (
          <View style={styles.reportCard}>
            <Text style={styles.reportTitle} accessibilityRole="header" maxFontSizeMultiplier={1.6}>
              What's holding your portfolio back · {periodWithRange(timeframe)}
            </Text>
            {bottleneckLoading ? (
              <Text style={styles.reportMuted} accessibilityLiveRegion="polite" maxFontSizeMultiplier={1.6}>Reading your portfolio…</Text>
            ) : bottleneckError ? (
              <View accessibilityLiveRegion="polite">
                <Text style={styles.errorText} maxFontSizeMultiplier={1.6}>{bottleneckError}</Text>
                <Pressable
                  onPress={() => { void generateBottleneckReport(timeframe); }}
                  style={styles.textLink}
                  accessibilityRole="button"
                  accessibilityLabel="Try again"
                  hitSlop={8}
                >
                  <Text style={styles.retryText} maxFontSizeMultiplier={1.6}>Try again</Text>
                </Pressable>
              </View>
            ) : (
              <>
                <Text style={styles.reportText} maxFontSizeMultiplier={1.6}>{bottleneckReport}</Text>
                <Text style={styles.reportFooter} maxFontSizeMultiplier={1.6}>
                  Not advice. This describes your scores; it does not tell you what to do.
                </Text>
                <Pressable
                  onPress={askAboutReport}
                  style={styles.textLink}
                  accessibilityRole="link"
                  accessibilityLabel="Ask AI about this"
                  accessibilityHint="Opens Ask AI with a question about your portfolio filled in"
                  hitSlop={8}
                >
                  <Text style={styles.linkText} maxFontSizeMultiplier={1.6}>Ask AI about this</Text>
                </Pressable>
              </>
            )}
          </View>
        ) : null}
      </View>

      {/* Holdings Impact */}
      <View style={styles.section}>
        <Text style={styles.sectionTitle}>Each holding's effect</Text>
        <View style={styles.holdingsCard}>
          {healthData.holdings.map((item, index) => renderHolding(item, index === healthData.holdings.length - 1))}
        </View>
      </View>
    </ScrollView>
    </SafeAreaView>
  );
}

function createStyles(tokens: ThemeTokens) {
  return StyleSheet.create({
    safeArea: {
      flex: 1,
      backgroundColor: tokens.canvas,
    },
    container: {
      flex: 1,
      backgroundColor: tokens.canvas,
    },
    content: {
      padding: 20,
      paddingBottom: 60,
    },

    headerRow: {
      marginBottom: 20,
    },
    screenTitle: {
      fontSize: 30,
      fontWeight: '700',
      color: tokens.textPrimary,
    },

    segmentedControl: {
      flexDirection: 'row',
      backgroundColor: tokens.elevatedSurface,
      borderRadius: 12,
      padding: 4,
      marginBottom: 8,
    },
    periodNote: {
      fontSize: 13,
      lineHeight: 18,
      color: tokens.textSecondary,
      marginBottom: 24,
    },
    segment: {
      flex: 1,
      paddingVertical: 12,
      alignItems: 'center',
      borderRadius: 10,
      backgroundColor: 'transparent',
    },
    segmentSelected: {
      backgroundColor: tokens.accent,
    },
    segmentPressed: {
      opacity: 0.7,
    },
    segmentText: {
      color: tokens.textSecondary,
      fontSize: 13,
      fontWeight: '600',
    },
    segmentTextSelected: {
      color: tokens.onAccent,
    },

    loadingText: {
      color: tokens.textSecondary,
      marginTop: 12,
      fontSize: 13,
      textAlign: 'center',
    },
    errorBox: {
      padding: 20,
      backgroundColor: tokens.elevatedSurface,
      borderRadius: 16,
      alignItems: 'center',
      marginBottom: 24,
    },
    errorText: {
      color: tokens.negative,
      fontSize: 15,
      marginBottom: 8,
      textAlign: 'center',
    },
    retryText: {
      color: tokens.accent,
      fontSize: 15,
      fontWeight: '600',
    },

    emptyStateBox: {
      alignItems: 'center',
      paddingVertical: 60,
      paddingHorizontal: 20,
      gap: 12,
    },
    emptyStateTitle: {
      fontSize: 17,
      fontWeight: '600',
      color: tokens.textPrimary,
      textAlign: 'center',
    },
    emptyStateSubtitle: {
      fontSize: 15,
      color: tokens.textSecondary,
      textAlign: 'center',
      lineHeight: 20,
    },

    gaugeSkeletonWrap: {
      alignItems: 'center',
      marginBottom: 24,
    },
    gaugeSkeletonCircle: {
      width: GAUGE_WIDTH,
      height: GAUGE_HEIGHT,
      backgroundColor: tokens.elevatedSurface,
      borderTopLeftRadius: GAUGE_WIDTH / 2,
      borderTopRightRadius: GAUGE_WIDTH / 2,
      marginBottom: 12,
    },
    skeletonLabel: {
      width: 80,
      height: 14,
      borderRadius: 4,
      backgroundColor: tokens.elevatedSurface,
    },
    skeletonValue: {
      width: 40,
      height: 14,
      borderRadius: 4,
      backgroundColor: tokens.elevatedSurface,
    },

    scoreCard: {
      backgroundColor: tokens.elevatedSurface,
      borderRadius: 16,
      padding: 16,
      paddingBottom: 4,
      marginBottom: 24,
    },
    gaugeScale: {
      fontSize: 13,
      color: tokens.textSecondary,
      textAlign: 'center',
      marginTop: 2,
    },
    gaugeWrap: {
      width: GAUGE_WIDTH,
      height: GAUGE_HEIGHT,
      alignSelf: 'center',
      position: 'relative',
      marginBottom: 16,
    },
    gaugeNumeralOverlay: {
      position: 'absolute',
      left: 0,
      right: 0,
      bottom: 2,
      alignItems: 'center',
    },
    gaugeScoreRow: {
      flexDirection: 'row',
      alignItems: 'flex-end',
    },
    gaugeScore: {
      fontSize: 48,
      fontWeight: '700',
      fontVariant: ['tabular-nums'],
    },
    gaugeScoreSuffix: {
      fontSize: 13,
      color: tokens.textTertiary,
      marginBottom: 8,
    },

    splitScoresRow: {
      flexDirection: 'row',
      gap: 24,
      justifyContent: 'center',
      marginBottom: 24,
    },
    splitBox: {
      alignItems: 'center',
    },
    splitLabel: {
      fontSize: 12,
      color: tokens.textSecondary,
      marginBottom: 4,
    },
    splitVal: {
      fontSize: 22,
      fontWeight: '700',
      fontVariant: ['tabular-nums'],
    },

    evidenceSection: {
      marginBottom: 8,
    },
    evidenceRow: {
      paddingVertical: 16,
    },
    rowDivider: {
      borderBottomWidth: 1,
      borderBottomColor: tokens.dividerStrong,   // inside the score card (2026-12-24)
    },
    evidenceTopRow: {
      flexDirection: 'row',
      justifyContent: 'space-between',
      alignItems: 'center',
    },
    evidenceLabel: {
      fontSize: 15,
      fontWeight: '600',
      color: tokens.textPrimary,
    },
    evidenceValue: {
      fontSize: 17,
      fontWeight: '700',
      fontVariant: ['tabular-nums'],
    },
    evidenceBarTrack: {
      height: 3,
      borderRadius: 2,
      backgroundColor: tokens.canvas,            // visible on the score card (2026-12-24)
      overflow: 'hidden',
      marginTop: 12,
    },
    evidenceBarFill: {
      height: 3,
      borderRadius: 2,
    },

    section: {
      marginBottom: 24,
    },
    sectionHeaderRow: {
      flexDirection: 'row',
      justifyContent: 'space-between',
      alignItems: 'center',
      marginBottom: 12,
    },
    sectionTitle: {
      fontSize: 19,
      fontWeight: '700',
      color: tokens.textPrimary,
    },
    sectionMetaScore: {
      fontSize: 16,
      fontWeight: '700',
      fontVariant: ['tabular-nums'],
    },

    chartBox: {
      padding: 16,
      backgroundColor: tokens.elevatedSurface,
      borderRadius: 16,
      marginBottom: 12,
    },
    chartLabel: {
      fontSize: 12,
      color: tokens.textTertiary,
      marginBottom: 8,
    },
    barContainer: {
      height: 24,
      flexDirection: 'row',
      borderRadius: 12,
      overflow: 'hidden',
      backgroundColor: tokens.dividerSubtle,
    },
    barSegment: {
      height: '100%',
    },
    sentence: {
      fontSize: 15,
      color: tokens.textSecondary,
      lineHeight: 21,
    },

    bottleneckBtn: {
      flexDirection: 'row',
      alignItems: 'center',
      justifyContent: 'center',
      gap: 8,
      backgroundColor: tokens.accent,
      paddingVertical: 16,
      borderRadius: 12,
    },
    bottleneckBtnPressed: {
      opacity: 0.85,
    },
    bottleneckBtnText: {
      color: tokens.onAccent,
      fontWeight: '700',
      fontSize: 15,
    },
    addFirstBtn: {
      flexDirection: 'row',
      alignItems: 'center',
      justifyContent: 'center',
      gap: 8,
      minHeight: 44,
      backgroundColor: tokens.accent,
      paddingVertical: 12,
      paddingHorizontal: 20,
      borderRadius: 12,
      marginTop: 8,
    },
    reportCard: {
      backgroundColor: tokens.elevatedSurface,
      borderRadius: 16,
      padding: 16,
      marginTop: 12,
      gap: 10,
    },
    reportTitle: {
      fontSize: 16,
      fontWeight: '700',
      color: tokens.textPrimary,
    },
    reportMuted: {
      fontSize: 15,
      color: tokens.textSecondary,
    },
    reportText: {
      fontSize: 15,
      lineHeight: 22,
      color: tokens.textPrimary,
    },
    reportFooter: {
      fontSize: 13,
      lineHeight: 18,
      color: tokens.textTertiary,
    },
    textLink: {
      minHeight: 44,
      justifyContent: 'center',
      alignSelf: 'flex-start',
    },
    linkText: {
      color: tokens.accent,
      fontSize: 15,
      fontWeight: '600',
      textDecorationLine: 'underline',
    },

    holdingsCard: {
      backgroundColor: tokens.elevatedSurface,
      borderRadius: 16,
      paddingHorizontal: 16,
    },
    holdingRow: {
      paddingVertical: 16,
    },
    holdingHeaderRow: {
      flexDirection: 'row',
      justifyContent: 'space-between',
      alignItems: 'center',
      marginBottom: 8,
    },
    holdingSymbol: {
      fontSize: 15,
      fontWeight: '600',
      color: tokens.textPrimary,
    },
    scoreBadge: {
      paddingHorizontal: 12,
      paddingVertical: 4,
      borderRadius: 100,
    },
    scoreBadgeText: {
      fontSize: 12,
      fontWeight: '700',
    },
    holdingMeta: {
      fontSize: 13,
      color: tokens.textSecondary,
    },
  });
}
