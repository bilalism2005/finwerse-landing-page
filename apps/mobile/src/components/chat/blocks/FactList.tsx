import { Text, View } from 'react-native';
import type { Block } from '../../../chat/types';
import { formatAsOf } from '../../../chat/format';
import { cardMoveLines, moveRowLabel, periodName, stripWraps } from '../../../chat/blocks';
import type { MoveLine } from '../../../chat/blocks';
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

type Vs = { side: 'better' | 'worse'; n: number; avg: number | null } | null;
const vsOf = (v: any): Vs => (v && (v.side === 'better' || v.side === 'worse') && isNum(v.n) ? { side: v.side, n: v.n, avg: isNum(v.avg) ? v.avg : null } : null);

/**
 * The full scores card (owner 2026-12-23): a small table, periods across; rows for the move (▲/▼ size, how often it came true),
 * against most stocks and against the Nifty 50 (▲ / ▼ N in 100, against the average stock) and the day's rank.
 * Every cell has an arrow and a word as well as a colour. With very large text the list view is used instead (nothing is cut).
 */
// Owner 2026-12-24: the scores card's columns say how long, like the stock screen's tabs (same three buckets, platform rule 3).
const PROB_COLUMN: Record<string, string> = { short: '2 weeks', medium: '1.5 months', long: '6 months' };

