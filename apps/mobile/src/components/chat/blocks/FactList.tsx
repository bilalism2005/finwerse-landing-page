import { Text, View } from 'react-native';
import type { Block } from '../../../chat/types';
import { formatAsOf } from '../../../chat/format';
import { BlockFrame } from './common';
import type { BlockCtx } from './common';

export function FactList({ block, ctx, focus }: { block: Block; ctx: BlockCtx; focus?: boolean }) {
  const s = ctx.styles;
  const rows: any[] = block.data.rows;
  return (
    <BlockFrame block={block} ctx={ctx} focus={focus}>
      {rows.map((r, i) => (
        <View key={`${r.label}-${i}`} style={[s.row, i === 0 && s.rowFirst]}>
          <View style={s.rowTop}>
            <Text style={[s.rowLabel, { flexBasis: 120, flexGrow: 1 }]}>{r.label}</Text>
            <Text style={s.rowValue}>{typeof r.value_text === 'string' ? r.value_text : ''}</Text>
          </View>
          {typeof r.meaning === 'string' && r.meaning ? <Text style={s.rowSub}>{r.meaning}</Text> : null}
          {formatAsOf(r.as_of) ? <Text style={s.tag}>As of {formatAsOf(r.as_of)}</Text> : null}
        </View>
      ))}
    </BlockFrame>
  );
}
