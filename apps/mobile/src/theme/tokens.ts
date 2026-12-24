// Shared theme token definitions for apps/mobile.
// Source of truth: spec/ui.md -> "Colour system 2026-12-24" (owner: "colours aren't good; look professional").
// Deep slate surfaces, one calm blue accent, and band colours chosen to stay apart for colour-blind readers
// (deep teal / dark gold / maroon in light; the same hues lifted in dark; dataviz validator: worst colour-blind gap
// 8.9 dark, 10.1 light, normal-vision gap >= 15). Every text token reaches 4.5:1 on canvas, elevatedSurface and
// secondarySurface in both themes, and band text on its own 15% tint (lowest: light warning 4.72, dark red tint 4.56). Before changing any hex,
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

// Dark (owner 2026-12-24, later): "use the same colours as the light mode, switch their proportions". Every dark colour
// is the light colour's own hue and chroma (OKLCH) with only its lightness raised to the least that reads on the dark
// surfaces; the neutrals are the light canvas's cool grey-blue at dark lightness. Gold is lifted above red (in light,
// maroon is darker than gold) so the two stay apart for colour-blind readers.
export const darkTheme: ThemeTokens = {
  canvas: '#0C1015',
  elevatedSurface: '#161A20',
  secondarySurface: '#1F2329',
  dividerSubtle: '#22272D',
  dividerStrong: '#31363D',
  textPrimary: '#E6ECF5',
  textSecondary: '#A2AEC1',
  textTertiary: '#8C98AC',
  accent: '#5391FF',
  onAccent: '#0C1015',
  positive: '#49A197',
  negative: '#E46D64',
  warning: '#DDB968',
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

