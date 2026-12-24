// Layout constants (.claude/skills/layout-review, 2026-12-24): one 4-pt spacing scale, one gutter, one card and one
// tile spec, one radius scale. Use these instead of new numbers.
export const SPACE = { xs: 4, sm: 8, md: 12, lg: 16, xl: 20, xxl: 24, xxxl: 32, huge: 40 } as const;

export const GUTTER = 20;            // screen side margin, every screen
export const CARD_GAP = 16;          // between cards
export const SECTION_GAP = 24;       // above a section title

export const RADIUS = { tile: 12, control: 12, card: 16, pill: 999 } as const;

export const CARD = { padding: 16, radius: RADIUS.card, gap: 12 } as const;
export const TILE = { padding: 12, radius: RADIUS.tile } as const;
