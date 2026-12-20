import { useState } from 'react';
import { Pressable, Text, View } from 'react-native';
import type { Block } from '../../../chat/types';
import { formatAsOf } from '../../../chat/format';
import { formatPercent, formatRupees, gainWords, periodName } from '../../../chat/blocks';
import { BandPill, BlockFrame, Decor } from './common';
import type { BlockCtx } from './common';

/** A purchase-to-sale timeline. With several trade cards in one answer each starts collapsed to header and gain. */
export function TradeCard({ block, ctx, focus, collapsible }: { block: Block; ctx: BlockCtx; focus?: boolean; collapsible?: boolean }) {
  const { styles: s, tokens } = ctx;
  const d = block.data;
  const [open, setOpen] = useState(!collapsible);
  const g = gainWords(d.gain_abs, d.gain_pct, d.direction);
  const gc = g.word === 'gain' ? tokens.positive : g.word === 'loss' ? tokens.negative : tokens.textSecondary;
  const qty = typeof d.quantity === 'number' ? `${d.quantity} ${d.quantity === 1 ? 'share' : 'shares'}` : '';
  const head = (
    <View style={s.tradeHead}>
      <View style={{ flexShrink: 1 }}>
        <Text style={s.rowLabel}>{d.name ?? d.symbol}{qty ? `, ${qty}` : ''}</Text>
        <Text style={[s.rowValue, { color: gc }]}>{g.text}</Text>
      </View>
      {collapsible ? <Text style={s.rowSub}>{open ? 'Hide' : 'Show'}</Text> : null}
    </View>
  );
  const detail = open ? (
    <Decor>
      <View style={s.tlRow}>
        <View style={s.tlRail}><View style={s.tlDot} /><View style={s.tlLine} /></View>
        <View style={s.tlText}>
          <Text style={s.rowLabel}>Bought {formatAsOf(d.buy.date) ?? ''}</Text>
          <Text style={s.rowSub}>{formatRupees(d.buy.price)}</Text>
        </View>
      </View>
      <View style={s.tlRow}>
        <View style={s.tlRail}><View style={s.tlDot} /></View>
        <View style={s.tlText}>
          <Text style={s.rowLabel}>Sold {formatAsOf(d.sell.date) ?? ''}</Text>
          <Text style={s.rowSub}>{formatRupees(d.sell.price)}</Text>
        </View>
      </View>
      <Text style={s.rowSub}>
        Held {typeof d.days_held === 'number' ? `${d.days_held} days` : ''}{d.bucket ? ` (${periodName(d.bucket)} period)` : ''}
      </Text>
      {d.scores && (d.scores.at_buy || d.scores.at_sale) ? (
        <View style={s.pillRow}>
          {d.scores.at_buy ? <BandPill score={d.scores.at_buy.score} ctx={ctx} text="At purchase:" /> : null}
          {d.scores.at_sale ? <BandPill score={d.scores.at_sale.score} ctx={ctx} text="At sale:" /> : null}
        </View>
      ) : null}
      {d.range_note === 'outside_range' ? (
        <Text style={s.tag}>The price you saved is outside the prices we have on record, so we do not show the range.</Text>
      ) : d.range && typeof d.range.low === 'number' && typeof d.range.high === 'number' ? (
        <Text style={s.tag}>
          Price range while you held it: {formatRupees(d.range.low)} to {formatRupees(d.range.high)}
          {typeof d.range.sale_capture_pct === 'number' ? `. Your sale got ${formatPercent(d.range.sale_capture_pct)} of that range.` : '.'}
        </Text>
      ) : null}
      {d.impulse && typeof d.impulse.text === 'string' && d.impulse.text ? <Text style={s.tag}>{d.impulse.text}</Text> : null}
    </Decor>
  ) : null;

  if (!collapsible) {
    return (
      <BlockFrame block={block} ctx={ctx} focus={focus}>
        {head}
        {detail}
      </BlockFrame>
    );
  }
  return (
    <BlockFrame
      block={block}
      ctx={ctx}
      merge={false}
      focus={focus}
      labelOverride={open ? undefined : `${block.title || 'Trade'}.`}
    >
      <Pressable
        style={{ minHeight: 44 }}
        onPress={() => setOpen((v) => !v)}
        accessibilityRole="button"
        accessibilityLabel={`${d.name ?? d.symbol}${qty ? `, ${qty}` : ''}: ${g.text}. ${open ? 'Hide' : 'Show'} this trade`}
        accessibilityState={{ expanded: open }}
      >
        <Decor>{head}</Decor>
      </Pressable>
      {detail}
    </BlockFrame>
  );
}