function ProbGrid({ block, ctx, focus, rows }: { block: Block; ctx: BlockCtx; focus?: boolean; rows: any[] }) {
  const { styles: s, tokens } = ctx;
  // `t` is an older one-side tile (drawn as before); `lines` the two move lines of a tile since 2027-01-02 (rule 72, 10v).
  const cols = rows.map((r) => {
    const raw = r?.tile ?? {};
    return { t: tileOf(r), raw, lines: cardMoveLines(raw), rank: isNum(raw.rank) ? raw.rank : null, total: isNum(raw.total) ? raw.total : null };
  });
  const total = cols.find((c) => c.total != null)?.total ?? null;
  const twoSided = cols.some((c) => c.lines);
  const withLevels = cols.some((c) => c.lines?.up?.level || c.lines?.dn?.level);
  // Owner 2026-12-24: same words as the stock screen (Accuracy %), the columns say how long, one value per cell.
  const cell = { flex: 1, alignItems: 'center' as const, paddingVertical: 8 };
  const label = { width: 84, color: tokens.textSecondary, fontSize: 13, fontWeight: '600' as const };
  const small = { color: tokens.textSecondary, fontSize: 12, marginTop: 1 };
  const big = { fontSize: 16, fontWeight: '700' as const };
  const divider = { borderTopWidth: 1, borderTopColor: tokens.dividerStrong };
  const vsCell = (v: Vs, key: string) => (
    <View key={key} style={cell}>
      {v ? (
        <>
          <Text style={[big, { color: v.side === 'better' ? tokens.positive : tokens.negative }]} numberOfLines={1} adjustsFontSizeToFit>
            {`${v.side === 'better' ? '\u25b2' : '\u25bc'} ${v.n}`}
          </Text>
          {/* owner 2026-12-24: no "others N" line; the arrow and colour still say better or worse than the average stock */}
        </>
      ) : <Text style={[small, { fontSize: 14 }]}>{'\u2014'}</Text>}
    </View>
  );
  // One move line in a cell: the level (or the % without a base price) big, the % under it, then the side's own came-true
  // count. Neutral text colours on both sides (rule 72: neither side is good or bad); the row label carries ▲/▼ and the word.
  const lineCell = (l: MoveLine | null, key: string) => (
    <View key={key} style={cell}>
      {l ? (
        <>
          <Text style={[big, { color: tokens.textPrimary, fontVariant: ['tabular-nums'] }]} numberOfLines={1} adjustsFontSizeToFit>{l.level ?? l.move}</Text>
          {l.level ? <Text style={[small, { fontVariant: ['tabular-nums'] }]} numberOfLines={1} adjustsFontSizeToFit>{l.move}</Text> : null}
          {l.cameTrue != null ? <Text style={[small, { textAlign: 'center' }]} numberOfLines={2}>{`right ${l.cameTrue} in 100`}</Text> : null}
        </>
      ) : <Text style={[small, { fontSize: 14 }]}>{'\u2014'}</Text>}
    </View>
  );
  const hasNifty = cols.some((c) => vsOf(c.raw.vs_nifty));
  return (
    <BlockFrame block={block} ctx={ctx} focus={focus}>
      <View style={{ flexDirection: 'row', alignItems: 'center' }}>
        <View style={{ width: 84 }} />
        {cols.map((c, i) => (
          <View key={`h${i}`} style={cell}><Text style={s.pillPeriod}>{PROB_COLUMN[c.t?.period ?? c.raw.period] ?? periodName(c.t?.period ?? c.raw.period)}</Text></View>
        ))}
      </View>
      {twoSided ? (['up', 'dn'] as const).map((k) => (
        <View key={k} style={[{ flexDirection: 'row', alignItems: 'center' }, divider]}>
          <Text style={label}>{moveRowLabel(k === 'up' ? 'up' : 'down', withLevels)}</Text>
          {cols.map((c, i) => lineCell(c.lines?.[k] ?? null, `${k}${i}`))}
        </View>
      )) : null}
      {!twoSided ? (
      <View style={[{ flexDirection: 'row', alignItems: 'center' }, divider]}>
        <Text style={label}>Move</Text>
        {cols.map((c, i) => (
          <View key={`m${i}`} style={cell}>
            {c.t ? (
              <>
                <Text style={[big, { color: c.t.dir === 'up' ? tokens.positive : tokens.negative }]} numberOfLines={1} adjustsFontSizeToFit>
                  {`${c.t.dir === 'up' ? '\u25b2' : '\u25bc'} ${c.t.move.replace(/^[+-]/, '')}`}
                </Text>
              </>
            ) : <Text style={[small, { fontSize: 14 }]}>{'\u2014'}</Text>}
          </View>
        ))}
      </View>
      ) : null}
      {!twoSided && cols.some((c) => c.t?.cameTrue != null) ? (
        <View style={[{ flexDirection: 'row', alignItems: 'center' }, divider]}>
          <Text style={label}>Accuracy</Text>
          {cols.map((c, i) => (
            <View key={`a${i}`} style={cell}>
              <Text style={[big, { color: tokens.textPrimary, fontSize: 15 }]}>{c.t?.cameTrue != null ? `${c.t.cameTrue}%` : '\u2014'}</Text>
            </View>
          ))}
        </View>
      ) : null}
      <View style={[{ flexDirection: 'row', alignItems: 'center' }, divider]}>
        <Text style={label}>Beat most stocks</Text>
        {cols.map((c, i) => vsCell(vsOf(c.raw.vs_most), `b${i}`))}
      </View>
      {hasNifty ? (
        <View style={[{ flexDirection: 'row', alignItems: 'center' }, divider]}>
          <Text style={label}>Beat the market</Text>
          {cols.map((c, i) => vsCell(vsOf(c.raw.vs_nifty), `n${i}`))}
        </View>
      ) : null}
      <View style={[{ flexDirection: 'row', alignItems: 'center' }, divider]}>
        <Text style={label}>{total != null ? `Rank of ${total.toLocaleString('en-IN')} today` : 'Rank today'}</Text>
        {cols.map((c, i) => (
          <View key={`r${i}`} style={cell}>
            <Text style={[big, { color: tokens.textPrimary, fontSize: 15 }]}>{c.rank != null ? `#${c.rank.toLocaleString('en-IN')}` : '\u2014'}</Text>
          </View>
        ))}
      </View>
    </BlockFrame>
  );
}

export function FactList({ block, ctx, focus }: { block: Block; ctx: BlockCtx; focus?: boolean }) {
  const s = ctx.styles;
  const rows: any[] = block.data.rows;
  if (block.data.layout === 'grid' && rows.length > 0 && rows.every((r) => r?.tile && typeof r.tile.period === 'string') && !stripWraps(ctx.fontScale)) {
    return <ProbGrid block={block} ctx={ctx} focus={focus} rows={rows} />;
  }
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
