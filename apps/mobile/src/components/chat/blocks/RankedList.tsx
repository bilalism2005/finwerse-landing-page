import { useState } from 'react';
import { Pressable, Text, View } from 'react-native';
import type { Block } from '../../../chat/types';
import { bandView, formatScore, periodName, rankedMoveLines, rankedMoveText } from '../../../chat/blocks';
import { BandPill, BlockFrame, Decor } from './common';
import type { BlockCtx } from './common';

export function RankedList({ block, ctx, focus }: { block: Block; ctx: BlockCtx; focus?: boolean }) {
  const s = ctx.styles;
  const periods: any[] = block.data.periods;
  const [idx, setIdx] = useState(Math.max(0, periods.findIndex((p) => p.period === block.data.highlight_period)));
  const cur = periods[Math.min(idx, periods.length - 1)];
  const rows: any[] = cur.rows;
  const controls = periods.length > 1 ? (
    <View style={s.segRow}>
      {periods.map((p, i) => (
        <Pressable
          key={`${p.period}-${i}`}
          onPress={() => setIdx(i)}
          style={[s.seg, i === idx && s.segOn]}
          accessibilityRole="button"
          accessibilityLabel={`Show ${periodName(p.period)} period`}
          accessibilityState={{ selected: i === idx }}
        >
          <Text style={[s.segText, i === idx && s.segTextOn]}>{periodName(p.period)}</Text>
        </Pressable>
      ))}
    </View>
  ) : null;
  const list = (
    <>
      {rows.map((r, i) => {
        // Both move sides, rise first, in neutral text colours (rule 72 / 10u); an older stored row with one `move` is drawn as before.
        const lines = rankedMoveLines(r);
        return (
        <View key={`${r.symbol ?? r.name}-${i}`} style={[s.row, i === 0 && s.rowFirst]}>
          <View style={s.rowTop}>
            <View style={s.rowMain}>
              <Text style={s.rowRank}>{typeof r.rank === 'number' ? r.rank : i + 1}</Text>
              <View style={{ flexShrink: 1 }}>
                <Text style={s.rowLabel}>{r.name ?? r.symbol}</Text>
                {r.name && r.symbol ? (
                  <Text style={s.rowSub}>
                    {r.symbol}
                    {lines.length === 0 && r.move && (r.move.dir === 'up' || r.move.dir === 'down') && typeof r.move.move_text === 'string' ? (
                      <>
                        {'  \u00b7  '}
                        <Text style={{ color: r.move.dir === 'up' ? ctx.tokens.positive : ctx.tokens.negative, fontWeight: '700' }}>
                          {`${r.move.dir === 'up' ? '\u25b2' : '\u25bc'} ${String(r.move.move_text).replace(/^[+-]/, '')}`}
                        </Text>
                        {typeof r.move.came_true === 'number' ? `  ${r.move.came_true}/100` : ''}
                      </>
                    ) : null}
                  </Text>
                ) : null}
                {lines.length > 0 ? (
                  <Text style={[s.rowSub, { color: ctx.tokens.textPrimary, fontWeight: '600', fontVariant: ['tabular-nums'] }]}>
                    {lines.map(rankedMoveText).join('  \u00b7  ')}
                  </Text>
                ) : null}
              </View>
            </View>
            <View style={s.rowRight}>
              {bandView(r.score).band ? <Text style={s.rowValue}>{formatScore(r.score)}</Text> : null}
              <BandPill score={r.score} ctx={ctx} />
            </View>
          </View>
        </View>
        );
      })}
      {typeof block.data.filter_note === 'string' && block.data.filter_note ? <Text style={s.tag}>{block.data.filter_note}</Text> : null}
    </>
  );
  return (
    <BlockFrame
      block={block}
      ctx={ctx}
      merge={!controls}
      focus={focus}
      controls={controls}
      headerExtra={typeof block.data.heading === 'string' && block.data.heading
        ? <Text style={[s.rowSub, { fontWeight: '600' }]}>{block.data.heading}</Text> : null}
    >
      {controls ? <Decor>{list}</Decor> : list}
    </BlockFrame>
  );
}
