// Shared theme token definitions for apps/mobile.
// Source of truth: spec/ui.md -> "Colour system 2026-12-24" (owner: "colours aren't good; look professional").
// Deep slate surfaces, one calm blue accent, and band colours chosen to stay apart for colour-blind readers
// (teal-green / gold / coral in dark, deep teal / dark gold / maroon in light; dataviz validator: worst
// colour-blind gap 12.5 dark, 10.1 light, normal-vision gap >= 15). Every text token reaches 4.5:1 on canvas,
// elevatedSurface and secondarySurface in both themes (lowest: light warning 4.72). Before changing any hex,
// recompute all three surfaces in both themes and re-run the validator (research/colour-system-2026-12-24.md).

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
  canvas: '#0E1116',
  elevatedSurface: '#171C23',
  secondarySurface: '#202731',
  dividerSubtle: '#262E39',
  dividerStrong: '#323C49',
  textPrimary: '#E8ECF1',
  textSecondary: '#A9B2BE',
  textTertiary: '#939DAA',
  accent: '#6EA8FF',
  onAccent: '#0B1220',
  positive: '#22C3B0',
  negative: '#F26D4F',
  warning: '#F2C230',
};

export const lightTheme: ThemeTokens = {
  canvas: '#F3F5F8',
  elevatedSurface: '#FFFFFF',
  secondarySurface: '#EDF0F4',
  dividerSubtle: '#E2E6EC',
  dividerStrong: '#C9D0DA',
  textPrimary: '#0F141A',
  textSecondary: '#475262',
  textTertiary: '#566173',
  accent: '#1F5FD1',
  onAccent: '#FFFFFF',
  positive: '#08736A',
  negative: '#8F1D1D',
  warning: '#876500',
};

