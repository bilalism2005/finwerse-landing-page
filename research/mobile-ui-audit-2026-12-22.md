# Mobile app: worst-case data and animation audit (2026-12-22)

Scope: every screen of `apps/mobile`: Login, Home, Stock detail, Portfolio (and its Add / Sell / Edit pop-ups), Health,
Ask AI (chat and its answer cards), Alerts, Impulse Analyzer, Market News, Article, More, and the tab bar.
Method: Emil Kowalski's `break-ui` (feed each screen realistic worst-case data) and `improve-animations` with the React
Native rules of `animate-expo` (github.com/emilkowalski/skills, MIT). Read from the code; **not run on a phone**.
Items marked "device" need a real phone to confirm. Nothing has been changed yet.

Severity: **Broken** = wrong data shown or an action that doesn't work; **Ugly** = readable but visibly wrong;
**Fragile** = fine today, one realistic step from breaking. For animation: **High** = feel-breaking, **Medium** =
noticeably off, **Low** = polish.

## Part 1. What breaks with real-world data

| # | Severity | Screen | Worst case | What happens | Fix (where) |
|---|---|---|---|---|---|
| 1 | Broken | Stock detail | Tap the star, leave, come back | The watchlist star is only remembered while the screen is open (`useState(false)`), so "Added to watchlist" is lost | Save it (a watchlist table or local storage), or hide the star until it works. `app/stock/[symbol].tsx:72` |
| 2 | Broken | Portfolio card, Sell pop-up | Average buy price ₹1,235.50 | Shown as **₹1,236**: the portfolio formatter rounds every amount to whole rupees, prices included | Show paise for prices, whole rupees only for totals. `components/portfolio/shared.ts:4` |
| 3 | Broken | Portfolio card | A holding with no purchase date | Says **"Bought: Today"**, which is not true | Show "Date not set". `components/portfolio/HoldingCard.tsx:90` |
| 4 | Broken | Portfolio card | A holding with no holding period | Silently shown as **MEDIUM** | Show "Period not set". `HoldingCard.tsx:81` |
| 5 | Ugly | Impulse Analyzer | 2 trades / 1 trade | "2 **trade(s)** analyzed"; "1 **Shares**" | Proper singular/plural. `app/impulse.tsx:346`, `:373` |
| 6 | Ugly | Impulse Analyzer | Prices 1234.5678, 24500 | Raw: "₹1234.5678 → ₹24500" (no grouping, too many decimals) | Use the shared formatter. `app/impulse.tsx:391`, `:405` |
| 7 | Ugly | Sell pop-up | Price 1234.5 | "Sell 10 shares of X at ₹1234.5?" and "Avg Buy: ₹1235.5" raw | Same formatter. `components/portfolio/SellHoldingModal.tsx:123`, `:156` |
| 8 | Ugly | Alerts | Any alert | "RELIANCE crossed above 40 on **short technical**." Raw internal words | "RELIANCE's Short-term Technical score went above 40." `app/alerts.tsx:305`, `:325` |
| 9 | Ugly | Health | A holding with no score | "Tech: **N/A**" here, "Not Available" on the stock screen | One plain wording everywhere. `app/(tabs)/health.tsx:112` |
| 10 | Ugly | Portfolio card | Quantity 12500 | "Qty 12500" (no grouping) | Group digits. `HoldingCard.tsx:49`, `:60` |
| 11 | Fragile | Portfolio card | Average price 0 | Profit shows "(0%)", a made-up number | Show "—". `HoldingCard.tsx:69` |
| 12 | Fragile | Whole app | Three different rupee formatters | Portfolio rounds, Impulse has its own, chat keeps paise and groups by hand; the two that use the phone's `toLocaleString('en-IN')` may print 1,234,567 instead of 12,34,567 on Android (device) | One shared formatter, the chat one (`src/chat/blocks.ts:113`), used everywhere |
| 13 | Fragile | Stock detail, Article, Alerts headers | Back and star buttons | 38×38 points with no extra tap area, below the 44-point minimum | `hitSlop={6}`. `app/stock/[symbol].tsx:269`, `app/article/[id].tsx:190`, `app/alerts.tsx:376` |
| 14 | Fragile | Stock detail | Overall score missing | `Math.round(null)` shows **"0 / 100"** as a real score | Show "Not available". `app/stock/[symbol].tsx:190` |

