import { Text, View } from 'react-native';
import type { Block } from '../../../chat/types';
import { bandView, formatScore, stripWraps } from '../../../chat/blocks';
import { BlockFrame, ScoreBar, bandColorFor } from './common';
import type { BlockCtx } from './common';

/**
 * One line per part, like a small table (owner 2026-12-23: visual, not text): name | bar | score and band word.
 * Rows stay in the order received (the server's importance order, "Biggest part first."); the client never re-sorts.
 * With very large text the line wraps to a stacked row so nothing is cut.
 */
export function DriverList({ block, ctx, focus }: { block: Block; ctx: BlockCtx; focus?: boolean }) {
  const s = ctx.styles;
  const rows: any[] = block.data.rows;
  const stacked = stripWraps(ctx.fontScale);
  return (
    <BlockFrame block={block} ctx={ctx} focus={focus}>
      {rows.map((r, i) => {
        const bv = bandView(r.score);
        const value = typeof r.value_text === 'string' && r.value_text ? r.value_text : bv.band ? formatScore(r.score) : '';
        const name = String(r.label ?? '').replace(/ score$/i, '');
        const color = bandColorFor(ctx, r.score);
        const right = (
          <View style={{ alignItems: 'flex-end', minWidth: 78 }}>
            {value ? <Text style={[s.rowValue, !bv.band && { color: ctx.tokens.textSecondary, fontWeight: '600' }]}>{value}</Text> : null}
            {bv.band ? <Text style={[s.rowBand, { color }]}>{bv.label}</Text> : null}
          </View>
        );
        if (stacked) {
          return (
            <View key={`${r.key ?? r.label}-${i}`} style={[s.row, i === 0 && s.rowFirst]}>
              <View style={s.rowTop}>
                <Text style={s.rowLabel}>{name}</Text>
                {right}
              </View>
              <ScoreBar bar={r.bar} score={r.score} ctx={ctx} />
            </View>
          );
        }
        return (
          <View key={`${r.key ?? r.label}-${i}`} style={[s.row, i === 0 && s.rowFirst, { flexDirection: 'row', alignItems: 'center', gap: 12 }]}>
            <Text style={[s.rowLabel, { width: 88 }]} numberOfLines={1}>{name}</Text>
            <View style={{ flex: 1, marginTop: -6 }}>
              <ScoreBar bar={r.bar} score={r.score} ctx={ctx} />
            </View>
            {right}
          </View>
        );
      })}
    </BlockFrame>
  );
}
