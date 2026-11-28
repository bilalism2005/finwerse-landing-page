// Shared theme token definitions for apps/mobile.
// Source of truth: spec/ui.md → "Theming — Light Mode" (light) and
// "Design System — Mobile Redesign" (dark). Pure data, no React.
//
// Contrast values: spec/ui.md -> "Contrast audit 2026-11-28" (supersedes the
// earlier 2026-08-27 audit claim). Every text token must reach 4.5:1 on canvas,
// elevatedSurface and secondarySurface in both themes, except dark `negative`
// on secondarySurface (3.72:1, waived: large/non-text only -- small dark-theme
// negative text must sit on canvas or elevatedSurface). Before changing any hex,
// recompute all three surfaces in both themes (re-runnable script: spec/ui.md).

export interface ThemeTokens {
  canvas: string;
  elevatedSurface: string;
  secondarySurface: string;
  dividerSubtle: string;
  dividerStrong: string;
  textPrimary: string;
  textSecondary: string;
  textTertiary: string;
  accent: string;
  onAccent: string;
  positive: string;
  negative: string;
  warning: string;
}

export const darkTheme: ThemeTokens = {
  canvas: '#222831',
  elevatedSurface: '#393E46',
  secondarySurface: '#474B53',
  dividerSubtle: '#3E434B',
  dividerStrong: '#4D5258',
  textPrimary: '#EEEEEE',
  textSecondary: '#C9CDD3',
  textTertiary: '#B8BCC2',
  accent: '#00CED7',
  onAccent: '#222831',
  positive: '#B8F35A',
  negative: '#FF8582',
  warning: '#FFB84D',
};

export const lightTheme: ThemeTokens = {
  canvas: '#D8C9A7',
  elevatedSurface: '#EEEEEE',
  secondarySurface: '#F7F4EC',
  dividerSubtle: '#E2D9C2',
  dividerStrong: '#C7B891',
  textPrimary: '#211F17',
  textSecondary: '#524C39',
  textTertiary: '#5A533E',
  accent: '#4B5824',
  onAccent: '#EEEEEE',
  positive: '#305F39',
  negative: '#953630',
  warning: '#7B4A1B',
};
