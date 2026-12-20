import { Text, View } from 'react-native';
import type { Block } from '../../../chat/types';
import { bandView, formatPercent, formatScore, periodName } from '../../../chat/blocks';
import { BandPill, BlockFrame, Decor } from './common';
import type { BlockCtx } from './common';

export function HoldingsList({ block, ctx, focus }: { block: Block; ctx: BlockCtx; focus?: boolean }) {
  const { styles: s, tokens } = ctx;
  const rows: any[] = block.data.rows;
  return (
    <BlockFrame block={block} ctx={ctx} focus={focus}>
      {rows.map((r, i) => {
        const w = typeof r.weight_pct === 'number' && Number.isFinite(r.weight_pct) ? Math.max(0, Math.min(100, r.weight_pct)) : null;
        return (
          <View key={`${r.symbol}-${i}`} style={[s.row, i === 0 && s.rowFirst]}>
            <View style={s.rowTop}>
              <View style={{ flexShrink: 1, flexBasis: 120, flexGrow: 1 }}>
                <Text style={s.rowLabel}>{r.symbol}</Text>
                {r.name ? <Text style={s.rowSub}>{r.name}</Text> : null}
                {w !== null ? <Text style={s.tag}>{formatPercent(r.weight_pct)} of the portfolio</Text> : null}
                {r.period ? <Text style={s.tag}>{periodName(r.period)} period</Text> : null}
              </View>
              <View style={s.rowRight}>
                {bandView(r.score).band ? <Text style={s.rowValue}>{formatScore(r.score)}</Text> : null}
                <BandPill score={r.score} ctx={ctx} />
              </View>
            </View>
            {w !== null ? (
              <Decor>
                <View style={s.track}><View style={[s.fill, { left: 0, width: `${w}%`, backgroundColor: tokens.accent }]} /></View>
              </Decor>
            ) : null}
          </View>
        );
      })}
    </BlockFrame>
  );
}
