---
name: layout-review
description: Spacing, alignment, symmetry and card/container rules for finwerse's apps/mobile (and apps/web once wired). Use with design-review for any UI change or layout audit, when a screen "looks off", or when building a new card, tile, list row or screen. Gives exact numbers (4-pt spacing scale, gutters, card and tile specs, radius scale) and the alignment and symmetry checks to run.
---

# Layout review (finwerse)

Built 2026-12-24 for the owner's request "best container, card formats, spacing, alignment and symmetry".
Sources, distilled (not copied): `nextlevelbuilder/ui-ux-pro-max-skill` (MIT; its Layout, Touch and Visual-quality rules:
`spacing-scale`, `touch-spacing`, `elevation-consistent`, `visual-hierarchy`, `content-jumping`, `number-tabular`),
Apple HIG Layout (this repo's `design-review` skill, `references/hig/layout.md`) and Material Design's 4/8-dp grid.
`harness/patterns/ui-ux.md` wins on any disagreement. Values live in `apps/mobile/src/theme/layout.ts`; use the
constants, not new numbers.

## 1. Numbers

| Thing | Value |
|---|---|
| Spacing scale | 4, 8, 12, 16, 20, 24, 32, 40 (multiples of 4). 2 and 6 only inside small parts (badge, chip, icon offsets). |
| Screen side margin (gutter) | 20 on every screen (chat bubbles may use 16 inside the list) |
| Space between cards | 16 |
| Space between sections (title + its cards) | 24 above the section title, 12 under it |
| Card | `elevatedSurface`, radius 16, padding 16, children `gap` 12 |
| Tile (inside a card) | `secondarySurface`, radius 12, padding 12 |
| Chip / small pill button | radius 12; status pill and badge radius 999 |
| Input, button | min height 48, radius 12 |
| Touch target | at least 44 x 44, at least 8 between two targets |
| Nested corners | inner radius = outer radius minus the gap between them (card 16, padding 4 -> inner 12) |

## 2. Alignment

- **One left edge per container.** Every text line, number and tile in a card starts at the card's inner padding.
  Never start a line with a glyph (▲, ▼, •, emoji): its side bearing indents the line. Use a word or the +/- sign, or
  put the glyph in its own fixed-width box.
- **Numbers line up.** `fontVariant: ['tabular-nums']`; in a row, the label is left and the number right.
- **Baselines.** Text of different sizes on one row aligns on its baseline (`alignItems: 'baseline'`), or the row
  aligns to the bottom of the bigger text.
- **No orphans.** A title that wraps one short word onto a second line gets more width (move the badge above it) or
  a shorter wording.

## 3. Symmetry and balance

- **Side-by-side tiles are twins:** same width (`flex: 1`), same order of parts, same padding, and labels given the
  same number of lines (`minHeight` of two lines) so the numbers under them line up across the row.
- **A tile with one big number and empty space on the right is unbalanced.** Put its second fact (a ring, a
  comparison) on the right, so left and right carry weight.
- **Centred or left, not both.** A tile is either all centred (twin grid tiles, empty states) or all left; never a
  centred number above a left label.
- Equal outer spacing on both sides of every container; no element closer to one card edge than the other.

## 4. Hierarchy and rhythm

- One headline per card (17/700), one big number per tile (28-40/800), labels 13-15, captions 12-13.
- Tighter space inside a group (4-8), looser between groups (12-16), loosest between sections (24).
- Reserve space for content that loads late (fixed-height placeholder) so the screen does not jump.

## 5. How to audit

1. Grep the screen's styles for off-scale numbers (`padding|margin|gap|borderRadius: <n>`), card radius and padding,
   and the screen gutter; list each deviation with `file:line`.
2. Read each card top to bottom: is every line on the left edge? is any twin row unequal? is any tile one-sided?
3. Check touch sizes and the 8 gap between targets.
4. Fix with the constants in `src/theme/layout.ts`; rerun the surface's tests; ask the owner for screenshots,
   since only a real screen shows wrapping and balance.
