# Design and motion review: Finwerse mobile, 23 Dec 2026

For the owner. Method: the `design-review` skill (Apple HIG principles, adapted for React Native / Expo), with
`harness/patterns/ui-ux.md` taking precedence. Evidence: the owner's screenshots from 23 Dec (chat answers for Belrise,
Mold-tek, Unilever, Vodafone Idea, Airtel, Best stocks and Deeper analysis; the HAL stock page; Home with "Couldn't
refresh"; the startup spinner), the current code, and contrast ratios computed from the theme tokens (WCAG formula).

Scope note: Ask AI, Home, Stock Detail and startup were reviewed in depth (they changed this week). Portfolio, Portfolio
Health, Alerts, Impulse Analyzer, Market News, More and Login have not changed since the full audit of 22 Dec and had a
lighter code check only.

## Summary

**Rating: Needs work.** The chat answers are now short and visual, and most colours pass contrast. One new critical
contrast bug (the scores-card tiles), a wrong score scale on the stock page, mixed band words across screens, and a
blank startup screen are the main issues. Motion is mostly respectful of Reduce Motion; the weak spots are loaders with
no context and the new jump buttons.

## Critical (fix first)

### C1. Scores-card tiles: "58/100 came true" is nearly invisible (1.95 : 1)
- **What:** the line under the move in each tile (chat) uses a text style with no colour, so Android draws it black on the
  dark card. Measured 1.95:1. Visible in the Vodafone Idea and Unilever screenshots as dark bold text.
- **Why:** *Accessibility: text up to 17 pt needs at least 4.5:1.*
- **Fix:** `FactList.tsx` ProbTiles: give that line `color: tokens.textSecondary` (7+ : 1 on the card). One line.

### C2. Stock page says "70 / 100" for a score that runs from -100 to 100
- **What:** the hero score shows "/ 100"; a score of -30 would read "-30 / 100".
- **Why:** *Honesty (ui-ux.md): never blur what a number means;* every other screen says "-100 to 100".
- **Fix:** drop "/ 100", or show a small "of -100 to 100" caption like the chat tiles.

### C3. "Weak" scores are labelled "Building" in search results and Home rows
- **What:** `src/search/rowLabel.ts` labels every non-green score "Building" (so 20, a weak score, says Building), while
  the chat and stock page say Weak / Okayish / Strong. Home showed LODHA 65 "Building" next to the chat's "Okayish".
- **Why:** *Color > "Avoid using the same color (and label) to mean different things"*; the platform rule says the bands
  render identically everywhere; the owner's plain-language rule fixed the words as Weak / Okayish / Strong.
- **Fix:** use the shared band word (Weak / Okayish / Strong) in `rowLabel.ts`.

## High

### H1. Startup: a blank screen with a small spinner and no words
- **What:** the 12:14 screenshot: an empty canvas and a lone spinner for many seconds.
- **Why:** *Loading: "Show something as soon as possible... clearly communicate that content is loading."*
- **Fix:** show the app mark and "Opening Finwerse..." (and after 8 s, the saved screen opens anyway, which is now coded).

### H2. Stock page header shows only the ticker and "· NSE"
- **What:** "HAL · NSE"; the company name is missing (and on some loads the line starts with "· NSE").
- **Why:** *Layout: put the most important information first;* users identify stocks by name.
- **Fix:** "Hindustan Aeronautics Limited" as the title, "HAL · NSE" under it.

### H3. Chat: a limits line about news appears when no news is shown
- **What:** Mold-tek / Unilever / Vodafone answers end with "Live news could not be refreshed now..." although the answer
  has no news card.
- **Why:** *Feedback: match the significance of the information to the way it's delivered;* ui-ux.md "no
  dual-representation" and the owner's "only material limits" rule.
- **Fix:** add that sentence only when a news block is in the answer.

### H4. Chat: the full scores card is incomplete (beat most / beat Nifty missing)
- **What:** see `research/ask-ai-review-2026-12-23.md`. The tiles show only the move; the other model numbers are nowhere.
- **Why:** *Charting data: keep a chart simple, but let people choose when they want details;* here the details cannot be
  reached at all.
- **Fix:** the 3 x 3 scores card (periods across; move, beat most, beat Nifty down), each cell marked better / worse than
  the average stock with an arrow and word, not colour alone.

