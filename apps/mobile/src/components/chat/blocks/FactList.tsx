import { Text, View } from 'react-native';
import type { Block } from '../../../chat/types';
import { formatAsOf } from '../../../chat/format';
import { periodName, stripWraps } from '../../../chat/blocks';
import { BlockFrame } from './common';
import type { BlockCtx } from './common';

const isNum = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);

/** A scores-card row the tile view can draw (server sends `tile` with layout "tiles"; owner 2026-12-23). */
function tileOf(r: any): { period: string; dir: 'up' | 'down'; move: string; cameTrue: number | null; rank: number | null; total: number | null } | null {
  const t = r?.tile;
  if (!t || typeof t.period !== 'string' || (t.dir !== 'up' && t.dir !== 'down') || typeof t.move_text !== 'string') return null;
  return { period: t.period, dir: t.dir, move: t.move_text, cameTrue: isNum(t.came_true) ? t.came_true : null,
    rank: isNum(t.rank) ? t.rank : null, total: isNum(t.total) ? t.total : null };
}

/** The scores card as three tiles, like the overall-score strip: a big coloured ▲/▼ move, then how often it came true and the rank. */
function ProbTiles({ block, ctx, focus, tiles }: { block: Block; ctx: BlockCtx; focus?: boolean; tiles: NonNullable<ReturnType<typeof tileOf>>[] }) {
  const { styles: s, tokens } = ctx;
  return (
    <BlockFrame block={block} ctx={ctx} focus={focus}>
      <View style={stripWraps(ctx.fontScale) ? s.stripCol : s.stripRow}>
        {tiles.map((t) => {
          const color = t.dir === 'up' ? tokens.positive : tokens.negative;
          return (
            <View key={t.period} style={[s.pill, s.stripPill, { borderWidth: 1, borderColor: tokens.dividerStrong }]}>
              <Text style={s.pillPeriod}>{periodName(t.period)}</Text>
              <Text style={[s.pillScore, { color }]} numberOfLines={1} adjustsFontSizeToFit>
                {`${t.dir === 'up' ? '\u25b2' : '\u25bc'} ${t.move.replace(/^[+-]/, '')}`}
              </Text>
              {t.cameTrue != null ? <Text style={[s.pillBand, { color: tokens.textSecondary }]}>{`${t.cameTrue}/100 came true`}</Text> : null}
              {t.rank != null ? (
                <Text style={s.tag}>{`Rank ${t.rank.toLocaleString('en-IN')}${t.total != null ? ` of ${t.total.toLocaleString('en-IN')}` : ''}`}</Text>
              ) : null}
            </View>
          );
        })}
      </View>
    </BlockFrame>
  );
}

export function FactList({ block, ctx, focus }: { block: Block; ctx: BlockCtx; focus?: boolean }) {
  const s = ctx.styles;
  const rows: any[] = block.data.rows;
  if (block.data.layout === 'tiles') {
    const tiles = rows.map(tileOf);
    if (tiles.length > 0 && tiles.every((t) => t !== null)) {
      return <ProbTiles block={block} ctx={ctx} focus={focus} tiles={tiles as NonNullable<ReturnType<typeof tileOf>>[]} />;
    }
  }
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
