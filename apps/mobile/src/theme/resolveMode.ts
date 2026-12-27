// Pure: which light/dark to draw for a saved appearance choice (spec/ui.md "More fixes", 2026-12-27).
export type ThemeMode = 'system' | 'light' | 'dark';
export type ResolvedMode = 'light' | 'dark';

/** 'system' follows the phone; when the phone reports nothing, light. An unknown saved value also falls back to light. */
export function resolveMode(mode: unknown, scheme: string | null | undefined): ResolvedMode {
  if (mode === 'dark' || mode === 'light') return mode;
  return scheme === 'dark' ? 'dark' : 'light';
}
