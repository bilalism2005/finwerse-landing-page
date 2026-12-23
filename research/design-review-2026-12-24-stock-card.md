# Design review: Stock Detail scores card (24 Dec 2026)

Scope: `apps/mobile/app/stock/[symbol].tsx`, `components/stock/ProbabilityCard.tsx`, `components/ui/Ring.tsx`, after the
owner's redesign requests the same day (scores card first, plain words, rank moved to the end). Evidence: owner's HAL
Short screenshot (dark theme) plus a contrast check of every new surface in both themes. Guidelines: design-review skill
(accessibility, color, typography, motion), `harness/patterns/ui-ux.md`.

## Summary

**Good.** The card now reads as sentences and passes contrast everywhere. Five smaller issues were found and fixed.

## Contrast check (WCAG; 4.5:1 small text, 3:1 large or bold text and non-text)

| Element | Dark | Light |
|---|---|---|
| Move tile big number on its tint: rise / fall / neutral | 6.07 / 3.79 (38pt bold, needs 3) / 4.46 | 5.40 / 5.29 / 5.58 |
| Move tile primary / secondary text on tint | 6.86-7.67 / 4.99-5.58 | 11.8-12.0 / 6.15-6.21 |
| Ring arc on its track (non-text, needs 3) | 3.72-11.3 | 4.51-7.02 |
| LIVE TRIAL pill text | 4.51 | 7.02 |
| Finwerse score card row divider (subtle) | **1.08** | 1.21 |

## Issues found and fixed

1. **High: row dividers and bar tracks invisible in the Finwerse score card (dark 1.08:1).** Now that the scores sit inside an
   elevated card, the subtle divider and the subtle bar track disappear. Fix: the strong divider and a canvas-coloured track.
2. **High: ring numbers can overflow with large system text.** The number sits inside a fixed-size circle. Fix:
   `maxFontSizeMultiplier={1.3}` on the ring's text (the same number is also in the sentence below, which scales fully).
3. **Medium: ring tile labels cut at two lines with large text** ("Did better than the Nifty 50"). Fix: no line limit.
4. **Medium: screen reader words differed from the screen** ("came true", "average stock" vs "it was right", "usual stock").
   Fix: the spoken sentences use the same words as the screen.
5. **Low: the loading placeholder was not announced.** Fix: `accessibilityRole="progressbar"` with a label.

## Fine as is

- Up and down are never shown by colour alone: ▲ / ▼ and the words "went up" / "went down", "better" / "worse".
- Motion: 150 ms fade on tab change, 600 ms ring fill, both instant under Reduce Motion.
- Tabs keep the 44pt-plus segmented control; each card's tabs work on their own.
- Both themes use the shared tokens; no hard-coded colours except token tints.

## Not changed (owner call if wanted)

- The ring tiles' small tick marks the usual stock, but nothing on screen says so; the sentence under it gives the number.
