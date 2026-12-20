import { Text, View } from 'react-native';
import type { Block } from '../../../chat/types';
import { bandView, compareUsesColumns, formatScore } from '../../../chat/blocks';
import { BlockFrame, bandColorFor } from './common';
import type { BlockCtx } from './common';

function cellText(c: any): string {
  if (!c) return '';
  if (typeof c.value_text === 'string' && c.value_text) return c.value_text;
  return bandView(c.score).band ? formatScore(c.score) : '';
}
const cellFor = (row: any, st: any, i: number) =>
  (row.cells as any[]).find((c) => c && c.symbol === st.symbol) ?? (row.cells as any[])[i];

/** Stocks as columns when they fit (at most 4); otherwise one stacked card per stock. No winner marking. */
export function CompareGrid({ block, ctx, focus }: { block: Block; ctx: BlockCtx; focus?: boolean }) {
  const s = ctx.styles;
  const stocks: any[] = block.data.stocks;
  const rows: any[] = block.data.rows;
  const columns = compareUsesColumns(ctx.contentWidth, ctx.fontScale, stocks.length);
  return (
    <BlockFrame block={block} ctx={ctx} focus={focus}>
      {columns ? (
        <View>
          <View style={[s.gridRow, { borderTopWidth: 0, paddingTop: 0 }]}>
            <View style={{ width: 96 }} />
            {stocks.map((st, i) => (
              <View key={`${st.symbol}-${i}`} style={s.gridCell}><Text style={s.gridHead}>{st.symbol ?? st.name}</Text></View>
            ))}
          </View>
          {rows.map((r, ri) => (
            <View key={`${r.key ?? r.label}-${ri}`} style={s.gridRow}>
              <Text style={s.gridLabel}>{r.label}</Text>
              {stocks.map((st, i) => {
                const c = cellFor(r, st, i);
                const bv = bandView(c?.score);
                return (
                  <View key={`${st.symbol}-${i}`} style={s.gridCell}>
                    <Text style={s.gridValue}>{cellText(c)}</Text>
                    {bv.band ? <Text style={[s.rowBand, { color: bandColorFor(ctx, c.score) }]}>{bv.label}</Text> : null}
                  </View>
                );
              })}
            </View>
          ))}
        </View>
      ) : (
        stocks.map((st, i) => (
          <View key={`${st.symbol}-${i}`} style={s.stackCard}>
            <Text style={s.rowLabel}>{st.name ?? st.symbol}{st.name && st.symbol ? ` (${st.symbol})` : ''}</Text>
            {rows.map((r, ri) => {
              const c = cellFor(r, st, i);
              const bv = bandView(c?.score);
              return (
                <View key={`${r.key ?? r.label}-${ri}`} style={[s.rowTop, { marginTop: 6 }]}>
                  <Text style={[s.rowSub, { flexShrink: 1, flexBasis: 100, flexGrow: 1, marginTop: 0 }]}>{r.label}</Text>
                  <View style={s.rowRight}>
                    <Text style={s.rowValue}>{cellText(c)}</Text>
                    {bv.band ? <Text style={[s.rowBand, { color: bandColorFor(ctx, c.score) }]}>{bv.label}</Text> : null}
                  </View>
                </View>
              );
            })}
          </View>
        ))
      )}
    </BlockFrame>
  );
}
