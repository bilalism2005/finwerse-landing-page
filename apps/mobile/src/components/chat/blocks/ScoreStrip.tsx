import { Text, View } from 'react-native';
import type { Block } from '../../../chat/types';
import { bandView, formatScore, periodName, stripWraps } from '../../../chat/blocks';
import { getBadgeBackground, getBadgeBorder, getBandColor } from '../../../theme/score-band';
import { BlockFrame } from './common';
import type { BlockCtx } from './common';

export function ScoreStrip({ block, ctx, focus }: { block: Block; ctx: BlockCtx; focus?: boolean }) {
  const { styles: s, tokens, mode } = ctx;
  const periods: any[] = block.data.periods;
  const highlight = block.data.highlight_period;
  return (
    <BlockFrame block={block} ctx={ctx} focus={focus}>
      <View style={stripWraps(ctx.fontScale) ? s.stripCol : s.stripRow}>
        {periods.map((p, i) => {
          const bv = bandView(p.score, p.status ?? block.status);
          const on = typeof highlight === 'string' && highlight === p.period;
          const color = bv.band ? getBandColor(tokens, bv.band) : tokens.textSecondary;
          // Design review 2026-12-23 (H5): most stocks are weak most days, so a solid dark-red tile opened most answers like an
          // alarm. Dark theme: a weak tile is the card colour with a red border and the red word (negative on the card: 4.58:1).
          const calmRed = bv.band === 'red' && mode === 'dark';
          const base = calmRed
            ? { backgroundColor: 'transparent', borderWidth: 1.5, borderColor: tokens.negative }
            : bv.band
            ? { backgroundColor: getBadgeBackground(tokens, bv.band, mode), ...getBadgeBorder(tokens, bv.band, mode) }
            : { backgroundColor: tokens.secondarySurface, borderWidth: 1, borderColor: tokens.dividerStrong };
          return (
            <View
              key={`${p.period}-${i}`}
              style={[s.pill, s.stripPill, base, on && { borderWidth: 2, borderColor: bv.band ? color : tokens.textSecondary }]}
            >
              <Text style={s.pillPeriod}>{periodName(p.period)}</Text>
              {bv.band ? <Text style={s.pillScore}>{formatScore(p.score)}</Text> : null}
              <Text style={[s.pillBand, { color }]}>{bv.label}</Text>
            </View>
          );
        })}
      </View>
    </BlockFrame>
  );
}
