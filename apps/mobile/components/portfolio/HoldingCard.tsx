import React from 'react';
import { StyleSheet, Text, View } from 'react-native';
import type { PortfolioHolding } from '@/src/store/portfolioStore';
import type { ThemeTokens } from '@/src/theme/tokens';
import { useThemeStore } from '@/src/store/themeStore';
import { badgeInset, getBadgeBackground, getBadgeBorder } from '@/src/theme/score-band';
import { withAlpha, formatRupees, formatPrice, formatCount } from './shared';
import { PressableScale } from '@/components/ui/PressableScale';

interface HoldingCardProps {
  item: PortfolioHolding;
  tokens: ThemeTokens;
  onSell: (item: PortfolioHolding) => void;
  onEdit: (item: PortfolioHolding) => void;
  onDelete: (id: string, symbol: string) => void;
}

function HoldingCardImpl({ item, tokens, onSell, onEdit, onDelete }: HoldingCardProps) {
  const styles = React.useMemo(() => createStyles(tokens), [tokens]);
  const mode = useThemeStore((s) => s.mode);
  // Dark-theme small negative text may not sit on a translucent tint (3.73:1 on elevated): use the solid red-badge background.
  const deleteBg = getBadgeBackground(tokens, 'red', mode);
  const deleteBorder = getBadgeBorder(tokens, 'red', mode);
  // Light theme: positive/negative tints are replaced by solid elevatedSurface + 0x4D border (score-band.ts).
  const sellBg = getBadgeBackground(tokens, 'green', mode);
  const sellBorder = getBadgeBorder(tokens, 'green', mode);

  const isHeld = item.status === 'held';
  const totalInvested = item.quantity * item.avg_price;
  const soldQty = item.sold_quantity ?? item.quantity;
  const soldTotal = !isHeld && item.sold_price != null ? soldQty * item.sold_price : null;
  const pnl = !isHeld && soldTotal !== null ? soldTotal - soldQty * item.avg_price : null;
  const pnlPct = !isHeld && pnl !== null && item.avg_price > 0 ? (pnl / (soldQty * item.avg_price)) * 100 : null;

  // Layout pass 2026-12-24 (layout-review): three equal stat columns (label over value) instead of one wrapping line,
  // plain dates, and action buttons of equal width across the whole row.
  const stats: { label: string; value: string; color?: string }[] = isHeld
    ? [
        { label: 'Qty', value: formatCount(item.quantity) },
        { label: 'Avg price', value: formatPrice(item.avg_price) },
        { label: 'Invested', value: formatRupees(totalInvested) },
      ]
    : [
        { label: 'Sold qty', value: formatCount(soldQty) },
        { label: 'Sale price', value: item.sold_price != null ? formatPrice(item.sold_price) : '—' },
        {
          label: 'Profit / loss',
          value: pnl !== null ? `${pnl >= 0 ? '+' : '−'}${formatRupees(Math.abs(pnl))}${pnlPct !== null ? ` (${pnlPct >= 0 ? '+' : '−'}${Math.abs(pnlPct).toFixed(1)}%)` : ''}` : '—',
          color: pnl !== null ? (pnl >= 0 ? tokens.positive : tokens.negative) : undefined,
        },
      ];
  const dates = `Bought ${plainDate(item.purchase_date) ?? 'date not set'}${!isHeld && item.sold_date ? ` · Sold ${plainDate(item.sold_date)}` : ''}`;

  return (
    <View style={styles.holdingCard}>
      <View style={styles.cardHeader}>
        <Text style={styles.ticker}>{item.stock_symbol}</Text>
        <View style={styles.headerTags}>
          <View style={styles.periodTag}>
            <Text style={styles.periodTagText}>
              {item.intended_holding_period ? item.intended_holding_period[0].toUpperCase() + item.intended_holding_period.slice(1) : 'No period'}
            </Text>
          </View>
          <View style={[styles.statusPill, isHeld ? styles.statusPillHeld : styles.statusPillSold]}>
            <Text style={[styles.statusPillText, isHeld ? styles.statusPillTextHeld : styles.statusPillTextSold]}>
              {isHeld ? 'Held' : 'Sold'}
            </Text>
          </View>
        </View>
      </View>

      <View style={styles.statGrid}>
        {stats.map((st) => (
          <View key={st.label} style={styles.stat}>
            <Text style={styles.statLabel}>{st.label}</Text>
            <Text style={[styles.statValue, st.color ? { color: st.color } : null]}>{st.value}</Text>
          </View>
        ))}
      </View>

      <Text style={styles.dateText}>{dates}</Text>

      <View style={styles.cardActions}>
        {isHeld && (
          <PressableScale
            style={[styles.actionBtn, styles.sellBtn, mode === 'light' && { backgroundColor: sellBg, ...sellBorder, ...badgeInset(sellBorder, 12, 8) }]} pressedStyle={styles.actionBtnPressed}
            onPress={() => onSell(item)}
          >
            <Text style={styles.sellBtnText}>Mark as sold</Text>
          </PressableScale>
        )}
        <PressableScale
          style={[styles.actionBtn]} pressedStyle={styles.actionBtnPressed}
          onPress={() => onEdit(item)}
        >
          <Text style={styles.actionBtnText}>Edit</Text>
        </PressableScale>
        <PressableScale
          style={[styles.actionBtn, styles.deleteBtn, { backgroundColor: deleteBg, ...deleteBorder, ...badgeInset(deleteBorder, 12, 8) }]} pressedStyle={styles.actionBtnPressed}
          onPress={() => onDelete(item.id, item.stock_symbol)}
        >
          <Text style={styles.deleteBtnText}>Delete</Text>
        </PressableScale>
      </View>
    </View>
  );
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
/** "2026-12-01" -> "1 Dec 2026"; anything else is shown as it is. */
function plainDate(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso);
  return m ? `${Number(m[3])} ${MONTHS[Number(m[2]) - 1]} ${m[1]}` : iso;
}