### Decisions for you
- **Watchlist star (#1):** build saving now, or hide the star until then? I'd hide it: a control that forgets is worse than none.
- **Prices vs totals (#2):** paise on per-share prices (₹1,235.50), whole rupees on totals (₹12,35,500)? Recommended.
- **Alert sentence (#8):** the plain-English rule says "Short-term Technical score went above 40". OK?

### What already holds up
- **Home:** long company names limited to 2 lines, text size capped, loading, empty and error states, and a stale-data note.
- **Ask AI answer cards:** comparison tables switch to stacked cards when the screen is narrow or text is large; long names shrink instead of pushing values off.
- **Stock and Health:** missing sub-scores show "Not Available" instead of 0.
- **Portfolio buttons:** 44-point minimum height.

## Part 2. Animation audit

The app animates very little, which is the right default for a data app. Findings:

| # | Severity | Where | Finding | Fix |
|---|---|---|---|---|
| A1 | **High** | Tab bar, `components/navigation/CustomTabBar.tsx:87` | While you swipe between tabs, the tab bar re-renders on **every frame** (`setState` from the pager's position listener). That is the top cause of stutter on mid-range Android | Drive the icon colour and dot with an animated value (interpolate the pager's `position` directly in an `Animated.View`), no React state per frame |
| A2 | Medium | Add / Sell / Edit holding pop-ups and the chat feedback sheet (`AddHoldingModal.tsx:172`, `EditHoldingModal.tsx:112`, `SellHoldingModal.tsx:132`, `FeedbackSheet.tsx:16`) | The dark backdrop **slides up together with the sheet** (`transparent` + `animationType="slide"`), so the whole screen appears to rise instead of dimming | Backdrop fades, sheet slides: `animationType="fade"` with the sheet entering via Reanimated `translateY` (spring `{ duration: 300, dampingRatio: 0.8 }`), or a form-sheet route |
| A3 | Medium | Every pressable (Pressable `pressed` styles, 33 `TouchableOpacity` in Login, Impulse, News) | Press feedback is an instant opacity jump (to 0.7, or TouchableOpacity's default 0.2), different per screen | One press style: scale 0.97 + slight opacity in 120 ms ease-out, `Easing.bezier(0.23, 1, 0.32, 1)`, shared by all buttons |
| A4 | Low | Old chat screen typing dots, `app/(tabs)/chat.tsx:33-50` | Ignores Reduce Motion (the new chat's dots respect it) | Only matters while the old chat is the fallback; same fix as `StatusIndicator.tsx` |
| A5 | Low | Swipeable tabs | The skill's rule is "tabs never slide". Swipe-between-tabs was a deliberate decision (spec/ui.md, "Tab Navigation — Swipe Gestures"), so this is noted, not reported | Nothing |
| A6 | Low (device) | iPhone 120 Hz | `CADisableMinimumFrameDurationOnPhone` is not in `app.json`; recent Expo versions may set it already | Confirm on an iPhone 13 Pro or newer, add it if needed |

Already right: the chat typing dots use opacity on the native thread and switch off under Reduce Motion; the tab pager's
animation respects Reduce Motion while keeping the swipe; screen pushes use the platform's own transition.

### Missed opportunities (at most 4)
1. **Haptics** (`expo-haptics` is not installed): a light tap when a holding is recorded or sold, or an alert is saved; a selection tick on the Short / Medium / Long control.
2. **Score changes teleport:** switching Short / Medium / Long on Stock and Health swaps the number instantly. A 150 ms fade, with no movement, would show that the value changed.
3. **The new score cards** (coming next) should use one gentle entrance for the whole card, not per-number.
4. Pull-to-refresh exists only on News; Home and Portfolio would use the same native control.

## Fixed (2026-12-22, owner: "fix all")
- #1 watchlist star hidden on Stock detail until it is saved somewhere.
- #2, #6, #7, #10, #12 one formatter for the whole app, `apps/mobile/src/format/money.ts`: Indian grouping by hand (no
  `toLocaleString`), paise on per-share prices (₹1,235.50), whole rupees on totals and profits (₹12,35,500), grouped
  counts (12,500), plurals ("1 trade", "2 trades", "1 share"). Portfolio, Sell pop-up, Impulse and chat all use it.
- #3 "Bought: date not set"; #4 "PERIOD NOT SET"; #11 no made-up "(0%)".
- #8 alerts: "RELIANCE's Short-term Technical score went above 40." / "When the Short-term Technical score goes above 40".
- #9 "Not available" on Health, same as elsewhere.
- #13 `hitSlop={6}` on the 38-point back buttons (Stock, Article, Alerts).
- #14 a missing overall score shows "The score for this stock is not available yet." instead of "0 / 100".
- A1 tab bar: icon tint and dot cross-fade from the pager's position with an animated opacity; no React re-render per drag frame.
- A2 Add / Sell / Edit holding and chat feedback pop-ups: the backdrop fades, only the panel slides up
  (`components/ui/SheetEnter.tsx`, 280 ms iOS sheet curve, off under Reduce Motion).
- Not done: A3 (one press style, part of the motion pass), A4 (old chat dots, only while it is the fallback), A6 (needs an iPhone).
