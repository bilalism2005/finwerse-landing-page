# Layout audit, all mobile screens (24 Dec 2026)

Rules: new project skill `.claude/skills/layout-review` (distilled from `nextlevelbuilder/ui-ux-pro-max-skill`, MIT,
~168k stars; Apple HIG layout via `design-review`; Material 4/8-dp grid). Constants: `apps/mobile/src/theme/layout.ts`.
Also read: Anthropic's `frontend-design` skill (web visual style; not layout-specific, so not used as the base).

## What was measured (before)

| Check | Found |
|---|---|
| Card corner radius | 14 on most screens, 20 on the stock screen, 16 in chat and More: three sizes for the same thing |
| Screen side margin | 20 on most screens; Check connection 16; Login 24 (kept: its own centred sign-in column) |
| Off-grid spacing | 14 values outside the 4-pt scale (15, 11, 9, 5, 3, 30, 14 as margins) in 8 files |
| Glyph-led lines | stock scores card: ▲ / ▼ indented the move line and the loss row (fixed earlier today) |
| One-sided tile | stock scores card move tile: number left, right half empty; "4.8%" said twice |
| Twin tiles | stock ring tiles: labels of different heights, so the numbers under them sat at different heights |

## Fixed

1. **One card radius (16) everywhere**: 21 cards and boxes (Home, Health, Portfolio, Alerts, Article, Check connection,
   Impulse, News, stock screen, chat cards). Buttons and chips inside them use 12 (Health's report button, chat chips).
2. **4-pt spacing**: 14 off-scale values snapped to the nearest step (15->16, 11->12, 9->8, 5->4, 3->4, 30->32, 14->16).
3. **Check connection**: side margin 20 and card padding 16, like every other screen.
4. **Stock scores card**:
   - move tile balanced: "Went up / +4.8% / or more" on the left, the accuracy ring with "Accuracy 64%" on the right,
     both centred on one row; the number is said once;
   - ring tiles are twins: all centred, each label given two lines so "58 of 100 times" lines up across both;
   - card and tiles use the shared constants (card 16 / 16 / gap 12; tiles 12 / 12).

## Not changed (needs a screenshot or an owner call)

- Login keeps its 24 margin (a centred single column; the rule allows it as a form).
- Chat table cells keep ▲ / ▼ inside the cell (they are the direction mark in a small grid, centred).
- Layout balance can only be judged on a real screen: please send Home, Portfolio, Health, Ask AI, Alerts, News and
  More screenshots; each will be checked against the skill's section 2 and 3.
