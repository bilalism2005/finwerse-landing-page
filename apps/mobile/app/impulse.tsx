import { useEffect, useMemo, useRef, useState } from 'react';
import { PressableScale } from '../components/ui/PressableScale';
import {
  AccessibilityInfo,
  View,
  Text,
  StyleSheet,
  ScrollView,
  ActivityIndicator,
  TextInput,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useAnalyzerStore, CustomTradeInput, ImpulseTrade } from '../src/store/analyzerStore';
import { IconSymbol } from '../components/ui/IconSymbol';
import { formatAmount, formatPrice, plural } from '../src/format/money';
import { useResolvedMode, useThemeTokens } from '../src/store/themeStore';
import type { ThemeTokens } from '../src/theme/tokens';
import { withAlphaHex as withAlpha } from '../src/theme/color';
import { useReduceMotion } from '../src/components/chat/useReduceMotion';
import {
  CHECK_BUTTON, EMPTY_RESULT, HOW_IT_WORKS, HOW_IT_WORKS_LABEL, IMPULSE_SUBTITLE, RULE_DATES, SUMMARY_LABEL,
  TRADE_COST_LABEL, YOUR_DATES, bucketLine, localISO, renameNote, tradeDateProblems, weekdayOnOrBefore, zeroCostSentence,
} from '../src/impulse/impulseCopy';

interface EditableTrade {
  id: string;
  stock_symbol: string;
  buy_price: string;
  buy_date: string;
  sell_price: string;
  sell_date: string;
  quantity: string;
}

type DateField = 'buy_date' | 'sell_date';
type FieldErrors = Record<string, Partial<Record<DateField, string>>>;

// Older API code returns the buy-right + sell-right case without `actual`/`counterfactual` (impulse-analyzer.md
// correction 2026-12-27; rule I2 closes it server-side). Guard rendering so such a trade never crashes the list.
function hasTimingComparison(trade: ImpulseTrade): trade is ImpulseTrade & Required<Pick<ImpulseTrade, 'actual' | 'counterfactual'>> {
  return !!trade?.actual && !!trade?.counterfactual;
}

// Rupees: the app-wide formatter (src/format/money.ts). Costs and profits are whole rupees, prices keep paise.

const SKELETON_TRADE_ROWS = [0, 1, 2];

