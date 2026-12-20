import { Text, View } from 'react-native';
import type { Block } from '../../../chat/types';
import { changeWords, directionOf, formatRupees } from '../../../chat/blocks';
import { BlockFrame } from './common';
import type { BlockCtx } from './common';

export function PriceCard({ block, ctx, focus }: { block: Block; ctx: BlockCtx; focus?: boolean }) {
  const { styles: s, tokens } = ctx;
  const d = block.data;
  const dir = directionOf(d.direction, d.change_pct ?? d.change_abs);
  const words = changeWords(d.direction, d.change_pct ?? d.change_abs);
  const color = dir === 'up' ? tokens.positive : dir === 'down' ? tokens.negative : tokens.textSecondary;
  const glyph = dir === 'up' ? '\u25B2' : dir === 'down' ? '\u25BC' : '\u25AC';
  const abs = typeof d.change_abs === 'number' ? ` (${formatRupees(Math.abs(d.change_abs))})` : '';
  return (
    <BlockFrame block={block} ctx={ctx} focus={focus}>
      <Text style={s.price}>{formatRupees(d.price)}</Text>
      {words ? (
        <View style={{ flexDirection: 'row', flexWrap: 'wrap', columnGap: 6 }}>
          <Text style={[s.change, { color }]} accessibilityElementsHidden importantForAccessibility="no">{glyph}</Text>
          <Text style={[s.change, { color, flexShrink: 1 }]}>{words}{abs}</Text>
        </View>
      ) : null}
      <Text style={s.rowSub}>{d.source === 'live' ? 'Live price' : 'Closing price'}</Text>
    </BlockFrame>
  );
}
