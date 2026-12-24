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

## Second pass, from the owner's screenshots (Ask AI, Home, Portfolio, Health, stock)

| Screen | Found | Fixed |
|---|---|---|
| Portfolio card | "Invested ₹21,106" wrapped alone; buttons of three widths huddled right; ISO dates; ALL-CAPS tags | three equal stat columns; equal-width buttons across the row; "1 Dec 2026"; "Short" / "Held" pills |
| Health | "−8 / 100" on a −100..100 score; jargon labels; no card round the score; Title Case headings | "scale −100 to 100"; one score card; plain names with band words; sentence case |
| Ask AI table | "58/100 true", "beat · avg 50" (different from the stock screen); faint dividers | own Accuracy row in %; "others 50"; visible dividers |
| Home | rows aligned; number, name, bar and score on clean columns | no change |
| Stock | screenshot predates the balanced move tile (update 52f20766) | see first pass |

Open: Health says 100% "Unknown" sector for the owner's holdings (data, not layout: sector missing for TASTYBITE and
AYMSYNTEX); Ask AI's plain-text view and accessibility text still say "came true N in 100" (API wording).
