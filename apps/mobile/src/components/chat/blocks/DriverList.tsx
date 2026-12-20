import { Text, View } from 'react-native';
import type { Block } from '../../../chat/types';
import { bandView, formatScore, influenceText } from '../../../chat/blocks';
import { BlockFrame, ScoreBar, bandColorFor } from './common';
import type { BlockCtx } from './common';

/** Rows in the order received (the server's importance order); the client never re-sorts. */
export function DriverList({ block, ctx, focus }: { block: Block; ctx: BlockCtx; focus?: boolean }) {
  const s = ctx.styles;
  const rows: any[] = block.data.rows;
  return (
    <BlockFrame block={block} ctx={ctx} focus={focus}>
      {rows.map((r, i) => {
        const bv = bandView(r.score);
        const value = typeof r.value_text === 'string' && r.value_text ? r.value_text : bv.band ? formatScore(r.score) : '';
        const inf = influenceText(r.influence);
        return (
          <View key={`${r.key ?? r.label}-${i}`} style={[s.row, i === 0 && s.rowFirst]}>
            <View style={s.rowTop}>
              <View style={s.rowMain}>
                <Text style={s.rowRank}>{typeof r.rank === 'number' ? r.rank : i + 1}</Text>
                <View style={{ flexShrink: 1 }}>
                  <Text style={s.rowLabel}>{r.label}</Text>
                  {typeof r.meaning === 'string' && r.meaning ? <Text style={s.rowSub}>{r.meaning}</Text> : null}
                </View>
              </View>
              <View style={s.rowRight}>
                {value ? <Text style={s.rowValue}>{value}</Text> : null}
                {bv.band ? <Text style={[s.rowBand, { color: bandColorFor(ctx, r.score) }]}>{bv.label}</Text> : null}
                {inf ? <Text style={s.tag}>{inf}</Text> : null}
              </View>
            </View>
            <ScoreBar bar={r.bar} score={r.score} ctx={ctx} />
          </View>
        );
      })}
    </BlockFrame>
  );
}
