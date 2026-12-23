import { useRef } from 'react';
import { Text, View } from 'react-native';
import type { ViewProps } from 'react-native';
import type { Block } from '../../../chat/types';
import type { ThemeTokens } from '../../../theme/tokens';
import { getBadgeBackground, getBadgeBorder, getBandColor } from '../../../theme/score-band';
import { BAND_LABELS, bandView, barGeometry, blockA11yLabel, statusWord } from '../../../chat/blocks';
import { formatAsOf } from '../../../chat/format';
import { useFocusWhenFresh } from '../useScreenReader';
import type { BlockStyles } from './blockStyles';

// The two @types/react copies in this monorepo disagree on Kids (see CustomTabBar.tsx); take View's own.
type Kids = ViewProps['children'];

export interface BlockCtx {
  tokens: ThemeTokens;
  mode: 'dark' | 'light';
  styles: BlockStyles;
  fontScale: number;
  /** Width the block card's content can use. */
  contentWidth: number;
  /** The answer's own "Data <date>" (its footer). A block dated the same day shows no date of its own (owner 2026-12-23). */
  answerAsOf?: string | null;
}

/** Decorative content: the block's own label already says it, so a screen reader skips it. */
export function Decor({ children, style }: { children: Kids; style?: any }) {
  return (
    <View style={style} accessibilityElementsHidden importantForAccessibility="no-hide-descendants">
      {children}
    </View>
  );
}

interface FrameProps {
  block: Block;
  ctx: BlockCtx;
  children: Kids;
  /** true: the whole card is one labelled element. false: only the header is, and the body handles its own controls. */
  merge?: boolean;
  /** Move the screen reader here (first block of a fresh answer). */
  focus?: boolean;
  /** Interactive pieces placed between the header and the body. */
  controls?: Kids;
  headerExtra?: Kids;
  /** Replaces the one label (a collapsed card is read short). */
  labelOverride?: string;
}

/** Card with title row, status word, caption, body and "As of" footer (spec/ui.md, answer layout item 2). */
export function BlockFrame({ block, ctx, children, merge = true, focus, controls, headerExtra, labelOverride }: FrameProps) {
  const s = ctx.styles;
  const ref = useRef<View>(null);
  useFocusWhenFresh(ref, focus, !!focus);
  const label = labelOverride ?? blockA11yLabel(block);
  const sw = statusWord(block.status);
  const asOf = formatAsOf(block.as_of);

  const header = (
    <>
      <View style={s.titleRow}>
        <Text style={s.title}>{block.title}</Text>
        {sw ? <Text style={s.statusWord}>{sw}</Text> : null}
      </View>
      {block.caption ? <Text style={s.caption}>{block.caption}</Text> : null}
      {headerExtra}
    </>
  );
  const footer = asOf && block.as_of !== ctx.answerAsOf ? <Text style={s.footer}>As of {asOf}</Text> : null;

  if (merge) {
    return (
      <View ref={ref} style={s.card} accessible accessibilityLabel={label}>
        {header}
        <View style={s.body}>{children}</View>
        {footer}
      </View>
    );
  }
  return (
    <View style={s.card}>
      <View ref={ref} accessible accessibilityLabel={label}>{header}</View>
      {controls}
      <View style={s.body}>{children}</View>
      <Decor>{footer}</Decor>
    </View>
  );
}

/** A band-coloured pill: the band label text is always inside it (colour is never the only cue). */
export function BandPill({ score, ctx, text }: { score: unknown; ctx: BlockCtx; text?: string }) {
  const { tokens, mode, styles: s } = ctx;
  const bv = bandView(score);
  const color = bv.band ? getBandColor(tokens, bv.band) : tokens.textSecondary;
  const bg = bv.band ? getBadgeBackground(tokens, bv.band, mode) : tokens.secondarySurface;
  const border = bv.band ? getBadgeBorder(tokens, bv.band, mode) : { borderWidth: 1, borderColor: tokens.dividerStrong };
  return (
    <View style={[s.pillSmall, { backgroundColor: bg, ...border }]}>
      <Text style={[s.pillSmallText, { color }]}>{text ? `${text} ${bv.label}` : bv.label}</Text>
    </View>
  );
}

/** -100..+100 bar with a centre tick; the fill uses the band colour, the length is only a visual aid. */
export function ScoreBar({ bar, score, ctx }: { bar: unknown; score: unknown; ctx: BlockCtx }) {
  const geo = barGeometry(bar);
  if (!geo) return null;
  const bv = bandView(score);
  const color = bv.band ? getBandColor(ctx.tokens, bv.band) : ctx.tokens.textTertiary;
  return (
    <Decor>
      <View style={ctx.styles.track}>
        <View style={[ctx.styles.fill, { left: `${geo.left}%`, width: `${geo.width}%`, backgroundColor: color }]} />
        <View style={[ctx.styles.tick, { left: `${geo.centre}%` }]} />
      </View>
    </Decor>
  );
}

export const bandColorFor = (ctx: BlockCtx, score: unknown) => {
  const bv = bandView(score);
  return bv.band ? getBandColor(ctx.tokens, bv.band) : ctx.tokens.textSecondary;
};
export { BAND_LABELS };