export default function ImpulseScreen() {
  const tokens = useThemeTokens();
  const mode = useResolvedMode();
  const styles = useMemo(() => createStyles(tokens, mode), [tokens, mode]);
  const { impulseTrades, totalCost, isLoading, error, fieldError, fetchAnalyzerData, analyzeCustomTrades } = useAnalyzerStore();
  const [activeTab, setActiveTab] = useState<'custom' | 'portfolio'>('custom');
  const [formError, setFormError] = useState<string | null>(null);
  const [dateErrors, setDateErrors] = useState<FieldErrors>({});
  const [howOpen, setHowOpen] = useState(false);
  const reduceMotion = useReduceMotion();
  const scrollRef = useRef<ScrollView>(null);
  const summaryY = useRef<number | null>(null);
  const pendingScroll = useRef(false);

  // Defaults on weekdays (rule I6 rejects weekends): the last weekday before today, and a week before that.
  const todayStr = localISO();
  const defaultSell = weekdayOnOrBefore(todayStr, 1);
  const defaultBuy = weekdayOnOrBefore(defaultSell, 7);

  const [tradeRows, setTradeRows] = useState<EditableTrade[]>([
    {
      id: '1',
      stock_symbol: 'ZOMATO',
      buy_price: '240',
      buy_date: defaultBuy,
      sell_price: '210',
      sell_date: defaultSell,
      quantity: '100',
    },
  ]);

  useEffect(() => {
    fetchAnalyzerData();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // A 422 from the server names one trade's date field: show its message under that field (rule I1).
  useEffect(() => {
    if (!fieldError) return;
    const row = tradeRows[fieldError.trade - 1];
    if (row) setDateErrors({ [row.id]: { [fieldError.field]: fieldError.message } });
    else setFormError(fieldError.message);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fieldError]);

  const addTradeRow = () => {
    setTradeRows((prev) => [
      ...prev,
      {
        id: String(Date.now()),
        stock_symbol: '',
        buy_price: '',
        buy_date: defaultBuy,
        sell_price: '',
        sell_date: defaultSell,
        quantity: '50',
      },
    ]);
  };

  const removeTradeRow = (id: string) => {
    if (tradeRows.length === 1) {
      setFormError('You need at least one trade to check.');
      return;
    }
    setTradeRows((prev) => prev.filter((r) => r.id !== id));
    setDateErrors((prev) => { const next = { ...prev }; delete next[id]; return next; });
  };

  const updateTradeField = (id: string, field: keyof EditableTrade, val: string) => {
    setTradeRows((prev) =>
      prev.map((r) => {
        if (r.id === id) {
          return { ...r, [field]: field === 'stock_symbol' ? val.toUpperCase() : val };
        }
        return r;
      })
    );
    if (field === 'buy_date' || field === 'sell_date') {
      setDateErrors((prev) => (prev[id] ? { ...prev, [id]: {} } : prev));
    }
  };

  // Scroll so the summary card's top is at the top of the view, then tell a screen reader (spec/ui.md Impulse fixes).
  const scrollToResult = () => {
    if (summaryY.current === null) { pendingScroll.current = true; return; }
    pendingScroll.current = false;
    scrollRef.current?.scrollTo({ y: Math.max(0, summaryY.current), animated: !reduceMotion });
    const { totalCost: cost } = useAnalyzerStore.getState();
    AccessibilityInfo.announceForAccessibility(`Results ready. ${SUMMARY_LABEL}: ${formatAmount(Math.abs(cost))}.`);
  };

  const handleScanImpulse = async () => {
    setFormError(null);
    const formattedTrades: CustomTradeInput[] = [];
    const problems: FieldErrors = {};
    const today = localISO();

    for (let i = 0; i < tradeRows.length; i++) {
      const row = tradeRows[i];
      const n = i + 1;
      if (!row.stock_symbol.trim()) {
        setFormError(`Please enter a stock symbol for trade ${n}.`);
        return;
      }
      const buyPrice = parseFloat(row.buy_price);
      const sellPrice = parseFloat(row.sell_price);
      const qty = parseInt(row.quantity, 10);

      if (isNaN(buyPrice) || buyPrice <= 0) {
        setFormError(`Please enter a purchase price above 0 for trade ${n}.`);
        return;
      }
      if (isNaN(sellPrice) || sellPrice <= 0) {
        setFormError(`Please enter a sale price above 0 for trade ${n}.`);
        return;
      }
      if (isNaN(qty) || qty <= 0) {
        setFormError(`Please enter a quantity above 0 for trade ${n}.`);
        return;
      }
      const p = tradeDateProblems(row.buy_date, row.sell_date, today);
      if (p.buy_date || p.sell_date) problems[row.id] = p;

      formattedTrades.push({
        stock_symbol: row.stock_symbol.trim().toUpperCase(),
        buy_price: buyPrice,
        buy_date: row.buy_date.trim(),
        sell_price: sellPrice,
        sell_date: row.sell_date.trim(),
        quantity: qty,
        intended_holding_period: 'short',
      });
    }

    setDateErrors(problems);
    if (Object.keys(problems).length > 0) {
      setFormError('Please fix the dates marked below.');
      return;
    }

    const ok = await analyzeCustomTrades(formattedTrades);
    if (ok) {
      // Wait a frame so the result card has laid out before scrolling.
      requestAnimationFrame(() => scrollToResult());
    }
  };

  const handleRetry = () => {
    if (activeTab === 'portfolio') {
      fetchAnalyzerData();
    } else {
      handleScanImpulse();
    }
  };

  const errorCopy =
    activeTab === 'portfolio'
      ? "Couldn't load your sold trades. Please try again."
      : error || "Couldn't check these trades. Please try again.";

  const showFullAreaLoading = isLoading && activeTab === 'portfolio';
  const showError = !showFullAreaLoading && !!error;

  const renderDateInput = (row: EditableTrade, field: DateField, label: string) => {
    const problem = dateErrors[row.id]?.[field];
    return (
      <View style={[styles.inputGroup, { flex: 1 }]}>
        <Text style={styles.inputLabel}>{label}</Text>
        <TextInput
          style={[styles.textInput, problem ? { borderColor: tokens.negative } : null]}
          placeholder="2025-01-10"
          placeholderTextColor={tokens.textTertiary}
          value={row[field]}
          onChangeText={(val) => updateTradeField(row.id, field, val)}
          keyboardType="numbers-and-punctuation"
          autoCorrect={false}
          maxLength={10}
          accessibilityLabel={problem ? `${label}. ${problem}` : `${label}, in the form 2025-01-10`}
        />
        {problem ? (
          <Text maxFontSizeMultiplier={1.6} style={styles.fieldError} accessibilityLiveRegion="polite">{problem}</Text>
        ) : null}
      </View>
    );
  };

  return (
    <SafeAreaView style={styles.container} edges={['top']}>
      <View style={styles.header}>
        <Text style={styles.headerTitle}>Impulse Analyzer</Text>
        <Text style={styles.headerSubtitle}>{IMPULSE_SUBTITLE}</Text>
        {/* Rule I3: the rule, said once, opened in place */}
        <PressableScale
          pressedStyle={{ opacity: 0.7 }}
          style={styles.howRow}
          onPress={() => setHowOpen((v) => !v)}
          accessibilityRole="button"
          accessibilityLabel={HOW_IT_WORKS_LABEL}
          accessibilityState={{ expanded: howOpen }}
        >
          <Text maxFontSizeMultiplier={1.6} style={styles.howLabel}>{HOW_IT_WORKS_LABEL}</Text>
          <IconSymbol name={howOpen ? 'chevron.down' : 'chevron.right'} size={16} color={tokens.accent} />
        </PressableScale>
        {howOpen ? <Text maxFontSizeMultiplier={1.6} style={styles.howText}>{HOW_IT_WORKS}</Text> : null}
      </View>

      {/* Mode Switcher */}
      <View style={styles.segmentedControl}>
        <PressableScale pressedStyle={{ opacity: 0.85 }}
          style={[styles.segment, activeTab === 'custom' && styles.segmentSelected]}
          onPress={() => setActiveTab('custom')}
          accessibilityRole="tab"
          accessibilityState={{ selected: activeTab === 'custom' }}
        >
          <Text style={[styles.segmentText, activeTab === 'custom' && styles.segmentTextSelected]}>
            Add Custom Trades
          </Text>
        </PressableScale>
        <PressableScale pressedStyle={{ opacity: 0.85 }}
          style={[styles.segment, activeTab === 'portfolio' && styles.segmentSelected]}
          onPress={() => {
            setActiveTab('portfolio');
            fetchAnalyzerData();
          }}
          accessibilityRole="tab"
          accessibilityState={{ selected: activeTab === 'portfolio' }}
        >
          <Text style={[styles.segmentText, activeTab === 'portfolio' && styles.segmentTextSelected]}>
            Portfolio Sold Trades
          </Text>
        </PressableScale>
      </View>

      <ScrollView ref={scrollRef} contentContainerStyle={styles.scrollContent} keyboardShouldPersistTaps="handled">
        {/* Custom Trade Input Section */}
        {activeTab === 'custom' && (
          <View style={styles.formSection}>
            <View style={styles.formHeader}>
              <Text style={styles.formSectionTitle}>Your trades</Text>
              <PressableScale pressedStyle={{ opacity: 0.85 }} style={styles.addBtn} onPress={addTradeRow}
                accessibilityRole="button" accessibilityLabel="Add a trade">
                <IconSymbol name="plus.circle.fill" size={18} color={tokens.accent} />
                <Text style={styles.addBtnText}>Add Trade</Text>
              </PressableScale>
            </View>

            {formError && <Text style={styles.formError} accessibilityLiveRegion="polite">{formError}</Text>}

            {tradeRows.map((row, idx) => (
              <View key={row.id} style={styles.tradeInputCard}>
                <View style={styles.rowHeader}>
                  <Text style={styles.rowNumber}>Trade {idx + 1}</Text>
                  {tradeRows.length > 1 && (
                    <PressableScale pressedStyle={{ opacity: 0.85 }}
                      onPress={() => removeTradeRow(row.id)}
                      hitSlop={{ top: 12, bottom: 12, left: 12, right: 12 }}
                      accessibilityRole="button"
                      accessibilityLabel={`Remove trade ${idx + 1}`}
                    >
                      <IconSymbol name="trash" size={18} color={tokens.negative} />
                    </PressableScale>
                  )}
                </View>

                {/* Stock Symbol & Quantity */}
                <View style={styles.inputRow}>
                  <View style={[styles.inputGroup, { flex: 1.5 }]}>
                    <Text style={styles.inputLabel}>Symbol (e.g. INFY)</Text>
                    <TextInput
                      style={styles.textInput}
                      placeholder="ZOMATO"
                      placeholderTextColor={tokens.textTertiary}
                      value={row.stock_symbol}
                      onChangeText={(val) => updateTradeField(row.id, 'stock_symbol', val)}
                      autoCapitalize="characters"
                      accessibilityLabel="Symbol"
                    />
                  </View>
                  <View style={[styles.inputGroup, { flex: 1 }]}>
                    <Text style={styles.inputLabel}>Qty</Text>
                    <TextInput
                      style={styles.textInput}
                      placeholder="100"
                      placeholderTextColor={tokens.textTertiary}
                      value={row.quantity}
                      onChangeText={(val) => updateTradeField(row.id, 'quantity', val)}
                      keyboardType="numeric"
                      accessibilityLabel="Quantity"
                    />
                  </View>
                </View>

                {/* Purchase Price & Date */}
                <View style={styles.inputRow}>
                  <View style={[styles.inputGroup, { flex: 1 }]}>
                    <Text style={styles.inputLabel}>Purchase price (₹)</Text>
                    <TextInput
                      style={styles.textInput}
                      placeholder="240"
                      placeholderTextColor={tokens.textTertiary}
                      value={row.buy_price}
                      onChangeText={(val) => updateTradeField(row.id, 'buy_price', val)}
                      keyboardType="numeric"
                      accessibilityLabel="Purchase price in rupees"
                    />
                  </View>
                  {renderDateInput(row, 'buy_date', 'Purchase date')}
                </View>

                {/* Sale Price & Date */}
                <View style={styles.inputRow}>
                  <View style={[styles.inputGroup, { flex: 1 }]}>
                    <Text style={styles.inputLabel}>Sale price (₹)</Text>
                    <TextInput
                      style={styles.textInput}
                      placeholder="210"
                      placeholderTextColor={tokens.textTertiary}
                      value={row.sell_price}
                      onChangeText={(val) => updateTradeField(row.id, 'sell_price', val)}
                      keyboardType="numeric"
                      accessibilityLabel="Sale price in rupees"
                    />
                  </View>
                  {renderDateInput(row, 'sell_date', 'Sale date')}
                </View>
              </View>
            ))}

            <PressableScale pressedStyle={{ opacity: 0.85 }} style={styles.scanBtn} onPress={handleScanImpulse} disabled={isLoading}
              accessibilityRole="button" accessibilityLabel={CHECK_BUTTON} accessibilityState={{ disabled: isLoading, busy: isLoading }}>
              {isLoading ? (
                <ActivityIndicator color={tokens.onAccent} />
              ) : (
                <>
                  <IconSymbol name="bolt.fill" size={18} color={tokens.onAccent} />
                  <Text style={styles.scanBtnText}>{CHECK_BUTTON}</Text>
                </>
              )}
            </PressableScale>
          </View>
        )}

        {/* Results Section */}
        {showFullAreaLoading ? (
          <View style={styles.listContainer}>
            {SKELETON_TRADE_ROWS.map((i) => (
              <View key={i} style={styles.tradeCard}>
                <View style={styles.cardHeader}>
                  <View>
                    <View style={styles.skeletonSymbol} />
                    <View style={styles.skeletonQty} />
                  </View>
                  <View style={styles.skeletonCostBadge} />
                </View>
                <View style={styles.skeletonComparisonRow} />
              </View>
            ))}
          </View>
        ) : showError ? (
          <PressableScale pressedStyle={{ opacity: 0.85 }} style={styles.errorBox} onPress={handleRetry} accessibilityRole="button"
            accessibilityLabel={`${errorCopy} Tap to retry`}>
            <Text style={styles.errorText}>{errorCopy}</Text>
            <Text style={styles.retryText}>Tap to retry</Text>
          </PressableScale>
        ) : (
          <View
            style={styles.resultsSection}
            onLayout={(e) => {
              summaryY.current = e.nativeEvent.layout.y;
              if (pendingScroll.current) scrollToResult();
            }}
          >
            <View style={[styles.summaryCard, totalCost > 0 ? styles.summaryCardNegative : styles.summaryCardNeutral]}>
              <Text style={[styles.summaryLabel, totalCost > 0 ? styles.summaryLabelNegative : styles.summaryLabelNeutral]}>
                {SUMMARY_LABEL}
              </Text>
              <Text style={[styles.summaryValue, totalCost > 0 ? styles.summaryValueNegative : styles.summaryValueNeutral]}>
                {totalCost > 0 ? '-' : ''}{formatAmount(Math.abs(totalCost))}
              </Text>
              <Text style={styles.summaryCount}>
                {plural(impulseTrades.length, 'trade', 'trades')} checked
              </Text>
              <Text style={styles.summaryDesc}>
                What the same money would have made on the score rule dates, minus what your dates made.
              </Text>
            </View>

            {impulseTrades.length === 0 ? (
              <View style={styles.emptyState}>
                <IconSymbol name="checkmark.shield.fill" size={44} color={tokens.positive} />
                <Text style={styles.emptyTitle}>{EMPTY_RESULT}</Text>
                <Text style={styles.emptyText}>
                  {activeTab === 'custom'
                    ? `Enter your trades above and tap "${CHECK_BUTTON}".`
                    : 'None of your sold trades has a timing cost by the score rule.'}
                </Text>
              </View>
            ) : (
              <View style={styles.listContainer}>
                <Text style={styles.listTitle}>Each trade</Text>
                {impulseTrades.map((trade, i) => {
                  const comparisonAvailable = hasTimingComparison(trade);
                  const zeroNote = trade.rupee_cost > 0 ? null : zeroCostSentence(trade.zero_cost_reason);
                  const rename = renameNote(trade.input_symbol, trade.stock_symbol);
                  const bucket = bucketLine(trade.bucket);
                  return (
                    <View key={trade.id || String(i)} style={styles.tradeCard}>
                      <View style={styles.cardHeader}>
                        <View style={{ flexShrink: 1 }}>
                          <Text style={styles.symbol}>{trade.stock_symbol}</Text>
                          <Text style={styles.qtyText}>{plural(trade.quantity, 'share', 'shares')}</Text>
                        </View>
                        {zeroNote ? null : (
                          <View style={styles.costBadge}>
                            <Text style={styles.costBadgeLabel}>{TRADE_COST_LABEL}</Text>
                            <Text style={styles.rupeeCost}>
                              {trade.rupee_cost > 0 ? '-' : ''}{formatAmount(Math.abs(trade.rupee_cost))}
                            </Text>
                          </View>
                        )}
                      </View>
                      {rename ? <Text style={styles.tradeNote}>{rename}</Text> : null}
                      {bucket ? <Text style={styles.tradeNote}>{bucket}</Text> : null}
                      {zeroNote ? <Text style={styles.zeroNote}>{zeroNote}</Text> : null}

                      {comparisonAvailable ? (
                        <View style={styles.comparisonRow}>
                          <View style={styles.side}>
                            <Text style={styles.sideLabel}>{YOUR_DATES}</Text>
                            <Text style={styles.sideDate}>
                              {trade.actual.buy_date} → {trade.actual.sell_date}
                            </Text>
                            <Text style={styles.sidePrice}>
                              {formatPrice(trade.actual.buy_price)} → {formatPrice(trade.actual.sell_price)}
                            </Text>
                            <Text style={trade.actual.profit >= 0 ? styles.outcomeProfit : styles.outcomeLoss}>
                              {trade.actual.profit >= 0 ? '+' : '-'}
                              {formatAmount(Math.abs(trade.actual.profit))}
                            </Text>
                          </View>
                          <View style={styles.divider} />
                          <View style={styles.side}>
                            <Text style={[styles.sideLabel, { color: tokens.accent }]}>{RULE_DATES}</Text>
                            <Text style={styles.sideDate}>
                              {trade.counterfactual.buy_date} → {trade.counterfactual.sell_date}
                            </Text>
                            <Text style={styles.sidePrice}>
                              {formatPrice(trade.counterfactual.buy_price)} → {formatPrice(trade.counterfactual.sell_price)}
                            </Text>
                            <Text
                              style={trade.counterfactual.profit >= 0 ? styles.outcomeProfit : styles.outcomeLoss}
                            >
                              {trade.counterfactual.profit >= 0 ? '+' : '-'}
                              {formatAmount(Math.abs(trade.counterfactual.profit))}
                            </Text>
                          </View>
                        </View>
                      ) : zeroNote ? null : (
                        <View style={styles.noComparisonBox}>
                          <Text style={styles.noComparisonText}>
                            No date comparison for this trade.
                          </Text>
                        </View>
                      )}
                    </View>
                  );
                })}
              </View>
            )}
          </View>
        )}
      </ScrollView>
    </SafeAreaView>
  );
}


function createStyles(tokens: ThemeTokens, mode: 'dark' | 'light') {
  // Light theme: negative text on its own tint over canvas is ~3.8:1; use solid elevatedSurface + 0x4D border.
  const light = mode === 'light';
  return StyleSheet.create({
    container: { flex: 1, backgroundColor: tokens.canvas },
    header: { paddingHorizontal: 20, paddingTop: 12, paddingBottom: 10 },
    headerTitle: { fontSize: 30, fontWeight: '700', color: tokens.textPrimary },
    headerSubtitle: { fontSize: 13, color: tokens.textSecondary, marginTop: 4 },
    howRow: { flexDirection: 'row', alignItems: 'center', gap: 4, minHeight: 44, alignSelf: 'flex-start' },
    howLabel: { color: tokens.accent, fontSize: 14, fontWeight: '600' },
    howText: { color: tokens.textSecondary, fontSize: 14, lineHeight: 20, marginBottom: 4 },
    fieldError: { color: tokens.negative, fontSize: 12, lineHeight: 16, marginTop: 4 },
    tradeNote: { color: tokens.textSecondary, fontSize: 13, lineHeight: 18, marginTop: 4 },
    zeroNote: { color: tokens.textSecondary, fontSize: 14, lineHeight: 20, marginTop: 8 },
    segmentedControl: {
      flexDirection: 'row',
      backgroundColor: tokens.elevatedSurface,
      borderRadius: 12,
      padding: 4,
      marginHorizontal: 20,
      marginBottom: 12,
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
    segmentText: {
      color: tokens.textSecondary,
      fontSize: 13,
      fontWeight: '600',
    },
    segmentTextSelected: {
      color: tokens.onAccent,
    },
    scrollContent: { paddingHorizontal: 20, paddingBottom: 40 },
    formSection: { marginBottom: 20 },
    formHeader: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 },
    formSectionTitle: { fontSize: 18, fontWeight: '700', color: tokens.textPrimary },
    addBtn: {
      flexDirection: 'row',
      alignItems: 'center',
      gap: 8,
      backgroundColor: tokens.secondarySurface,
      paddingHorizontal: 12,
      paddingVertical: 8,
      borderRadius: 10,
    },
    addBtnText: { color: tokens.accent, fontSize: 13, fontWeight: '600' },
    tradeInputCard: {
      backgroundColor: tokens.elevatedSurface,
      borderRadius: 16,
      padding: 16,
      marginBottom: 12,
      borderWidth: 1,
      borderColor: tokens.dividerSubtle,
    },
    rowHeader: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 },
    rowNumber: { fontSize: 12, fontWeight: '600', color: tokens.accent, textTransform: 'uppercase', letterSpacing: 0.5 },
    inputRow: { flexDirection: 'row', gap: 12, marginBottom: 10 },
    inputGroup: { flex: 1 },
    inputLabel: { fontSize: 11, fontWeight: '600', color: tokens.textTertiary, marginBottom: 4, textTransform: 'uppercase' },
    textInput: {
      backgroundColor: tokens.secondarySurface,
      borderRadius: 10,
      paddingHorizontal: 12,
      paddingVertical: 12,
      fontSize: 15,
      color: tokens.textPrimary,
      borderWidth: 1,
      borderColor: tokens.dividerSubtle,
    },
    scanBtn: {
      backgroundColor: tokens.accent,
      flexDirection: 'row',
      alignItems: 'center',
      justifyContent: 'center',
      paddingVertical: 16,
      borderRadius: 12,
      gap: 8,
      marginTop: 4,
    },
    scanBtnText: { color: tokens.onAccent, fontSize: 15, fontWeight: '700' },
    resultsSection: { marginTop: 8 },
    summaryCard: {
      borderWidth: 1,
      padding: 20,
      borderRadius: 16,
      alignItems: 'center',
      marginBottom: 20,
    },
    summaryCardNegative: {
      backgroundColor: light ? tokens.elevatedSurface : withAlpha(tokens.negative, '22'),
      borderColor: withAlpha(tokens.negative, '4D'),
    },
    summaryCardNeutral: {
      backgroundColor: tokens.elevatedSurface,
      borderColor: tokens.dividerSubtle,
    },
    summaryLabel: { fontSize: 12, fontWeight: '600', textTransform: 'uppercase', letterSpacing: 1 },
    summaryLabelNegative: { color: tokens.negative },
    summaryLabelNeutral: { color: tokens.textSecondary },
    summaryValue: { fontSize: 46, fontWeight: '700', marginVertical: 8, fontVariant: ['tabular-nums'] },
    summaryValueNegative: { color: tokens.negative },
    summaryValueNeutral: { color: tokens.textPrimary },
    summaryCount: { color: tokens.textSecondary, fontSize: 13, fontWeight: '600', marginBottom: 4 },
    summaryDesc: { color: tokens.textTertiary, fontSize: 12, textAlign: 'center', lineHeight: 17 },
    emptyState: {
      alignItems: 'center',
      marginTop: 24,
      padding: 24,
      backgroundColor: tokens.elevatedSurface,
      borderRadius: 16,
      borderWidth: 1,
      borderColor: tokens.dividerSubtle,
    },
    emptyTitle: { color: tokens.textPrimary, fontSize: 16, fontWeight: '700', marginTop: 12 },
    emptyText: { marginTop: 8, fontSize: 13, color: tokens.textSecondary, textAlign: 'center', lineHeight: 18 },
    listContainer: { paddingBottom: 24 },
    listTitle: { fontSize: 18, fontWeight: '700', marginBottom: 12, color: tokens.textPrimary },
    tradeCard: {
      backgroundColor: tokens.elevatedSurface,
      borderRadius: 16,
      padding: 16,
      marginBottom: 12,
      borderWidth: 1,
      borderColor: tokens.dividerSubtle,
    },
    cardHeader: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 },
    symbol: { fontSize: 17, fontWeight: '700', color: tokens.textPrimary },
    qtyText: { fontSize: 12, color: tokens.textTertiary, marginTop: 2 },
    costBadge: { alignItems: 'flex-end' },
    costBadgeLabel: { fontSize: 10, color: tokens.textTertiary, textTransform: 'uppercase' },
    rupeeCost: { fontSize: 15, fontWeight: '700', color: tokens.negative, marginTop: 2 },
    comparisonRow: {
      flexDirection: 'row',
      // canvas, not secondarySurface: outcomeLoss is small negative text (dark theme allows it on canvas/elevated only)
      backgroundColor: tokens.canvas,
      borderRadius: 10,
      padding: 12,
      borderWidth: 1,
      borderColor: tokens.dividerSubtle,
    },
    side: { flex: 1, alignItems: 'center' },
    divider: { width: 1, backgroundColor: tokens.dividerStrong, marginHorizontal: 8 },
    sideLabel: { fontSize: 11, color: tokens.textTertiary, marginBottom: 4, textTransform: 'uppercase', fontWeight: '700' },
    sideDate: { fontSize: 11, color: tokens.textTertiary, marginBottom: 2 },
    sidePrice: { fontSize: 12, color: tokens.textSecondary, marginBottom: 4 },
    outcomeLoss: { fontSize: 15, fontWeight: '700', color: tokens.negative },
    outcomeProfit: { fontSize: 15, fontWeight: '700', color: tokens.positive },
    noComparisonBox: {
      backgroundColor: tokens.canvas,
      borderRadius: 10,
      padding: 12,
      borderWidth: 1,
      borderColor: tokens.dividerSubtle,
    },
    noComparisonText: { fontSize: 13, color: tokens.textTertiary, textAlign: 'center' },
    skeletonSymbol: { width: 70, height: 17, borderRadius: 4, backgroundColor: tokens.secondarySurface },
    skeletonQty: { width: 50, height: 12, borderRadius: 4, backgroundColor: tokens.secondarySurface, marginTop: 6 },
    skeletonCostBadge: { width: 80, height: 30, borderRadius: 6, backgroundColor: tokens.secondarySurface },
    skeletonComparisonRow: { height: 90, borderRadius: 10, backgroundColor: tokens.secondarySurface },
    formError: {
      backgroundColor: light ? tokens.elevatedSurface : withAlpha(tokens.negative, '22'),
      borderWidth: light ? 1 : 0,
      borderColor: tokens.negative + '4D',
      color: tokens.negative,
      padding: light ? 11 : 12, // border adds 1px in light
      borderRadius: 8,
      marginBottom: 12,
      fontSize: 13,
    },
    errorBox: {
      padding: 20,
      backgroundColor: tokens.elevatedSurface,
      borderRadius: 16,
      alignItems: 'center',
      marginVertical: 12,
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
  });
}
