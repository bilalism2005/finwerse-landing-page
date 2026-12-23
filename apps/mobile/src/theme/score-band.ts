// Shared score-band classification, previously duplicated (with a color
// inconsistency between copies) across stock/[symbol].tsx, (tabs)/health.tsx,
// and (tabs)/portfolio.tsx.
import type { ThemeTokens } from './tokens.ts';
import { withAlphaHex } from './color.ts';

export type Band = 'green' | 'amber' | 'red';

// Standing Platform Rule 2 (CLAUDE.md / spec/ui.md Cross-Cutting UI Rules): Red <40, Amber 41-65, Green 66-100
export function getBand(score: number): Band {
  if (score < 40) return 'red';
  if (score <= 65) return 'amber';
  return 'green';
}

export function getBandColor(tokens: ThemeTokens, band: Band): string {
  return { green: tokens.positive, amber: tokens.warning, red: tokens.negative }[band];
}

// Colour system 2026-12-24: every band colour now reads on a 15% tint of itself over the dark surfaces (lowest: coral
// 4.7:1), so the old solid dark-red badge is gone. Light badges stay solid elevatedSurface (white) with a tinted 1px
// border; band text on white: teal 5.4, gold 5.25, maroon 8.6.
export function getBadgeBackground(tokens: ThemeTokens, band: Band, mode: 'dark' | 'light'): string {
  if (mode === 'light') {
    return tokens.elevatedSurface;
  }
  return withAlphaHex(getBandColor(tokens, band), '26');
}

/**
 * Padding reduced by the light-theme border width, so light (bordered) and dark (borderless) badges
 * render at the same outer size.
 */
export function badgeInset(
  border: { borderWidth: number },
  paddingHorizontal: number,
  paddingVertical: number
): { paddingHorizontal: number; paddingVertical: number } {
  return {
    paddingHorizontal: paddingHorizontal - border.borderWidth,
    paddingVertical: paddingVertical - border.borderWidth,
  };
}

/** Border pairing for getBadgeBackground: tinted border in light theme, none in dark (dark look unchanged). */
export function getBadgeBorder(
  tokens: ThemeTokens,
  band: Band,
  mode: 'dark' | 'light'
): { borderWidth: number; borderColor: string } {
  if (mode === 'light') {
    return { borderWidth: 1, borderColor: withAlphaHex(getBandColor(tokens, band), '4D') };
  }
  return { borderWidth: 0, borderColor: 'transparent' };
}
