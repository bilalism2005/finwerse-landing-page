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

// Design audit (2026-08-27, contrast values revised 2026-11-28): Health's holding
// badges and Stock Detail's momentum pill put full-opacity band-color text on a
// light alpha-tint of that same color. That works for green/amber in both themes,
// but dark theme's red/negative text (coral, #FF8582) doesn't have enough contrast
// against ANY achievable tint of itself, so dark theme's red badge/pill background
// uses a solid, darker-red literal instead (negative text on it: 5.33:1, spec/ui.md
// "Contrast audit 2026-11-28"); every other band/theme combination keeps the standard tint.
const DARK_RED_BADGE_BG = '#6E0300';

// Light theme (2026-11-28 follow-up): band-coloured text on its own alpha tint over the tan canvas
// is 3.7-3.85:1, so light badges/boxes use a solid elevatedSurface (#EEEEEE: negative 6.35,
// positive 6.41, warning 6.38) and carry the semantic cue as a 1px border at alpha 0x4D instead.
export function getBadgeBackground(tokens: ThemeTokens, band: Band, mode: 'dark' | 'light'): string {
  if (mode === 'light') {
    return tokens.elevatedSurface;
  }
  if (band === 'red') {
    return DARK_RED_BADGE_BG;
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