// Re-renders only when its own item/tokens/callback props change, instead of
// on every keystroke in the Portfolio screen's Add/Sell/Edit modal forms.
export const HoldingCard = React.memo(HoldingCardImpl);

function createStyles(tokens: ThemeTokens) {
  return StyleSheet.create({
    holdingCard: {
      padding: 16,
      marginBottom: 12,
      borderRadius: 16,
      backgroundColor: tokens.elevatedSurface,
    },
    cardHeader: {
      flexDirection: 'row',
      justifyContent: 'space-between',
      alignItems: 'center',
      marginBottom: 12,
    },
    ticker: {
      fontSize: 16,
      fontWeight: '600',
      color: tokens.textPrimary,
    },
    statusPill: {
      paddingHorizontal: 8,
      paddingVertical: 4,
      borderRadius: 999,
    },
    statusPillHeld: {
      backgroundColor: withAlpha(tokens.accent, '26'),
    },
    statusPillSold: {
      backgroundColor: tokens.secondarySurface,
    },
    statusPillText: {
      fontSize: 12,
      fontWeight: '700',
    },
    statusPillTextHeld: {
      color: tokens.accent,
    },
    statusPillTextSold: {
      color: tokens.textTertiary,
    },
    headerTags: {
      flexDirection: 'row',
      alignItems: 'center',
      gap: 8,
    },
    statGrid: {
      flexDirection: 'row',
      gap: 12,
      marginBottom: 12,
    },
    stat: {
      flex: 1,
      gap: 4,
    },
    statLabel: {
      fontSize: 12,
      color: tokens.textSecondary,
    },
    statValue: {
      fontSize: 15,
      fontWeight: '600',
      color: tokens.textPrimary,
      fontVariant: ['tabular-nums'],
    },
    periodTag: {
      paddingHorizontal: 8,
      paddingVertical: 4,
      borderRadius: 999,
      backgroundColor: tokens.secondarySurface,
    },
    periodTagText: {
      fontSize: 12,
      fontWeight: '600',
      color: tokens.textSecondary,
    },
    dateText: {
      fontSize: 12,
      color: tokens.textTertiary,
      paddingTop: 12,
      borderTopWidth: 1,
      borderTopColor: tokens.dividerSubtle,
    },
    cardActions: {
      flexDirection: 'row',
      gap: 8,
      paddingTop: 12,
    },
    actionBtn: {
      flex: 1,
      paddingHorizontal: 12,
      paddingVertical: 8,
      minHeight: 44, // >= 44pt touch target
      alignItems: 'center',
      justifyContent: 'center',
      borderRadius: 12,
      backgroundColor: tokens.secondarySurface,
    },
    actionBtnPressed: {
      opacity: 0.7,
    },
    sellBtn: {
      backgroundColor: withAlpha(tokens.positive, '22'),
    },
    sellBtnText: {
      color: tokens.positive,
      fontWeight: '600',
      fontSize: 13,
    },
    deleteBtn: {
      backgroundColor: withAlpha(tokens.negative, '22'),
    },
    actionBtnText: {
      color: tokens.textSecondary,
      fontWeight: '600',
      fontSize: 13,
    },
    deleteBtnText: {
      color: tokens.negative,
      fontWeight: '600',
      fontSize: 13,
    },
  });
}