### H5. Chat: three solid dark-red tiles dominate a weak stock's answer
- **What:** Vodafone Idea / Mold-tek: three large dark-red blocks at the top. Red reads as an alarm, and most stocks are
  weak most days, so most answers open with an alarm.
- **Why:** *Color: use color sparingly and consistently; reserve strong color for what needs attention.*
- **Fix:** the dark theme's red tile uses the card colour with a red border and red band word (like the light theme
  already does); keep solid fills for Strong only, or for none.

## Medium

- **M1. Company numbers repeat "As of 30 Nov 2026" on every row** (Vodafone deeper answer, 9 times). Put the date once in
  the caption; show a row date only when it differs. (*Typography / layout: reduce repetition.*)
- **M2. Odd company figures are shown as facts:** "ROE 0%", "Debt to equity 99". Zero and outlier values that mean "not
  reported" should be hidden like PE 0 now is, or flagged "not reported".
- **M3. "Assuming you mean <Company>" comes after the answer line.** It belongs before it (or as a small line under the
  question), so a wrong match is noticed before reading the numbers. (*Generative AI: set expectations; minimise
  unexpected outcomes.*)
- **M4. Scores-card tiles wrap "Rank 1,422 of 2,014" onto two lines** in narrow tiles. Show "#1,422" with "of 2,014" in
  the caption once.
- **M5. Chips stack one per line** and take a third of the screen on long answers. Let them wrap in rows, two or three
  per line; keep at most three.
- **M6. Home search rows cap text growth at 160%** (`maxFontSizeMultiplier={1.6}`). Acceptable, but check that the
  largest system text size still shows the ticker and score without clipping. (*Accessibility: support larger text.*)

## Low

- **L1.** Jump buttons: the border is 1.9:1 against the canvas; the arrow itself is clear (7:1), so it passes, but a
  slightly stronger border would help them read as buttons in daylight.
- **L2.** "Show as plain text" is useful but sits between the chips and the feedback thumbs; move it next to the thumbs.
- **L3.** The stock page "Strong momentum" pill uses a different word set from the band words; keep one vocabulary.

## Motion and animation

| Area | Finding | Guideline | Fix |
|---|---|---|---|
| Startup | blank screen + spinner, no context | *Loading: show something as soon as possible* | app mark + "Opening Finwerse..." (H1) |
| Pull to refresh (Home, stock page) | loaders that never stopped (now capped at 45 s) | *Motion: let people cancel; never fake progress* | done; also show "Couldn't refresh" on the stock page, as Home does |
| Chat jump buttons | scroll animates even with Reduce Motion on | *Motion: make motion optional* | use the chat's `useReduceMotion` and jump without animation when it is on |
| Chat "thinking" indicator | respects Reduce Motion (`StatusIndicator`) | good | keep |
| Score tab change, segmented control, bars, sheets | 150 ms fades, all check Reduce Motion | good: *brevity and precision* | keep |
| Screen transitions | slide from right; plain fade with Reduce Motion | good | keep |
| Scores card / ranked list appear | blocks pop in at once after the opening line | acceptable; a 150 ms fade per block (off with Reduce Motion) would feel smoother | optional |
| Haptics | segmented control, saved holdings and alerts only | good: *one haptic per event, paired with a visible change* | add a light haptic when a chat chip is tapped (optional) |
| Spinners in chat | "Thinking..." with a label | good: *communicate what is loading* | keep |

## Positive notes

- The chat answers are now short and scannable: one opening line, tiles, bars, one footer.
- All theme text colours pass 4.5:1 on their surfaces in both themes; the scores-card move colours pass (rise 8.2:1,
  fall 4.6:1 dark; 6.4:1 light).
- Band colours always come with a word (Weak / Okayish / Strong) in the chat, so colour is never the only signal.
- Reduce Motion is honoured almost everywhere, and the app adapts with large text (tiles stack, rows wrap).
- Feedback thumbs and "Show as plain text" give users control over AI output (*Generative AI: let people share feedback*).

## Fix order

1. C1 (tile text colour), C2 (score scale), C3 (band words): small, user-visible, today.
2. H3 (news limit only with news), H5 (calmer red tiles), H2 (company name on stock page), H1 (startup context).
3. H4 together with the full 3 x 3 scores card (the Ask AI review's step 1).
4. M1-M5, then motion: jump buttons honour Reduce Motion, "Couldn't refresh" on the stock page.
