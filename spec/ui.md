# UI

## UI Type

Two clients, both built to consume the same `apps/api` REST surface via `packages/shared` (Supabase client + `AuthContext`): a web dashboard (`apps/web`, React + Vite + Tailwind, React Router) and a mobile app (`apps/mobile`, Expo SDK 57 + `expo-router`).

**Confirmed 2026-08-23 (drift audit) — only `apps/mobile` actually calls `apps/api` today.** `apps/web` is a deliberate static-data prototype: every page renders from `lib/dummyData.ts`, with zero `fetch`/`axios` calls anywhere in `apps/web/src` and no backend URL configured in `.env.example`. This is intentional (confirmed with the user) — `apps/web` is UX/visual design work, not yet wired up, and wiring it is **not currently a priority**; do not "fix" this without being explicitly asked. `README.md`'s "mobile is the least mature app" line refers to UI polish, not backend integration — mobile's integration is the more complete of the two. See `spec/roadmap.md` → Build Status for the full per-feature, per-surface table.

## Tech Stack

- **Web:** React + Vite + Tailwind, `react-router-dom`. No state library — confirmed no Zustand usage anywhere in `apps/web` (2026-08-23); each page holds its own local `useState` over the imported dummy data.
- **Mobile:** Expo SDK 57, `expo-router` (file-based routing, `(auth)`/`(tabs)` groups), Zustand for state — one store per feature (`chatStore`, `healthStore`, `portfolioStore`, `alertsStore`, `analyzerStore`, `sentimentStore`, `appStore`), each backed by the real `apps/api` via `src/api/client.ts` (`axios`).

## Design System — Mobile Redesign (in progress, started 2026-08-25)

`apps/mobile` is adopting a full visual redesign, screen by screen, from an approved Claude Design prototype ("Finwerse Interactive Prototype," governing doc `00_MASTER_DESIGN_PROMPT.md`). This section is the **authoritative token reference** for that redesign — every screen spec touched by this initiative points back here instead of restating values. Screens not yet reached by the redesign keep their existing implementation and are **not** expected to match these tokens yet (see per-screen status in "Views / Screens (mobile)" below).

### Layout pass 2026-12-24 (owner screenshots; `.claude/skills/layout-review`)

- Cards 16 radius / 16 padding, tiles 12 / 12, 20 side margin, 4-pt spacing (`apps/mobile/src/theme/layout.ts`).
- **Portfolio holding card:** header = ticker, then a period pill ("Short") and a Held / Sold pill on the right; three equal stat columns, label over value (held: Qty, Avg price, Invested; sold: Sold qty, Sale price, Profit / loss with sign and %); one date line "Bought 1 Dec 2026 · Sold 18 Dec 2026" above a thin divider; action buttons of equal width across the row ("Mark as sold", "Edit", "Delete").
- **Portfolio health:** the gauge, "scale −100 to 100" (the old "/ 100" was wrong for a −100..100 score), "Helping" / "Holding back" (were Green / Red Score) and the three parts sit in one score card; parts renamed Price trend / Company finances / News mood with the band word ("Weak −20"); "Your mix" / "Even mix (10 sectors)"; section titles "What's holding it back" and "Each holding's effect"; holding line "96.5% of portfolio · Price trend −19 · Finances 14".
- **Ask AI scores table:** rows Move, Accuracy (58%), Beat most stocks, Beat the market, Rank of N today; comparison cells show "others 50" (was "beat · avg 50"); visible dividers.

### Colour system 2026-12-24 (owner: "colours aren't good; look professional") — supersedes every palette value below

Authoritative values: `apps/mobile/src/theme/tokens.ts`. The 13-role structure is unchanged; only values move. Deep slate surfaces, one calm blue accent, and band colours picked to stay apart for colour-blind readers (the old lime / cyan / coral read as neon, and lime against coral was hard to tell apart for red-green colour blindness).

| Role | Dark | Light |
|---|---|---|
| Canvas | `#0C1015` | `#F3F5F8` |
| Elevated surface (cards) | `#161A20` | `#FFFFFF` |
| Secondary surface (tiles, tab track) | `#1F2329` | `#EDF0F4` |
| Divider subtle / strong | `#22272D` / `#31363D` | `#E2E6EC` / `#C9D0DA` |
| Text primary / secondary / tertiary | `#E6ECF5` / `#A2AEC1` / `#8C98AC` | `#0F141A` / `#475262` / `#566173` |
| Accent / on-accent | `#5391FF` / `#0C1015` | `#1F5FD1` / `#FFFFFF` |
| Positive (Green band) | `#49A197` | `#08736A` |
| Warning (Amber band) | `#DDB968` | `#876500` |
| Negative (Red band) | `#E46D64` | `#8F1D1D` |

Checks (2026-12-24): every text role is at least 4.5:1 on canvas, elevated and secondary in both themes (lowest: light warning 4.72, dark tertiary 5.48, dark negative 5.07); on-accent 7.76 dark / 5.81 light. Band trio through the dataviz validator (`--pairs all`): worst colour-blind gap 12.5 dark / 10.1 light (target 8), normal-vision gap 20.9 / 15.2 (floor 15); the only flag is the categorical lightness band, which does not apply to status colours. A 15% tint of any band colour over the dark card keeps that colour's text readable (coral 4.7:1), so the old solid dark-red badge literal is retired. The band colours always come with a word (Weak / Okayish / Strong) or an arrow, never colour alone. Health's sector bar uses the dataviz skill's validated categorical order (blue, orange, aqua, yellow, magenta, green, violet, red), stepped per theme. The app icon / splash background (`app.json`) moves to `#0E1116` and needs a new store build to show; everything else ships as an app update. Full numbers: `research/colour-system-2026-12-24.md`.

**Dark mode rebuilt from the light colours (owner, same day: "the light mode looks good, not the dark; use the same colours, switch their proportions").** Each dark colour is its light twin's hue and chroma (OKLCH) with only the lightness raised to the least that reads on the dark surfaces (and on its own 15% badge tint); neutrals are the light canvas's cool grey-blue at dark lightness. Gold sits lighter than red in dark (the reverse of light, where maroon is darkest) so the pair stays apart. Checks: all text at least 4.5:1 on all three dark surfaces and on badge tints (lowest 4.56); band trio colour-blind gap 8.9, normal-vision 18.4.

### Palette source — replaced 2026-08-25 (Color Hunt `222831-393e46-00adb5-eeeeee`)

**Superseded:** the dark theme originally shipped with an internally-designed near-black/lime palette (`#090B0A` canvas, `#C7FF3D` lime accent, etc. — see git history for the exact prior values). That palette is now **replaced in full** by a 4-color Color Hunt source palette the user supplied: [colorhunt.co/palette/222831393e4600adb5eeeeee](https://colorhunt.co/palette/222831393e4600adb5eeeeee) — `#222831` (rich navy-black, darkest, dominant), `#393E46` (deep charcoal), `#00ADB5` (vibrant teal), `#EEEEEE` (soft light gray). This is a values-only replacement — the 12-role structure, the token mechanism (`ThemeTokens` interface, `darkTheme`/`lightTheme` objects — see "Theme mechanism" below), and every screen's presentation logic are unchanged; only the dark theme's own color values move. `apps/mobile/src/theme/tokens.ts`'s `darkTheme` object is the code file this maps onto (not touched by this spec pass — a follow-up implementation edit, per the same "spec first, code second" split every other capability in this repo follows).

**Direct mappings (2 of 4 colors are obvious 1:1 fits):**
- **Canvas background ← `#222831`** — the darkest, dominant color in the source palette; natural fit for the background role, replacing `#090B0A`.
- **Elevated surface ← `#393E46`** — the second color, visibly lighter than Canvas; natural fit for the surface role, replacing `#131613`.

**Derived (no direct source color; computed to preserve the existing theme's internal relationships, WCAG contrast ratios recomputed against the new Canvas/Elevated, not eyeballed):**

- **Secondary surface `#474B53`** — no 3rd neutral was supplied. Derived as a step lighter than Elevated, sized proportionally to the old theme's own Elevated→Secondary step (old theme: Elevated `#131613`→Secondary `#191D19` is a modest per-channel lightening, ≈1.07:1 contrast against Elevated). Applying the same proportional step to the new Canvas→Elevated delta gives `#474B53` — contrast ≈1.23:1 against Elevated (`#393E46`), ≈1.70:1 against Canvas (`#222831`): same "barely-there nested surface" character as the original, in the same cool navy-gray family (B>G>R channel ordering, matching Canvas/Elevated's own hue lean).
- **Divider (subtle) `#3E434B`** — derived by matching the old theme's subtle-divider-vs-Elevated contrast ratio almost exactly (old: ≈1.08:1 against Elevated `#131613`; new: ≈1.08:1 against Elevated `#393E46`, verified by direct computation, not just visual proximity). Against Canvas, new is ≈1.49:1 (old was ≈1.17:1) — a touch more visible against the raw background than the original, acceptable since dividers in this UI mostly sit on card/Elevated surfaces, not bare Canvas.
- **Divider (stronger) `#4D5258`** — derived the same way, targeting the old theme's stronger-divider-vs-Elevated ratio (old ≈1.32:1; new ≈1.36:1, close match) while staying visibly more separated from Canvas than the subtle divider (≈1.88:1 vs Canvas, vs the subtle divider's ≈1.49:1) — preserves the subtle/stronger step relationship the old theme had.
- **Text secondary `#9EA2A8`** — derived from the same step-down ratio the old theme's own Text primary→Text secondary contrast used (old: Text secondary's contrast-vs-Canvas was ≈45.5% of Text primary's contrast-vs-Canvas, a ratio that held consistently against both Canvas and Elevated). Applied to the new Text primary's contrast against the new Canvas (≈12.8:1), the target is ≈5.8:1 — `#9EA2A8` computes to ≈5.79:1 against Canvas and ≈4.20:1 against Elevated, with a slight cool tint (B>G>R) matching the palette family rather than a flat neutral gray.
- **Text tertiary `#6A6E74`** — same method, one more step down (old theme's Text secondary→Text tertiary ratio was ≈50.7-50.8%, consistent against both Canvas and Elevated). Target ≈2.9-3.0:1 against Canvas — `#6A6E74` computes to ≈2.89:1 against Canvas, ≈2.10:1 against Elevated. Both fall below AA's 4.5:1, matching the old theme's own tertiary token (`#6F766F`, ≈4.2:1 against its Canvas, ≈3.9:1 against its Elevated — also sub-AA), consistent with this role's stated use ("metadata, placeholders, muted labels" — never load-bearing body text).

**Kept as supplied, verified:**
- **Text primary `#EEEEEE`** — the obvious light-neutral candidate for readability against the dark Canvas/Elevated. Contrast: ≈12.8:1 against Canvas (`#222831`), ≈9.3:1 against Elevated (`#393E46`) — both clear WCAG AAA (7:1) for normal text, comfortably exceeding the old theme's own primary token (`#F5F7F2`, ≈18.3:1/16.9:1 — new is slightly lower since `#EEEEEE` is a hair less bright than `#F5F7F2`, but still far past the AAA floor).
- **Accent (teal) `#00ADB5`** — the obvious brand-accent candidate (the one vivid, saturated color in the source palette), same accent role the old lime `#C7FF3D` played and the light theme's olive `#5C6B2E` plays. Checked as a **UI-component fill** (the relevant ≥3:1 non-text threshold): ≈5.40:1 against Canvas, ≈3.92:1 against Elevated — both clear 3:1. Checked as **text**: ≈5.40:1 against Canvas clears AA normal text (4.5:1); ≈3.92:1 against Elevated does **not** clear AA normal text, only the 3:1 large-text/UI-component floor — teal-on-Elevated should be reserved for large/bold text or non-text UI (segmented-control fills, buttons, icons), not small body copy, a nuance the old lime accent didn't need to carry (lime cleared AA as text against both surfaces).

**On-accent text/icon color — worked out, not assumed:** unlike lime (`#C7FF3D`, very light — pairs with dark on-accent text) or olive (`#5C6B2E`, dark — pairs with light on-accent text), teal `#00ADB5` is a **mid-brightness** color, so both directions were checked rather than assumed from its hue alone. Light text (`#EEEEEE`) on teal: ≈2.37:1 — fails even the 3:1 large-text floor. Dark text, reusing the Canvas token (`#222831`) on teal: ≈5.40:1 — clears AA normal text (4.5:1) with room to spare. **Decision: on-accent text/icon color reuses the Canvas token `#222831`** (dark), following the same "reuse an existing token, don't invent a new on-accent role" principle the light theme's own olive-accent derivation established (there, on-accent reused the Elevated-surface token `#EEEEEE`). This tracks the general rule: WCAG's black/white contrast crossover for the sRGB relative-luminance formula sits at L≈0.179; teal's L≈0.332 is above that crossover, so dark text mathematically wins here, matching what the direct check found.

**Positive / Negative / Warning — kept unchanged (`#B8F35A` / `#FF6B67` / `#FFB84D`), not derived from the new palette.** The 4-color Color Hunt source has no red/green/amber-family colors to map these onto, and — same precedent the light theme itself already set — semantic status colors in this design system are a deliberately **separate system from the brand/accent palette**, not derived from it: the light theme's own Positive (`#3F7D4A`) was chosen specifically as "a distinct green hue... rather than a closer olive-green, specifically so momentum-positive status text/badges don't visually read as 'the accent color.'" Keeping the existing semantic trio unchanged here follows that same separation, and avoids a second unforced-approximation problem (there's no source hex to derive red/green/amber values from at all, unlike Accent/Text primary/Canvas/Elevated which had real source hexes to work from).

> **Superseded 2026-11-28:** the per-token derivations and contrast figures in the paragraphs above for Text secondary (`#9EA2A8`, "4.20 on Elevated"), Text tertiary (`#6A6E74`, "sub-AA by design"), Accent (`#00ADB5`, "3.92 on Elevated") and Negative (`#FF6B67`) no longer describe the shipped tokens — the table below and the "Contrast audit 2026-11-28" subsection (after the light token table) are authoritative. The "tertiary is intentionally sub-AA" rationale is withdrawn: every text role must reach 4.5:1 (see Contrast audit). The accent value in the table (`#00CED7`) is what `tokens.ts` has shipped since the 2026-08-27 design audit; the older `#00ADB5` is the Color Hunt source anchor, not the token.

**Color table (12 roles — dark theme, current)**
| Token | Value | Use |
|---|---|---|
| Canvas background | `#222831` | Screen background |
| Elevated surface | `#393E46` | Cards, inputs, segmented-control track |
| Secondary surface | `#474B53` | Nested/secondary surfaces |
| Divider (subtle) | `#3E434B` | Row dividers, subtle borders |
| Divider (stronger) | `#4D5258` | Stronger separators |
| Text primary | `#EEEEEE` | Headlines, primary values |
| Text secondary | `#C9CDD3` | Body/secondary copy (was `#9EA2A8`, 2026-11-28) |
| Text tertiary | `#B8BCC2` | Metadata, placeholders, muted labels (was `#94989D`, itself retuned 2026-08-27 from `#6A6E74`; 2026-11-28) |
| Accent (teal) | `#00CED7` | **Selected / actionable / primary-interaction / positive-momentum only — never decorative.** On-accent text/icon color: reuses the Canvas token `#222831` (dark-on-teal — see derivation above). Reserve teal-as-text for large/bold text or Canvas-backed surfaces; on Elevated surfaces, prefer teal as a fill/icon, not small body text (see contrast note above). |
| Positive | `#B8F35A` | Positive momentum indicators (unchanged — see reasoning above) |
| Negative | `#FF8582` | Negative momentum indicators (was `#FF6B67`; lightened 2026-11-28 for AA on Elevated — see Contrast audit) |
| Warning | `#FFB84D` | Warning/caution indicators (unchanged — see reasoning above) |

The score color bands are **unchanged by this redesign** and still apply everywhere a score renders (Red <40, Amber 41-65, Green 66-100 — see Cross-Cutting UI Rules below and `spec/roadmap.md` Key Constraints). The semantic colors above (positive/negative/warning) are for momentum/status language on top of the redesign's own visual system, not a replacement for the score bands.

**Known drift, flagged, not fixed in this pass:** the per-screen sections below ("Views / Screens (mobile)") were written against the *old* dark-theme literal hex values (`#090B0A`, `#131613`, `#191D19`, `#1A1E1A`, `#2A2E2A`, `#F5F7F2`, `#A4AAA3`, `#6F766F`, `#C7FF3D`) quoted directly in prose rather than referencing this table's token roles by name — a pre-existing "one fact restated in multiple places" issue this palette swap makes newly visible, not one it introduces. Every one of those hex mentions should be read as referring to the **token role** it names (e.g. "`#131613`" = the Elevated-surface role, now `#393E46`), not as a literal value to preserve. This pass deliberately does not rewrite every per-screen prose mention — that's a larger documentation cleanup (replace literal hex with token-role names throughout "Views / Screens (mobile)") tracked as its own follow-up, not bundled into this color-value change.

**Type** (SF Pro / system font)
| Role | Size/weight |
|---|---|
| Screen title | 28-34pt semibold (this redesign uses ~30px/650 weight) |
| Major score | 44-56pt |
| Section title | 18-20pt semibold |
| Body | 15-17px |
| Metadata | 12-13px |
| Micro-labels | 10-11px, used sparingly — not the default for anything load-bearing |

**Spacing scale:** 4 / 8 / 12 / 16 / 20 / 24 / 32 / 40

**Corner radius:** small controls 10-12, standard surfaces 14-18, hero surfaces 20-24

**Motion:** micro-interactions 120-250ms; meaningful transitions 250-450ms; spring-based for interactive movement. Respects reduce-motion per `harness/patterns/ui-ux.md`'s accessibility bar.

**Philosophy:** calm, premium, precise — not a generic fintech dashboard. Avoid excessive cards, glassmorphism, neon-everywhere, dashboard grids, decorative gradients, fake urgency. Score/ranking language stays descriptive, never a raw judgment ("Needs attention," not "Bad") and never buy/sell framing (Standing Platform Rule 1) — ranking creates curiosity, it never says "BUY THIS."

## Theming — Light Mode (spec'd 2026-08-25, not yet built)

**What this is:** a second, fully-designed color theme for `apps/mobile`, user-selectable **alongside** the dark theme above — additive, not a replacement. Every one of the 10 redesigned screens keeps its current dark-theme look by default; light mode is an opt-in the user switches to and can switch back from at any time. Only the **color** tokens differ between themes — Type, Spacing scale, Corner radius, and Motion tokens above are shared, unchanged, and apply identically under both themes.

### Source palette and background decision

The user supplied a 4-band swatch: olive green (largest/top band, the dominant color), orange (middle band), tan/beige `#D8C9A7`, light gray `#EEEEEE`. Only the tan and light-gray bands came with exact hex; olive green and orange were named/visual only, no hex given.

**Background: `#D8C9A7` (tan/beige), not `#EEEEEE`.** Reasoning:
- Both work from a pure contrast standpoint — `#D8C9A7` gives ≈9.5:1 contrast against a near-black text color (comfortably exceeds WCAG AA's 4.5:1, close to AAA), so accessibility does not force the choice either way.
- `#D8C9A7` is the more distinctive, on-brand choice: it's warm and earthy, cohering naturally with olive and orange as one palette family. `#EEEEEE` is a flat, generic light gray — indistinguishable from any default "light mode," which directly conflicts with the Design System's own stated philosophy above ("calm, premium, precise — not a generic fintech dashboard").
- Choosing tan over light-gray also gives `#EEEEEE` a real job to do rather than going unused: it becomes the **Elevated surface** token (see table below), preserving all 4 supplied colors as recognizable anchors instead of discarding two of them.

### Light theme token table

Mirrors the dark theme's 12 color roles exactly — same role set, no roles added or dropped. Olive green and orange had no supplied hex, so their values below are **derived/approximated from the described swatch bands, not picked from an exact source hex** — flagged for confirmation against the actual source image before build.

| Token | Value | Use |
|---|---|---|
| Canvas background | `#D8C9A7` | Screen background (supplied) |
| Elevated surface | `#EEEEEE` | Cards, inputs, segmented-control track (supplied — reused here, see background decision above) |
| Secondary surface | `#F7F4EC` | Nested/secondary surfaces — derived: a warm off-white, lighter than Elevated, mirroring the dark theme's own ordering where Secondary surface (`#474B53` as of the 2026-08-25 palette replacement, née `#191D19`) is lighter than Elevated (`#393E46`, née `#131613`) |
| Divider (subtle) | `#E2D9C2` | Row dividers, subtle borders — derived: a desaturated tan sitting between Canvas and Elevated, deliberately low-contrast against Elevated/Secondary surfaces (≈1.2:1), matching the dark theme's own near-invisible subtle divider |
| Divider (stronger) | `#C7B891` | Stronger separators — derived: a deeper tan-gray, modestly more visible (≈1.7:1 against Elevated) than the subtle divider, same relative jump the dark theme's two divider tokens make |
| Text primary | `#211F17` | Headlines, primary values — derived: a warm near-black (not flat `#000000`) that keeps the same undertone family as the tan/olive palette; ≈9-13:1 contrast against Canvas/Elevated |
| Text secondary | `#524C39` | Body/secondary copy — derived: a muted warm olive-gray; ≈5.2:1 against Canvas, ≈7.4:1 against Elevated (AA-safe on both) |
| Text tertiary | `#5A533E` | Metadata, placeholders, muted labels — lighter/more muted than Text secondary; 4.69:1 against Canvas, 6.61:1 against Elevated, 6.98:1 against Secondary (was `#655D46`, 4.00:1 on Canvas — fixed 2026-11-28; the earlier "intentionally lower tier" rationale is withdrawn, all text roles must reach 4.5:1) |
| Accent (olive) | `#4B5824` | **Selected / actionable / primary-interaction / positive-momentum only — never decorative** (same restriction as the dark theme's accent). Darkened 2026-11-28 from `#5C6B2E` so accent-coloured text passes 4.5:1 on Canvas (was 3.57:1). |
| Positive | `#305F39` | Positive momentum indicators (shipped value; the earlier `#3F7D4A` here was stale — retuned in code 2026-08-27) |
| Negative | `#953630` | Negative momentum indicators (shipped value; earlier `#B3413A` stale, same retune) |
| Warning | `#7B4A1B` | Warning/caution indicators (shipped value; earlier `#BD722A` stale, same retune) |

> Superseded 2026-11-28: the prose below that cites `#5C6B2E` ("≈5-5.8:1", "≥3:1 fill"), `#BD722A` and `#3F7D4A` describes the original derivation; shipped values and ratios are the table above and the Contrast audit. On-accent text stays `#EEEEEE` (now 6.65:1 on the darker olive).

**Accent — olive green, confirmed against contrast, documented:** olive is the obvious accent candidate since it's the dominant supplied color, and it holds up under a WCAG check on the chosen `#D8C9A7` background: as a **fill** (selected segment, filled CTA), `#5C6B2E` reads clearly distinct against both Canvas and Elevated surfaces (≥3:1 non-text contrast, the relevant threshold for a UI-component boundary); as **text** on a surface, it clears AA (≈5-5.8:1 against Elevated/Secondary). One documented difference from the dark theme: at the time this light theme was spec'd, the dark theme's accent was lime (`#C7FF3D`), a *light* color pairing with dark **on-accent text** (reused the Canvas token, then `#090B0A`); as of the 2026-08-25 palette replacement the dark theme's accent is teal (`#00ADB5`, mid-brightness) which — worked out independently, not assumed — *also* pairs with dark on-accent text (now reusing Canvas `#222831`), since teal's luminance still sits above the WCAG light/dark contrast crossover point. Olive is a comparatively *dark* accent regardless of which dark-theme accent it's being contrasted against, so it needs the inverse pairing — **on-accent text/icon color reuses the Elevated-surface token `#EEEEEE`** (a light neutral), not a newly invented "on-accent" role, keeping the "reuse an existing token" principle the dark theme itself follows (both before and after its own palette replacement). Positive was deliberately chosen as a distinct green hue (`#3F7D4A`, blue-leaning) rather than a closer olive-green, specifically so momentum-positive status text/badges don't visually read as "the accent color" — the same separation the dark theme maintains between its accent (lime, then teal) and its unchanged, separately-sourced positive green.

**Orange → mapped to the Warning role, not a new "secondary highlight":** the dark theme's own Warning token (`#FFB84D`) is already an orange-amber, so the supplied orange band maps directly onto the existing Warning role rather than inventing a role the mirrored token table doesn't have. The exact value (`#BD722A`) is deepened from a brighter/more literal orange specifically to clear a 3:1 contrast floor against the light Elevated surface (a brighter orange, checked, fell to ≈2.9:1 — insufficient even for large/bold text) — same warm hue family as the source swatch, adjusted only for legibility.

**Assumed, flagged for confirmation:** the exact olive-green and orange hex values above (`#5C6B2E`, `#BD722A`) are this pass's best-judgment approximation of the swatch's described bands, since no hex was supplied for either. If the actual source image's olive/orange values differ meaningfully, update this table before `code-generator` builds against it — everything else in this table (background choice, accent-role assignment, warning-role mapping, derived neutrals) does not depend on getting that exact shade right.

### Contrast audit 2026-11-28 (both themes; supersedes every earlier contrast claim in this file)

**Rule:** every text token must reach WCAG 2.x 4.5:1 on Canvas, Elevated and Secondary surfaces in both themes (Secondary is used as a background on most screens — inputs, chips, cards, modals — so text-on-Secondary is not special-cased). Large (>=18pt, or >=14pt bold) text and non-text UI need only 3:1. Dividers are decorative (the controls they separate are identified by fill and text), so they are exempt from 3:1; their ratios are listed for the record. Ratios are relative-luminance math from the real hexes (method validated by reproducing the review's figures: 4.00, 3.71, 4.20, 3.87, 3.41). A re-runnable script is in the verification section below. Do not change any of these hexes without recomputing all three surfaces in both themes.

**Rule (added 2026-11-28, light theme): no alpha-tinted status boxes behind text.** Band/status-coloured text on its own alpha tint over the light Canvas measures only 3.7-3.85:1 (fails 4.5:1). In light theme, badges, pills and status boxes therefore use a **solid `elevatedSurface` (`#EEEEEE`) background with a 1px border of the band colour at alpha `0x4D`** carrying the semantic cue (text on it: negative 6.35, positive 6.41, warning 6.38). Implemented by `getBadgeBackground(tokens, band, mode)` / `getBadgeBorder(tokens, band, mode)` in `apps/mobile/src/theme/score-band.ts`; use both together. Dark theme is unchanged: solid `#6E0300` for red, `0x26` alpha tints of the band colour for green/amber, no border.

**Findings fixed (before -> after):**
| Pair | Before | After |
|---|---|---|
| Light textTertiary on Canvas | 4.00 | 4.69 |
| Dark textTertiary on Elevated (search placeholder) | 3.71 | 5.64 |
| Dark textSecondary on Elevated (unselected segment label) | 4.20 | 6.75 |
| Dark negative on Elevated (error text) | 3.87 | 4.58 |
| Dark textSecondary on Secondary (score tip) | 3.41 | 5.48 |
| Light accent as text on Canvas (found by this audit, not in the review) | 3.57 | 4.72 |
| Dark textTertiary on Secondary (found by this audit) | 3.01 | 4.58 |

**Token changes (apply verbatim to `apps/mobile/src/theme/tokens.ts`; `color.ts` holds no colour values):**
| Theme | Token | Old | New |
|---|---|---|---|
| dark | textSecondary | `#9EA2A8` | `#C9CDD3` |
| dark | textTertiary | `#94989D` | `#B8BCC2` |
| dark | negative | `#FF6B67` | `#FF8582` |
| light | textTertiary | `#655D46` | `#5A533E` |
| light | accent | `#5C6B2E` | `#4B5824` |

No other token changes; no surface changed; the four anchor colours `#222831 #393E46 #EEEEEE` are untouched (`#00ADB5` was already retuned to `#00CED7` in code on 2026-08-27 and stays). Hue is preserved (dark neutrals keep the B>G>R cool lean; negative stays coral-red at hue ~1.5 deg, saturation lowered from 60% to 49%; light neutrals keep the olive-tan lean). Dark negative: lightening the token was chosen over rendering error text on Canvas because it needs no layout change and also lifts the red badge text (`#6E0300` solid badge background: 4.51 -> 5.33).

**Documented waiver:** dark `negative` on Secondary surface is 3.72:1 — large/non-text only. A coral that passes 4.5:1 on Secondary (needs relative luminance >= 0.49) would read salmon-pink and lose the red identity. Rule: in dark theme, small negative-coloured text must sit on Canvas or Elevated, never Secondary (verify with a grep of negative-coloured text on `secondarySurface` backgrounds; see open questions).

**Matrix — dark** (Canvas / Elevated / Secondary)
| Token | Canvas | Elevated | Secondary |
|---|---|---|---|
| textPrimary `#EEEEEE` | 12.78 | 9.29 | 7.54 |
| textSecondary `#C9CDD3` | 9.29 | 6.75 | 5.48 |
| textTertiary `#B8BCC2` | 7.76 | 5.64 | 4.58 |
| accent `#00CED7` | 7.63 | 5.55 | 4.51 |
| positive `#B8F35A` | 11.28 | 8.20 | 6.66 |
| warning `#FFB84D` | 8.56 | 6.22 | 5.05 |
| negative `#FF8582` | 6.31 | 4.58 | 3.72 (waived) |
| onAccent `#222831` on accent | 7.63 | | |
| dividerSubtle `#3E434B` (decorative) | 1.49 | 1.08 | |
| dividerStrong `#4D5258` (decorative) | 1.88 | 1.37 | 1.11 |

**Matrix — light** (Canvas / Elevated / Secondary)
| Token | Canvas | Elevated | Secondary |
|---|---|---|---|
| textPrimary `#211F17` | 10.08 | 14.2 | 15.0 |
| textSecondary `#524C39` | 5.24 | 7.38 | 7.79 |
| textTertiary `#5A533E` | 4.69 | 6.61 | 6.98 |
| accent `#4B5824` | 4.72 | 6.66 | 7.02 |
| positive `#305F39` | 4.55 | 6.41 | 6.77 |
| warning `#7B4A1B` | 4.53 | 6.38 | 6.74 |
| negative `#953630` | 4.51 | 6.36 | 6.71 |
| onAccent `#EEEEEE` on accent | 6.65 | | |
| dividerSubtle `#E2D9C2` (decorative) | 1.16 | 1.21 | |
| dividerStrong `#C7B891` (decorative) | 1.21 | 1.71 | 1.80 |

Score-band colours (positive/warning/negative) therefore pass 4.5:1 on Canvas in both themes (dark 11.28 / 8.56 / 6.31; light 4.55 / 4.53 / 4.51). Light margins on positive/warning/negative are thin (0.01-0.05 over the floor) — do not lighten them.

**Verification:** `code-generator` runs the script at `C:\Users\bilal\AppData\Local\Temp\claude\8ede9261f0cdc3b1\b101cf4a-dacd-4fd4-8020-389b834f7d30\scratchpad\contrast.js` (or re-creates it from the formula) after applying the change; it must exit 0. Figures above were computed by hand, not by running that script (no shell was available when this was written) — a script mismatch of more than 0.05 on any cell means the table here is wrong, not the script; fix the table. Header comments in `tokens.ts` and `score-band.ts` that quote old values (e.g. "3.87:1") must be updated to match.

### Theme mechanism (architecture)

**The problem this solves:** every one of the 10 redesigned screens currently defines its own local, hardcoded hex constants (e.g. `const COLOR_CANVAS = '#090B0A'`, copy-pasted per file — confirmed in `apps/mobile/app/(tabs)/more.tsx`, `index.tsx`, `chat.tsx`, and every other redesigned screen). There is no shared source for color today. Introducing a second theme requires a real shared mechanism — this is not just a spec addition, it's a genuine, sizeable follow-up **implementation** task across every screen (see "Follow-up build scope" below).

**Design, following `apps/mobile`'s existing conventions** (`harness/patterns/code.md`: `apps/mobile` state lives in `src/store/`, one Zustand store per concern — `chatStore`, `healthStore`, `portfolioStore`, etc., plus the existing app-wide `useAppStore` for cross-screen UI state like the selected timeframe). Theme selection is exactly this kind of app-wide UI state, so it follows the same pattern rather than introducing a React Context (the Context pattern in this codebase, `packages/shared`'s `AuthProvider`/`useAuth`, is reserved for state shared across `apps/web` **and** `apps/mobile`; theme is mobile-only, so it belongs in mobile's own `store/` convention, not in `packages/shared`):

- **`apps/mobile/src/theme/tokens.ts`** (new) — exports a `ThemeTokens` TypeScript interface with the 12 roles in the table above, plus two concrete objects, `darkTheme` (the existing Design System table, unchanged, moved here from being re-declared per screen) and `lightTheme` (the table above). Pure data, no React.
- **`apps/mobile/src/store/themeStore.ts`** (new) — a Zustand store, `useThemeStore`, holding `{ mode: 'dark' | 'light', setMode: (mode) => void }`, wrapped in Zustand's `persist` middleware (`zustand/middleware`, bundled with the `zustand` dependency already in `apps/mobile/package.json` — no new package) backed by `AsyncStorage` (`@react-native-async-storage/async-storage`, already a dependency, already used for Supabase session persistence in `apps/mobile/app/_layout.tsx` — same storage mechanism, new key) via `createJSONStorage`. A companion selector hook, `useThemeTokens()`, returns `mode === 'light' ? lightTheme : darkTheme` — this is the call every screen migrates to.
- **Default: `dark`.** Matches the just-completed Claude Design fidelity work — all 10 screens were visually tuned against the dark palette specifically; light is opt-in, not a forced switch for existing users.

**Follow-up build scope, explicitly not part of this spec pass:** every one of the 10 redesigned screens must migrate from its local hardcoded `COLOR_*` consts to `useThemeTokens()`. This is a real, per-screen code change (replace each local constant with a destructure off the hook's return value) across all 10 files, not a side effect of adding the store — `code-generator` should treat it as its own tracked unit of work per screen (or a single batch pass across all 10, mirroring how the original redesign itself was delivered screen-by-screen then batched), not something assumed to fall out "for free" from creating `themeStore.ts`.

### Toggle placement

**More screen (`apps/mobile/app/(tabs)/more.tsx`)** — the existing menu screen. Add an "Appearance" row below the 3 existing navigation rows (Alerts / Impulse Analyzer / Market News): a label ("Appearance") plus an inline 2-way segmented control (Dark / Light), same segmented-control visual language used everywhere else in the redesign (Home's timeframe control, Portfolio/Alerts/Impulse/News mode switchers). Not a navigation row — no chevron, no nested settings screen; selecting a segment calls `useThemeStore`'s `setMode` directly and the whole app re-renders under the new theme immediately. No confirmation step needed — this is a reversible, low-stakes preference toggle, not a destructive action.

### Success Criteria
- [ ] `apps/mobile/src/theme/tokens.ts` exports `darkTheme`, `lightTheme`, and a `ThemeTokens` type covering all 12 roles for both themes.
- [ ] `useThemeStore`'s `mode` persists across an app restart (survives a cold start after being changed) via `AsyncStorage`, defaulting to `'dark'` on first launch.
- [ ] The More screen's Appearance toggle switches `mode` and the change is visible without restarting the app.
- [ ] No screen renders a mix of light- and dark-theme tokens at once — switching modes updates every visible token-driven color on screen, not a partial subset.
- [ ] All 12 light-theme token roles are used somewhere reachable in the UI (no orphaned token defined but never applied) once the follow-up migration (above) is complete.

## Views / Screens (web — `apps/web/src/pages`, routes per `App.tsx`)

### Screen: Index (`/`)
**Purpose:** Public landing page.

### Screen: Auth (`/auth`)
**Purpose:** Supabase Auth sign-in/sign-up (built on existing auth, not rebuilt).

### Screen: BrokerConnect (`/broker-connect`, protected)
**Purpose:** Confirmed 2026-08-23 — a cosmetic, one-time onboarding gate, not the ruled-out broker auto-sync feature its name suggests. "Connect to Zerodha/Groww/etc" buttons don't call any real API; each one (and "Skip for now") just sets `onboarded: true` in Supabase `user_metadata` after a simulated `setTimeout` "Connected! Loading your portfolio…" toast, then redirects to Discover. Minor honesty concern (fake progress) per `harness/patterns/ui-ux.md` — low priority given the whole `apps/web` surface is an acknowledged prototype (see UI Type above).

### Screen: Discover (`/app/discover`, protected)
**Purpose:** Stock Analytics Dashboard — top-10 ranked lists by score type/timeframe, search.
**Key elements:** score_type + timeframe toggles, ranked list, search box.
**Actions:** navigate to StockDetail; switch score/timeframe.

### Screen: StockDetail (`/app/stock/:symbol`, protected)
**Purpose:** Full 4-score breakdown for one stock.
**Key elements:** all 4 scores, AI Summary icon (opens Ask AI Chatbot pre-loaded with this stock's context).
**Actions:** open chatbot with context; (mobile equivalent: `app/stock/[symbol].tsx`).

### Screen: Portfolio (`/app/portfolio`, protected)
**Purpose:** Portfolio Connect — manual holdings CRUD.
**Key elements:** holdings list (held/sold), add/edit/sell/delete actions.

### Screen: AskAI (`/app/ask-ai`, protected)
**Purpose:** Ask AI Chatbot interface — see `spec/agent.md` for the backend design.
**Key elements:** chat thread with hardcoded prompt chips.
**Confirmed 2026-08-23:** does not call `/chatbot/ask` — `handleSend`/`handlePrompt` append canned strings to local state, including one that literally reads "This is a prototype — real AI responses would appear here...". Consistent with `apps/web`'s overall dummy-data status (see UI Type above), not a bug to fix without being asked.

### Screen: Feed (`/app/feed`, protected)
**Purpose:** Sentiment Feed — portfolio-default news feed with search.

### Screen: Alerts (`/app/alerts`, protected)
**Purpose:** Create/view/delete score-threshold alerts; view triggered history (5-day visible window).

### Screen: ImpulseAnalyzer (`/app/impulse-analyzer`, protected)
**Purpose:** Impulse trade cost analysis — both against the user's real sold trades and (per `routers/analyzer.py`) a custom hypothetical-trade input.

### Screen: NotFound (`*`)
**Purpose:** 404 fallback.

## Tab Navigation — Swipe Gestures (spec'd 2026-08-26, not yet built)

**What this is:** left/right swipe-to-change-tab between the 5 visible tab screens, in addition to the existing tap-to-switch behavior — a pure interaction/motion addition, no screen's content, data layer, or store changes. Today's `Tabs` (from `expo-router`, wrapping `@react-navigation/bottom-tabs`) does not support this at all; tabs only switch by tapping the bottom bar icon.

### Feasibility — investigated, not assumed

Confirmed by inspecting the actually-installed `apps/mobile/node_modules` (Expo SDK `~57.0.8`, `expo-router` resolved to `57.0.13`, `react-native` `0.86.0`, `react-native-reanimated` `4.5.0`, `react-native-safe-area-context` `~5.7.0`, `react-native-screens` `~4.26.0`):

- **`expo-router` 57 ships this exact pattern as a first-party primitive.** Its own source (`build/layouts/withLayoutContext.js`) documents, in a JSDoc example, precisely the pattern this feature calls for: `createMaterialTopTabNavigator` (`@react-navigation/material-top-tabs`) wrapped with `withLayoutContext` from `expo-router`. As of this version, expo-router pre-wires that exact combination and exposes it as `TopTabs`, importable from the `expo-router/js-top-tabs` entry point (`build/layouts/TopTabsClient.js`: `withLayoutContext(createMaterialTopTabNavigator().Navigator)`) — confirming the task's proposed approach is not just *a* valid approach, it's the one expo-router itself ships and documents for this SDK version. No alternative architecture (e.g., a hand-rolled `PagerView` + manual route sync) is needed or preferable.
- **`expo-router` vendors its own copy of `@react-navigation/material-top-tabs`'s navigator/view code** (`build/react-navigation/material-top-tabs/`) — so the external `@react-navigation/material-top-tabs` npm package does **not** need to be added as a separate dependency. Its actual runtime engine does, though: `MaterialTopTabView.js` does a runtime `require('react-native-tab-view')` and throws *"Install the 'react-native-tab-view' package and its peer dependencies to use the Expo Router's TopTabs"* if it's missing — confirming `react-native-tab-view` is the real new dependency this feature needs, not `@react-navigation/material-top-tabs` directly.
- **New dependencies required (none currently in `apps/mobile/package.json`):** `react-native-tab-view` (the pager/gesture engine `TopTabs` requires at runtime) plus its own peer dependencies `react-native-pager-view` and `react-native-gesture-handler` — neither installed today. `react-native-reanimated` (4.5.0) and `react-native-safe-area-context` (~5.7.0), already present, satisfy the rest of the chain. `code-generator` should add these via `npx expo install` (not raw `npm install`) so the versions resolved are the ones Expo SDK 57 actually blesses, per this repo's "check exact versioned behavior" convention (`apps/mobile/AGENTS.md`).
- **New Architecture compatibility — no blocking incompatibility found.** Expo SDK 57 / RN 0.86 is New-Architecture-only (Expo dropped Legacy Architecture support as of SDK 54; there is no opt-out). Expo Router shipping and documenting `TopTabs` as a supported feature *for this exact SDK* is itself strong evidence it works under New Architecture — a first-party Expo primitive would not ship broken against Expo's own now-mandatory-only architecture. `react-native-pager-view` and `react-native-gesture-handler` have both had Fabric/New-Architecture support for a long time. This remains a real (if low) risk area worth an explicit smoke test on a real device/simulator once built — per `harness/rules/ai-agents.md`'s real-environment testing discipline — not a reason to avoid the approach.
- **Library/version specifics belong in `spec/architecture.md`'s `## Stack`** (updated alongside this section) — this section documents the interaction design, not the dependency pins.

### The 5-screen swipe set

Swipe order matches the current tab bar's left-to-right order exactly: **Home → Portfolio → Health → Ask AI → More**. These are the only 5 participating screens.

**Explicitly excluded, and why:**
- **Alerts, Impulse Analyzer, Market News** (`alerts.tsx`, `impulse.tsx`, `news.tsx`) — today registered inside the same navigator with `href: null` so they're reachable only via a row on the More screen, never shown in the tab bar. They must **not** become swipeable: a swipe landing on a screen with no corresponding tab-bar icon would be disorienting and break the "the tab bar always reflects where you are" contract. **Structural requirement, not just a visual one:** these three must not be declared as children of the `TopTabs` navigator at all (unlike `href: null` under the current bottom-tabs `Tabs`, which only hides a route from the tab bar UI while still registering it in the navigator's route list) — under a swipeable pager navigator, any route registered in its `state.routes` is a route the pager can physically land on mid-swipe, regardless of tab-bar visibility. They must remain reachable only via `router.push` from More, structurally outside the 5-route pager (e.g., as sibling `Stack` routes within the `(tabs)` group rather than `TopTabs.Screen` children) — the exact file/route layout is `code-generator`'s implementation choice within this constraint.
- **Stock Detail** (`stock/[symbol].tsx`, pushed via `router.push` from Home) and the **`(auth)` group** (Login) — both live entirely outside the tab navigator today and stay that way; neither is reachable by a swipe gesture, and this feature does not touch either.

### Gesture-conflict review (all 5 participating screens read directly)

No genuine horizontal-gesture conflicts found on any of the 5 screens:

| Screen | Horizontal-gesture surfaces found | Verdict |
|---|---|---|
| Home (`index.tsx`) | None — one vertical `ScrollView`, a search `TextInput`, tap-only segmented control, tap-only result rows | Safe |
| Portfolio (`portfolio.tsx`) | None on the base screen (vertical `FlatList`/`ScrollView`, tap-only filter segments); 3 full-screen `<Modal>` overlays (Add/Sell/Edit) | Safe — React Native `Modal` renders in its own native layer above the navigator and captures all touches while open, independent of whatever navigator sits underneath |
| Health (`health.tsx`) | None — vertical `ScrollView`, a static SVG gauge with no gesture recognizer, a purely decorative flex-based horizontal diversification bar with zero touch handlers (not a scrollable) | Safe |
| Ask AI (`chat.tsx`) | None — vertical `FlatList` chat log, multiline `TextInput` composer, `KeyboardAvoidingView` | Safe |
| More (`more.tsx`) | None — vertical stack of tap-only rows, one tap-only segmented control | Safe |

The one general pattern present on every screen (a vertical `ScrollView`/`FlatList` nested inside what becomes a horizontal pager) is the standard non-conflicting case — perpendicular gesture axes resolve automatically via directional gesture-recognition (a vertical drag is claimed by the inner scroll view, a horizontal drag by the outer pager), the same behavior every native iOS/Android app with vertically-scrolling swipeable tabs already relies on. No carousel, drag-to-dismiss, swipeable-row-action, or slider pattern exists on any of the 5 screens today.

### Behavior-parity requirements (things the current bottom-tabs `Tabs` gives "for free" that a custom top-tabs-based bar must replicate deliberately)

1. **Keyboard handling.** Today's `screenOptions.tabBarHideOnKeyboard: true` hides the tab bar when the keyboard is open (relevant on Ask AI's composer). `@react-navigation/material-top-tabs` has no equivalent built-in option — the custom tab bar component must replicate this (hide/animate out on keyboard-open, restore on keyboard-close) so Ask AI's typing experience is unchanged.
2. **Scene background continuity.** Today's `screenOptions.sceneContainerStyle` keeps every tab's background at the canvas color during a tab switch. The top-tabs equivalent is a per-`TopTabs.Screen` `options.sceneStyle` — each of the 5 screens' `sceneStyle` must be set to `tokens.canvas` so a mid-drag frame never flashes a default/white background between screens.
3. **Bottom safe-area inset.** `@react-navigation/bottom-tabs` handles the tab bar's own bottom safe-area padding automatically; a fully custom bottom-bar component (restyled from `TopTabs`' default `MaterialTopTabBar`, which is a *top*-positioned bar by default) must handle this itself so the bar sits correctly above the home indicator/nav bar on both platforms, matching today's exact placement.
4. **Same 5 icons, same tint logic.** The custom tab bar must render the same `IconSymbol`/`SymbolView` icons, in the same order, with active/inactive tint colors sourced from `useThemeTokens()` exactly as `apps/mobile/app/(tabs)/_layout.tsx` does today — this is a visual restyle of the default `MaterialTopTabBar` into the current bottom-bar look, not a new visual design.

### Visual / motion requirement — "very smooth" per the user's request

The swipe must feel like a native iOS/Android swipeable-tabs interaction, not a canned transition:

- **Direct 1:1 finger-tracking pager transition** — the screen must track the user's drag distance in real time (the standard `react-native-tab-view`/`PagerView` drag behavior), not a fixed-duration fade/slide-in animation triggered only on gesture release.
- **The tab bar's active-icon indicator must update in sync with the drag**, not just snap at the end — as the user drags from tab N toward N+1, the active tint should visibly interpolate between the two icons' tint colors proportional to drag progress, matching the fractional-position feel of native tab-swipe UIs. (`react-native-tab-view`'s `TabView` exposes a fractional `position` value into the scene/tab-bar render path for exactly this purpose.)
- **No blank mid-swipe frames.** Whichever tab(s) are immediately adjacent to the currently focused tab must already be mounted (not lazily deferred) so a fast swipe never reveals an empty/loading placeholder mid-drag — lazy mounting, if used at all, should only defer tabs that are not adjacent to the current position.
- Respect the existing reduce-motion accessibility bar (`harness/patterns/ui-ux.md`) — if the OS-level reduce-motion setting is on, fall back to the same non-tracking, quicker transition every other animated element in this app already falls back to; this is not a new exception.

### Success Criteria
- [ ] Swiping left/right from any of the 5 tabs (Home, Portfolio, Health, Ask AI, More) navigates to the adjacent tab in the documented order, with the tab bar's selected icon updating to match.
- [ ] Swiping past the leftmost tab (Home) or rightmost tab (More) does nothing (no wrap-around, no landing on Alerts/Impulse/News/Stock Detail/Login).
- [ ] Alerts, Impulse Analyzer, and Market News remain reachable only via their More-screen rows — never reachable by a swipe gesture from any of the 5 tabs.
- [ ] Stock Detail and the `(auth)` group are structurally unaffected — pushing/popping Stock Detail from Home, and the entire pre-auth flow, behave identically to today.
- [ ] Portfolio's Add/Sell/Edit modals, Ask AI's composer + keyboard handling, and every existing per-screen interaction (search, filters, pull-to-refresh, Bottleneck Report handoff) work identically to today once the navigator change is built.
- [ ] The tab bar hides on keyboard-open on Ask AI (parity with today's `tabBarHideOnKeyboard`), and no screen shows a background-color flash during a tab transition.
- [ ] The swipe transition tracks the finger 1:1 during the drag (verified by scrubbing partway and releasing back to the origin tab — the screen should follow the finger, not just animate on release) and the tab bar's icon tint visibly interpolates mid-drag, not just at rest.

## Views / Screens (mobile — `apps/mobile/app`)

**Nav shell restructuring, started 2026-08-25, complete and shipped for all 9 screens:** the tab bar moved from 7 direct tabs to a **5-tab structure** — Home, Portfolio, Health, Ask AI, More — as part of the visual redesign above. Home, Stock Detail, and More shipped first (built and running); a second batch built the remaining 6 screens (Portfolio, Health, Ask AI, Alerts, Impulse Analyzer, Market News) against the same Design System tokens — **all built, qa-auditor-verified, and shipped as of 2026-08-25.** All 9 screens share one rule for this whole redesign: **presentation-only** — no screen in this initiative rewires its data layer; where the approved design calls for something with no real backing data (a chart, a metric, a detail view), that specific element is removed or simplified to what the app actually has, never stubbed as fabricated data or built as a "coming soon" placeholder. **Stock Detail's three "coming soon" stubs (price/chart, signal drivers, more-on-this-stock) were a deliberate, spec'd exception to this rule from 2026-08-25 through 2026-08-26** — see that screen's own entry for the reversal: the user rejected the stub treatment outright ("it is not coming soon... if there are things which we don't have, just don't include them"), and the exception no longer exists; Stock Detail now follows the same remove-don't-stub rule as every other screen.

**Login added to the initiative 2026-08-25 (10th screen, spec'd here — not yet built):** `(auth)/login.tsx` was outside the original Claude Design import scope (the governing prototype never covered it) and had no spec entry until a drift audit flagged the gap; the user decided to bring it into the redesign rather than mark it deliberately out of scope. Same presentation-only rule as the 9 screens above — see its own entry below.

| Tab (file) | Screen | Status | Store / notes |
|---|---|---|---|
| Home (`index.tsx`) | Home (formerly "Discover") | **Redesigned, shipped** — full spec below | `useAppStore`; data unchanged — still `GET /stocks/top` + `GET /stocks/search` (`spec/api.md`) |
| Portfolio (`portfolio.tsx`) | Portfolio | **Redesigned, shipped** — full spec below | `usePortfolioStore` |
| Health (`health.tsx`) | Portfolio Health | **Redesigned, shipped** — full spec below | `useHealthStore`, incl. Bottleneck Report handoff that navigates to the Ask AI tab and auto-sends the report as a chat prompt |
| Ask AI (`chat.tsx`) | Ask AI Chatbot | **Redesigned, shipped** — full spec below | `useChatStore`, real streaming — see `spec/agent.md` |
| More (`more.tsx`, new) | More menu | **New screen, shipped with Home/Stock Detail's batch** — full spec below | No store; static navigation menu |

**Tab bar labels (2026-12-27; audit item 6, owner approved; built on staging 2026-12-27 (not on main); `components/navigation/CustomTabBar.tsx`).** Before this fix the bar showed icons only and the names lived only in `accessibilityLabel`. Each tab now shows its name under the icon: Home, Portfolio, Health, Ask AI, More (the existing `TAB_LABELS`). Label: 11 px, weight 600, one line (`numberOfLines={1}`), `maxFontSizeMultiplier={1.3}` so large text cannot push the bar out of shape; colour Text tertiary, cross-fading to accent for the active tab with the same `position`-driven opacity the icon uses (two stacked `Text` copies, as for the icon, so a drag never re-renders the bar). Icons go from 28 to 24 pt so the bar keeps about its height; the selected dot stays, under the label, so the active tab is not shown by colour alone. Each tab stays at least 44 pt tall. The visible label is hidden from screen readers (`importantForAccessibility="no"` / `accessibilityElementsHidden`) because the button's existing `accessibilityLabel` ("Home tab") already reads it, so nothing is read twice.

Reached via More (not tabs) — same store, same underlying data as before, only the entry point moved out of the tab bar (using the same `href: null`-from-tab-bar pattern originally used for the now-deleted `two.tsx`); visual content **redesigned, shipped**, full spec below for each:
- Alerts (`alerts.tsx`, `useAlertsStore`)
- Impulse Analyzer (`impulse.tsx`, `useAnalyzerStore`)
- Market News / Sentiment Feed (`news.tsx`, `useSentimentStore`)

Auth group (`(auth)/login` — **added to the redesign 2026-08-25**, full spec below). Standalone: `stock/[symbol]` (Stock Detail — **redesigned this pass**, full spec below; Home's ranked-row tap target navigates here), `article/[id]` (Article Detail — **new 2026-08-31**, full spec below; Market News's card tap target navigates here), `modal`, `auth-callback`.

**`two.tsx` (unmodified Expo template scaffold, "Tab Two" placeholder) has been deleted** — it was confirmed dead code (hidden from the tab bar via `href: null`, unreachable by any user action) and removed as part of the nav restructuring above.

**Known gap — no markdown rendering in `chat.tsx`:** the chatbot's response renders through a plain `<Text>` node (`item.content`), not a markdown parser. Groq's synthesis prompt uses `• [Read Article](url)`-style links for news citations (`spec/agent.md`) — these will show as literal bracket/paren text on-device rather than a tappable link. Violates `harness/patterns/ui-ux.md`'s markdown-rendering rule for chat surfaces. Not resolved by the Ask AI screen's 2026-08-25 redesign spec below (presentation-only — see that screen's own "Response layout" note for why no parsing was added this pass) — still an open gap once that redesign is built.

### Screen: Login (`(auth)/login.tsx`) — ADDED TO REDESIGN 2026-08-25 (spec'd, not yet built)

**Purpose:** Email/password and Google-native sign-in/sign-up — the app's pre-auth entry point, reached before any tab or nav shell exists. Omitted from the original Claude Design import scope (the redesign's governing prototype, `00_MASTER_DESIGN_PROMPT.md`, never covered it) and never got a spec entry until a 2026-08-23 drift audit flagged the gap; the user explicitly decided to bring it into the redesign rather than mark it deliberately out of scope. Because there is no design-brief section to work from for this screen (unlike the other 9), this entry restyles the existing, working implementation directly against the Design System tokens above — same rule as the rest of the initiative: presentation-only, no new functionality.

**Data source — unchanged, no new wiring:** `useAuth()` (`packages/shared`) — `signIn(email, password)`, `signUp(email, password)`, `signInWithGoogleNative(idToken)`, all Supabase-backed. Google native sign-in via `@react-native-google-signin/google-signin` (`GoogleSignin.signIn()`), unchanged. On success, `AuthGate` (`_layout.tsx`) redirects to `/(tabs)/` — unchanged. Presentation-only redesign; the tab toggle (Sign In/Sign Up), field validation, and both submit paths are untouched.

**Structure (top to bottom):**
1. **Wordmark.** "Finwerse", reusing the Design System's Screen-title type token (28-34pt semibold; this treatment uses the top of that range, 34px/650) rather than inventing a new size — but centered and standalone rather than left-aligned like Home's inline header, since this screen has no adjacent header chrome (no back button, no notification icon, no tab bar) for it to sit inline with. Text primary `#F5F7F2`, letter-spacing kept from the existing implementation. **Decision, documented:** the wordmark differs from Home's header treatment by layout/alignment only, not by introducing a new type size — Home's version is a left-aligned nav-bar element; this one is a centered pre-auth branding moment.
2. **Card.** Elevated surface `#131613`, hero-surface corner radius (20-24; this treatment uses 22), no border — dropping the existing `#1a1a1a` border entirely, consistent with the Design System's general preference for surface-color contrast over borders (same reasoning as Home's search field, which also has no border and relies on the elevated-surface background alone for definition). Contains the tab toggle, both inputs, the inline error slot, the submit button, the divider, and the Google button.
3. **Tab toggle** (Sign In / Sign Up), restyled to the same segmented-control visual language used everywhere else in the redesign (Home's timeframe control, Portfolio/Alerts/Impulse/News mode switchers) — with one adaptation, documented: since this control sits nested inside the card (itself already Elevated surface `#131613`), the track uses Secondary surface `#191D19` instead of Elevated surface `#131613`, per the Design System token table's own definition of Secondary surface as "nested/secondary surfaces" — reusing the Elevated-surface token here would give the track zero contrast against its parent card. Selected segment: lime `#C7FF3D` background + `#090B0A` text. Unselected: transparent background + `#A4AAA3` text. Switching tabs clears the inline error (existing `setError(null)` behavior, unchanged).
4. **Email and password inputs**, restyled to Home's search-field token treatment, with the same nested-surface adaptation as the tab toggle above: Secondary surface `#191D19` background (not Elevated surface `#131613`, for the same contrast-against-the-card reason), 12px radius, no heavy border, Text primary `#F5F7F2` input text, Text tertiary `#6F766F` placeholder — replacing the current bordered-box-on-canvas look (`#0D0D0D` background + `#2a2a2a` border).
5. **Inline error slot** (only rendered when `error` is set). **Decision, documented:** kept inline, directly below the password field and above the submit button — same placement as today — rather than converted into a top-level banner/toast, since this is a form-submission/validation error tied to the current field values, not a fetch failure; there's no "retry" concept here the way `harness/patterns/ui-ux.md`'s error/retry states describe on data-fetching screens (Home, Portfolio, Alerts, etc.) — the user's fix is to correct the fields and press the same submit button again, not a separate retry action. Restyled from bare `#f87171` text to a contained callout: a subtle Negative-tinted fill (low-opacity tint of Negative `#FF6B67`) holding the message in Negative `#FF6B67` text — the same "tokenized callout, never a bare colored string" principle Ask AI's in-thread error applies (a Negative-tinted border on its bubble), adapted here as a fill since this screen has no bubble metaphor to attach a border to.
6. **Submit button** ("Sign In" / "Create Account" depending on tab), restyled to the app's standard primary-CTA treatment (lime `#C7FF3D` filled, `#090B0A` text, 12px radius) — same treatment as Alerts' Save button, Impulse's "Scan & Analyze Impulse" button, and Portfolio's "+ Add Stock" FAB. Loading state: `ActivityIndicator` color `#090B0A` (unchanged disabled/opacity-dim behavior while `loading` is true).
7. **Divider** ("or"), restyled: divider line color Divider (subtle) `#1A1E1A`, "or" label Text tertiary `#6F766F`.
8. **"Continue with Google" button**, restyled to a neutral secondary-action treatment — same nested-surface adaptation as items 3-4 above (Secondary surface `#191D19` background, no heavy border), Text primary `#F5F7F2` label — the same "neutral secondary-surface" language used for Portfolio's Edit action, replacing the current bordered-box-on-canvas look. The Google "G" glyph keeps its real-world brand blue (`#4285F4`) — exempt from the single-accent-color rule for the same reason Portfolio Health's Diversification section's sector-identity colors are: it's a third-party brand mark, not a status or selection indicator. Loading state: `ActivityIndicator` color `#F5F7F2` (unchanged disabled/opacity-dim behavior while `googleLoading` is true).

**Removed from design:** none — there is no external design brief for this screen to diverge from (see Purpose above); nothing here required fabricating data or omitting a design-called-for element.

**States** (per `harness/patterns/ui-ux.md`'s bar — this is a form screen, not a data-fetching one, so "loading/error/populated" map differently than elsewhere):
- **Sign In (default tab):** email + password fields, "Sign In" submit label.
- **Sign Up (alt tab):** same fields, "Create Account" submit label — switching tabs clears any inline error.
- **Submitting (email/password):** submit button shows a spinner in place of its label; both submit paths disabled (unchanged existing `loading` flag behavior).
- **Submitting (Google):** Google button shows a spinner in place of its label/icon (unchanged existing `googleLoading` flag behavior).
- **Inline error:** the callout (item 5 above) renders below the password field when `signIn`/`signUp`/`signInWithGoogleNative` returns an error, or when the client-side required-fields check fails — never a raw error body or stack trace.

**Success Criteria**
- [ ] Wordmark, card, tab toggle, inputs, submit button, divider, and Google button all render using only Design System tokens — no remaining ad hoc colors (`#0D0D0D`, `#B7FF00`, `#111111`, `#f87171`, `#2a2a2a`, etc.) anywhere on the screen.
- [ ] The tab toggle uses the same segmented-control visual language (selected/unselected treatment) as every other segmented control in the app, adapted to the nested-surface track color documented above.
- [ ] The submit button and the Google button are visually distinguishable as primary vs. secondary actions (lime-filled vs. neutral secondary-surface), matching the primary/secondary button language established elsewhere in the redesign.
- [ ] The inline error renders as a contained, tokenized callout (never bare colored text), appears only when `error` is set, and disappears on tab switch — with no retry button present (confirms the documented no-retry decision).
- [ ] Switching tabs, submitting email/password (sign in and sign up), and Google native sign-in all function exactly as today (same `signIn`/`signUp`/`signInWithGoogleNative` calls, same required-field validation, same `AuthGate` redirect on success) — only visual presentation changes.
- [ ] All 5 states above (Sign In, Sign Up, submitting×2, inline error) render distinctly and are reachable via a real interaction.

### Screen: Home (`index.tsx`) — REDESIGNED 2026-08-25

**Purpose:** Help the user discover the most interesting stocks quickly — within 2-3 seconds, understand what market view they're seeing, which timeframe is active, which stocks are strongest, and each stock's relative strength. Replaces the old card-grid "Discover" list entirely; same underlying feature (Feature 1, Stock Analytics Dashboard, `spec/roadmap.md` Build Status row 1).

**Data source:** ranked list from `GET /stocks/top` (`score_type=overall` fixed, `timeframe` = the selected horizon, `limit=10` — `spec/api.md`), already wired via `stockService.ts` / `useAppStore`; the redesign itself was presentation-only. **Search (changed 2026-11-28, built and verified, pending deploy):** no longer `GET /stocks/search` per keystroke — it matches on-device against a cached name index, per the "Search behavior" subsection below and `spec/capabilities/stock-search.md`.

**Structure (top to bottom):**
1. **Header row.** "Finwerse" wordmark, 30px/650 weight, left-aligned. Right-aligned: a 38x38px rounded-icon notification/status badge. **Changed 2026-11-28 (reconciles spec with shipped code):** no notifications feature exists, so it is a non-interactive decorative `View`, not a `Pressable` (the 2026-08-27 design audit removed press feedback because it promised functionality that isn't built). It carries `accessibilityElementsHidden` and `importantForAccessibility="no"` so screen readers skip it. Do not wire it to anything; when a notifications feature is specced, it becomes a labelled button then.
2. **Search field.** Background `#131613`, 12px radius, no heavy border, leading search icon, placeholder in `#6F766F`. **Changed 2026-11-28:** placeholder "Search stocks, e.g. Reliance" (shortened 2026-12-23: the longer text wrapped to a hidden second line on phones; single line, `numberOfLines={1}`), `autoCapitalize="none"` (was `"characters"`, which forced company names to upper case; matching is case-insensitive), `autoCorrect` stays off (it fights the typo-tolerant matcher).
3. **Time horizon control.** 3-way segmented control (Short / Medium / Long), track background `#131613`. Selected segment: lime `#C7FF3D` background, `#090B0A` text. Unselected: transparent background, `#A4AAA3` text.
4. **Context sentence**, 13px, `#A4AAA3`, directly below the segmented control, changes with the selected horizon. Exact copy, no paraphrasing:
   - Short: "Short-term reads use daily signals. Momentum names lead this view."
   - Medium: "Medium-term signals are strongest this week. Higher score means a stronger setup."
   - Long: "Long-term reads weight financial safety and durable trends more heavily."
5. **Section header row.** "Strongest signals" left (19px/650). Right: 12px, `#6F766F` — exact text per the "Flagged — score scale conflict" note below.
6. **Ranked list** (replaces the old card grid entirely). Each row:
   - 2-digit rank (`01`, `02`, …), 12px, `#6F766F`, tabular figures
   - Ticker, 16px/600
   - One-line descriptor, 13px, Text tertiary — populated from the existing `sector` field already returned by `GET /stocks/top` (`spec/api.md`); no new field, no new wiring
   - Thin 3px signal-strength bar: track `#1A1E1A`, filled portion lime `#C7FF3D` at 85% opacity — width formula per the "Flagged — score scale conflict" note below
   - Right-aligned score, 22px/650, tabular figures, **coloured by score band** (Green/Amber/Red tokens; **changed 2026-11-28** — previously neutral Text primary, which broke Standing Platform Rule 2) using the shared rule in "Score display" below — displayed as the raw score value (per the same note below), with a one-word status label directly below it: **"Strong"** in lime `#C7FF3D` if the score is in the Green band (≥66, same threshold as the standing color bands), **"Building"** in `#A4AAA3` otherwise (Amber/Red) — see the "Strong/Building threshold" note below
   - Row divider: 1px `#1A1E1A`; vertical padding 16px; press feedback: **opacity 0.6** while pressed (as built; the earlier "scale ~0.985" was never implemented and is dropped)
7. Tapping a row navigates to Stock Detail (`stock/[symbol]`) — **unchanged, not part of this pass**; only the navigation call site moves into the new row component.

> **Flagged — score scale conflict (needs user confirmation, not silently resolved):** the source design brief's copy ("Score 0–100" section-header label, and "width = the stock's score as a percentage") was written against a 0-100 mock. finwerse's real `overall_score` is **-100..100** (`spec/data.md`, and Standing Platform Rule 2: "all scores -100 to +100, same color bands everywhere"). Per that platform rule, this spec keeps the raw -100..100 value as the displayed score (not rescaled to 0-100, matching StockDetail and every other score display in the app) and normalizes the signal-strength bar's width as `(score + 100) / 2` (mapping the -100..100 domain to a 0-100% bar width) rather than treating the raw score as a literal percentage. The section-header label should read **"Score -100 to 100"** (or an equivalently accurate short label — exact wording is `code-generator`'s call within this constraint) instead of the brief's literal "Score 0–100," which would misstate the actual score domain to users. **Assumed: this resolution (raw score displayed, band-based bar normalization, corrected header label) — confirm before or during build**, since it deviates from the literal design-brief copy given, in favor of Standing Platform Rule 2.
>
> **Assumed — "Strong"/"Building" threshold:** the design brief specifies the two status words but not the cutoff between them. This spec ties it to the existing Green color-band threshold (≥66) rather than inventing a new cutoff, since that threshold is already the app's standing definition of "good" (`spec/roadmap.md` Key Constraints). Confirm this mapping is what's intended, or provide a different threshold.

**Home clarity fixes (2026-12-27; audit items 4 and 7, owner approved; built on staging 2026-12-27 (not on main); supersede the matching parts above).** Why in `spec/capabilities/stock-analytics-dashboard.md`.
- **Context sentence (item 4), fixed text, no claim about the day.** Exact copy:
  - Short: "Short is 7 to 30 days. The score leans most on recent price moves, and on news when we have it."
  - Medium: "Medium is 1 to 4 months. The score leans on price trends and on the company's finances."
  - Long: "Long is 4 to 12 months. The score leans on long price trends and on the company's finances."
  (True to `OVERALL_WEIGHTS` in `services/scoring.py`: technical leads everywhere; news is second for Short; finances second for Medium and Long. If those weights change, these lines are re-checked.)
- **Segments show the length (item 7).** Each Short / Medium / Long segment has two lines: the name, and under it "7-30 days" / "1-4 months" / "4-12 months" in the metadata size (12 px), same colour rules as the label; segment height grows to fit and stays at least 44 pt; `maxFontSizeMultiplier` 1.3 on both lines so large text does not break the row. Accessibility label of a segment: "Short, 7 to 30 days".
- **Signal bar (item 7): from the centre, in the band colour.** The track (4 px, raised from 3 for legibility; Divider colour) has a 1 px x 8 px centre tick in Text tertiary. The fill starts at the centre: a positive score fills to the right, length `score / 100` of the half-track; a negative score fills to the left, length `|score| / 100`; 0 shows no fill. Fill colour = `getBandColor(getBand(Math.round(score)))`, full opacity. **Reason for this choice over a 0-100 fill for positives:** scores run -100 to 100 and 0 means "no lean", so an empty bar at 0 is honest (the old `(score + 100) / 2` made 0 look half full); negatives remain visible (to the left, in the Weak colour) instead of being hidden; and it is the same bar the chat's `driver_list` uses, so the app has one bar language. Replaces the "always accent" fill and the `(score + 100) / 2` width.
- **Status word:** each row's word under the score is the band word, Strong / Okayish / Weak (from the shared helper on the rounded score; Strong in Positive, Okayish in Warning, Weak in Negative colour), replacing "Strong" / "Building", so Home uses the same words as the tip, Stock Detail and Ask AI (owner decision 2026-12-21: Weak / Okayish / Strong).
- **First-run tip (item 7).** Replaces "Scores run −100 to 100 — green is strong, red is weak." Exact copy: "Scores go from -100 to 100. Strong (green) is 66 or more. Okayish (amber) is 40 to 65. Weak (red) is under 40." (Cut-offs as `getBand` in `apps/mobile/src/theme/score-band.ts` applies them: under 40 is Weak, so 40 itself is Okayish; the standing rule's text "Red <40, Amber 41-65" leaves 40 unassigned and the code is followed.) The "Dismiss tip" control is unchanged.
- The section-header label stays "Score -100 to 100".
- **Error box link (audit item 10):** the load-error box ("Couldn't load the strongest signals...") gains a text link "Check connection" under "Tap to retry" that opens the connection screen (`app/connection.tsx`); this is now its only entry point (see "Screen: More" -> More fixes).

**States** (per `harness/patterns/ui-ux.md`'s bar — all required, not just the populated case):
- **Loading (initial):** header, search field, and segmented control render immediately (never blocked); the ranked-list area shows a skeleton (6 placeholder rows matching the row layout's shape) while `GET /stocks/top` resolves. Existing implementation already renders from local cache first when present (0ms) before the fresh fetch — preserve that pattern; only its visual treatment changes. **The top-stocks list is stored per timeframe** (`{tf, stocks}`): on a timeframe switch, rows fetched for another timeframe are never shown under the new label — the skeleton shows until the new timeframe's cache or fetch arrives. A fetch that fails while rows exist keeps them and shows "Couldn't refresh. Showing the last saved scores."
- **Search-active:** search field is non-empty (any length, from the first character — the old "Type at least 2 characters" hint is removed). The segmented control and context sentence stay visible and interactive (the timeframe only selects which overall score each row shows); the section header + ranked list swap for a "Search results" section header and search-result rows.
- **Search-results (populated):** see "Search behavior" below for row content. Rows omit the rank digit and signal-strength bar (no ranking/sector data in the index).
- **No-results:** the matcher returns nothing **and the query has settled (not stale)** — explanatory copy in the list area, e.g. "No stocks match '{query}'. Try a ticker or a company name, like 'Reliance' or 'HDFC'.", never a blank panel.
- **Empty-market-state:** `GET /stocks/top` returns an empty list for the selected timeframe (e.g. batch hasn't populated that bucket yet) — explanatory empty state (e.g. "No ranked signals yet for this timeframe. Check back after today's market update."), not a blank list.
- **Error/retry:** `GET /stocks/top` fails with no cached rows to show — copy "Couldn't load the strongest signals. Check your connection." (sentence case) in Negative colour on an Elevated box, plus a "Tap to retry" button (accent, sentence case, `accessibilityRole="button"`, whole box pressable; re-runs the fetch). **Changed 2026-11-28:** earlier copy ("Failed to load stocks. Please pull down to retry." in spec; "Failed to load stocks. Please try again." / "Tap to Retry" in code) is replaced; pull-to-refresh also still works but is not what the copy tells the user to do. If cached rows exist, they stay on screen and no error box shows. Never a raw error body or stack trace. **Known open item:** the sentence-case "Tap to retry" change was applied to Home and Impulse Analyzer only; these screens still render "Tap to Retry" in code: `(tabs)/health.tsx`, `(tabs)/portfolio.tsx`, `alerts.tsx`, `article/[id].tsx`, `news.tsx`, `stock/[symbol].tsx`. Align them in a later pass (copy-only change).

#### Search behavior (spec'd 2026-11-28; built, verified, pending deploy — rules in `spec/capabilities/stock-search.md`)

- **Local, instant, no debounce.** Results are computed synchronously on every keystroke from the on-device index (`search(index, query)`, a pure function — matching tiers, typo tolerance and ordering are in the capability file, not restated here). Expected cost is a few ms for ~2,440 rows; **target** under 50 ms per keystroke on a low-end Android device, to verify on hardware. As a cheap guard the query fed to the matcher goes through React's `useDeferredValue`, which keeps typing responsive and keeps the previous results on screen until the new render is ready (a `requestAnimationFrame` deferral is an acceptable alternative). No `setTimeout` debounce on the local path.
- **Never a spinner over the list.** The result list is never replaced by a spinner or blanked while results update. The single exception is the very first launch with no cached index while the download is in flight: a spinner row with "Getting the stock list…". If the download fails/exceeds 15 s the screen shows the message in the capability file (rule 22) and degrades to the legacy network search (which keeps its previous results on screen during requests).
- **Result row** (max 10): left column — ticker (16px/600) and beneath it, as **two separate `Text` nodes** (13px, Text tertiary — was 12.5px; as built the company name allows up to 2 lines, `numberOfLines={2}`, and the alias line is single-line with ellipsis): (1) the company name, title-cased, full legal name including "Limited" (noise-word stripping is matching-only); (2) only when the match came through an alias, a second line "Also known as {Alias}" (replaces the earlier single line "{Company name} · Also known as {Alias}"). Right column — the score block described under "Score display" below. Divider, padding and press feedback match the ranked list rows. Tap opens `stock/[symbol]` (Stock Detail) exactly as today.
- **Score display (shared by search rows and ranked-list rows — one helper, no duplicates):** both use `getBand` / `getBandColor` from `apps/mobile/src/theme/score-band.ts`; the local `scoreBandColor` function and its `66`/`40` constants in `index.tsx` are deleted. The band is computed on the **displayed integer**, `getBand(Math.round(score))`, so the number and colour can never disagree (65.6 displays 66 and is Green). The "Strong"/"Building" word uses the same rounded value (Strong when the rounded score is Green, i.e. >=66; Building otherwise; "Strong" in Positive colour, "Building" in Text secondary). Note `getBand` treats an integer 40 as Amber (Red is `< 40`); that is the shared helper's existing behaviour and is not changed here. Score text 22px/650 tabular figures. Score column: `minWidth: 56`, `flexShrink: 0`, right-aligned, `maxFontSizeMultiplier={1.6}` on the score and status `Text` so large Dynamic Type cannot push the name off-screen.
- **Empty-index / legacy scores:** an index that loads with zero items is treated as unavailable (legacy path + "Couldn't load the full stock list" message). The legacy `searchStocks` returns `overall_score` as `number | null`; a null score is never coerced to 0 and the row shows "No score yet".
- **Empty-score state (both lists):** when a row has no score (search rows with no entry in the scores map, or a top-list row with a null/undefined score), the score column still renders in the same reserved width: "—" (em dash) in Text tertiary at the score's size, with "No score yet" beneath in the status-label style (Text tertiary), instead of an empty column. It is not banded and shows no Strong/Building word. (Supersedes "A symbol with no score shows neither.")
- **Accessibility labels (rows):** every search row and every top-list row is `accessibilityRole="button"` with `accessibilityHint="Opens stock detail"` and an `accessibilityLabel` assembled as: "{SYMBOL}" + ", {Company name}" (when known; top-list rows use the company name when present, else the sector is not read) + ", also known as {Alias}" (only when matched via alias) + ", score {rounded score}, {Strong|Building}" or ", no score yet". Example: "RELIANCE, Reliance Industries Limited, also known as RIL, score 66, Strong". The rank digit and signal bar are not read separately (they are covered by the row label; the rank is announced as "rank {n}" first on top-list rows only).
- **Search input:** `accessibilityLabel="Search stocks by name or ticker"`, `accessibilityRole="search"`, `returnKeyType="search"`, `autoComplete="off"`, `spellCheck={false}`, `autoCapitalize="none"`, `autoCorrect={false}`; the enclosing `ScrollView` uses `keyboardDismissMode="on-drag"` (with the existing `keyboardShouldPersistTaps="handled"`). When the field is non-empty a trailing clear (x) control appears, `accessibilityRole="button"`, `accessibilityLabel="Clear search"`, hit target >=44x44pt (`hitSlop` allowed), which empties the query and returns to the ranked list. Placeholder colour is Text tertiary (4.5:1+ on Elevated after the contrast fix).
- **No flash of "No stocks match":** the no-results copy renders only when the deferred query has settled, i.e. `isStale === false` (`useStockSearch` exposes `isStale = query !== deferredQuery`). While stale, the previous rows stay on screen; if there are none yet (first keystroke), render nothing in the list area (not the no-results copy and not a spinner).
- **Legacy path** (index unavailable, network `GET /stocks/search`, query >=2 chars): while the request is pending and no rows are on screen, show an inline "Searching…" row (small spinner + text, as the first-launch row) **only after a 150 ms delay** (so a fast response never flashes a spinner); the legacy network request itself is debounced 300 ms (the only debounce in search). If the legacy request **failed** (network/server error — distinct from an empty result), show "Can't reach the market data service. Check your connection and try again." instead of "No stocks match"; "No stocks match" appears only for a successful empty result. `useStockSearch` therefore exposes a legacy `failed` flag in addition to `legacyPending`. Previous rows still stay on screen during a request (spinner-vs-previous-results rule below is unchanged).
- **Other Home accessibility/touch rules:** the Short/Medium/Long segments are `accessibilityRole="tab"` with `accessibilityState={{ selected }}`, and are >=44pt tall (padding raised from 12 so the segment is at least 44pt including the 13px label; the track container may carry `accessibilityRole="tablist"`); section titles ("Strongest signals", "Search results") are `accessibilityRole="header"`; the first-launch "Getting the stock list…" spinner row has `accessibilityRole="progressbar"` and `accessibilityLiveRegion="polite"` (and the label as its `accessibilityLabel`); the search result count ("{n} results" / "No results") is announced only once the query has settled (same `isStale` guard; never while legacy pending/failed or the index is loading) and **only when the message text changes**: on **iOS** via `AccessibilityInfo.announceForAccessibility`, debounced 500 ms (iOS has no live regions); on **Android** via a visually hidden `Text` node with `accessibilityLiveRegion="polite"` rendered on Android only (so there is no double announcement). It is not a single cross-platform live region. The first-run score tip's dismiss control keeps its "Dismiss tip" label.
- **Scores for rows** come from one cached all-overall-scores map for the selected timeframe (capability rule 24), never a per-keystroke request; changing the timeframe re-scores the visible rows in place without re-matching or clearing them.
- **Offline:** with a cached index, search works with no connection; scores shown are the cached ones; tapping a row is unchanged (Stock Detail needs the network).
- **Title-casing display name:** each word title-cased, except words with no vowel (`HDFC`, `NTPC`) which stay upper case. Known cosmetic imperfection: `ICICI` renders `Icici` — open question, not a blocker.
- Standing rules preserved: no buy/sell/avoid/invest language in any search copy; score bands and -100..100 scale unchanged; no raw sub-scores in results.

**Success Criteria**
- [ ] All 6 structural elements (header, search, segmented control, context sentence, section header, ranked list) render using only the Design System tokens above — no ad hoc colors/sizes.
- [ ] Switching the segmented control changes the context sentence copy to the exact text specified and re-fetches `GET /stocks/top` for the newly selected timeframe.
- [ ] Each ranked row's signal-strength bar width and score display are consistent with the -100..100 scale resolution above (no negative-width bars, no rescaled-looking score number).
- [ ] All 6 states (loading, search-active, search-results, no-results, empty-market-state, error/retry) render distinctly and are reachable via a real interaction (typing a query, an empty API response, a failed request).
- [ ] Tapping a ranked row or a search result navigates to `stock/[symbol]` for that ticker.
- [ ] Search criteria in `spec/capabilities/stock-search.md` (Experience section) hold: results from the first character, no spinner over the list once an index is cached, no network request while typing, offline search from cache, rows showing symbol + company name + band-colored score.
- [ ] The header bell is a non-interactive `View` (not a `Pressable`) with `accessibilityElementsHidden` and `importantForAccessibility="no"`; it is not reachable by a screen reader or focus. (Replaces the earlier "tappable with press feedback" criterion, which the shipped code never met.)
- [ ] A top-list row and a search row for the same symbol/timeframe show the same score colour; a score of 65.6 renders "66" in the Green colour with "Strong"; `index.tsx` contains no local band thresholds (grep for `66`/`40` constants finds none) and imports `getBand`/`getBandColor`.
- [ ] A row with no score shows "—" and "No score yet" in a column that keeps the same width as scored rows (no horizontal shift between rows).
- [ ] With `/stocks/top` failing and no cache, the screen shows "Couldn't load the strongest signals. Check your connection." and a "Tap to retry" button that re-fetches.
- [ ] Typing the first character never renders "No stocks match" before results settle; with the legacy path, a failed request shows "Can't reach the market data service. Check your connection and try again." and a pending request with no rows shows "Searching…".
- [ ] Search input, clear control, rows, segments, section titles and the first-launch spinner expose the roles, labels, hints and states specified under "Search behavior"; segments are >=44pt tall.
- [ ] After the 2026-11-28 token change, the contrast script exits 0 and the Home text pairs (placeholder, unselected segment label, error text, score tip, company/descriptor/meta/rank text) are >=4.5:1 in both themes.

### Screen: Stock Detail (`stock/[symbol].tsx`) — REDESIGNED 2026-08-25; stub sections removed 2026-08-26

**Purpose:** Give the user the full picture on one specific stock — its score and why it scored that way — reached from Home's ranked-row tap target or a search result. Same underlying feature (Feature 1, Stock Analytics Dashboard, `spec/roadmap.md` Build Status row 1) as Home; this is the detail view Home links to. See also `spec/capabilities/stock-analytics-dashboard.md`.

**Data source — real data, presentation-only redesign:** `GET /stocks/{symbol}/score` (`timeframe` param — `spec/api.md`), already wired via `getStockDetailScore` (`src/api/stockService.ts`). Response: `{symbol, timeframe, overall, technical, safety, sentiment, last_updated}`. No new endpoint, no new wiring.

**2026-08-26 reversal — stub sections removed, not stubbed:** the 2026-08-25 redesign spec'd this screen's price/chart, signal-drivers, and "more on this stock" sections as honest "coming soon" visual stubs — the one deliberate exception to the redesign's otherwise-universal "remove, don't stub" rule (see the nav-shell intro note above). The user explicitly rejected this treatment ("we don't have a chart, and it is not coming soon... if there are things which we don't have, just don't include them"). All three stub sections are removed from this spec entirely, below — no placeholder copy, no disabled controls, no "coming soon" text anywhere on this screen. The exception is retired; Stock Detail now follows the same rule as every other redesigned screen. The header row, timeframe control, score hero, and "Why this score?" pillar breakdown — all backed by real data — are unaffected. Full future-work reasoning for why these sections have no real data yet still lives in `spec/capabilities/stock-analytics-dashboard.md`'s "Known Gaps / Future Work."

**Structure (top to bottom):**

1. **Header row.** Back button — chevron-left, same 38x38 `#131613` rounded-icon pattern as Home's header icon, navigates back. Ticker, 28px/700 weight (RN `fontWeight` string, matching Home's established workaround), left-aligned; directly below it, company descriptor "· NSE" at 13.5px, `#A4AAA3`. Right-aligned: favorite/watch toggle button, same 38x38 rounded-icon pattern, star icon — outline `#A4AAA3` when unfavorited, filled lime `#C7FF3D` when favorited. **Functional, but session-local only:** tapping toggles local component state; there is no `Watchlist` table or endpoint in `spec/data.md`/`spec/api.md` today, so the favorited state does not persist across app restarts or sync across devices. This is a known, deliberate limitation for this pass, not a bug — flagged in `spec/capabilities/stock-analytics-dashboard.md` as future work.

2. **Timeframe control.** Carried over from the existing screen (the short/medium/long pill switcher), restyled to Home's segmented-control token (track `#131613`; selected: lime `#C7FF3D` background, `#090B0A` text; unselected: transparent background, `#A4AAA3` text) instead of its current ad hoc emoji-pill styling. Still the same 3-way selector driving the `timeframe` query param on `GET /stocks/{symbol}/score` — no behavior change, presentation-only. **Assumed:** the source design brief for this screen doesn't explicitly re-spec this control (it starts from the score hero downward), but the screen cannot drop it — timeframe scoping is a Standing Platform Rule (three fixed buckets) and the score hero/pillar breakdown are timeframe-scoped data that has to come from somewhere. Confirm this restyle-in-place treatment is what's intended.

3. **Score hero.** Large score, 50px/600 weight, tabular-nums, colored per the standing score bands (Red <40, Amber 41-65, Green 66-100), immediately followed by "/ 100" in `#6F766F` (fixed literal suffix text for this element — displays the real -100..100 `overall` value un-rescaled; the "/ 100" is decorative copy for this element only, not a claim the scale is 0-100. This intentionally differs from Home's own score-domain label wording — different UI elements with different appropriate phrasing, not a fact to reconcile between them). Below it, a status pill: dot + "{status} momentum" text.

   **Status pill mapping (3-way, tied to the standing color bands — decided here since the design brief only gave one positive-band example):**

   | Band | Score range | Status word | Pill text | Color (dot + text) |
   |---|---|---|---|---|
   | Green | 66-100 | Strong | "Strong momentum" | lime `#C7FF3D` — matches the design brief's own literal example and the Design System token table's "positive-momentum" allowed use of the accent color |
   | Amber | 41-65 | Steady | "Steady momentum" | Warning `#FFB84D` |
   | Red | <40 | Weak | "Weak momentum" | Negative `#FF6B67` |

   "Steady" and "Weak" are chosen to fit the brief's own "{status} momentum" grammatical pattern while staying descriptive rather than a raw judgment (Design System philosophy: "Needs attention," not "Bad"); none of the three imply buy/sell/avoid/invest (Standing Platform Rule 1).

**Removed from design (no fabricated data, no stub — 2026-08-26):** the design brief called for a price + chart section directly below the score hero (current price, daily change, % change; a line chart with 1D/1W/1M/3M/1Y segments, minimal gridlines, scrub-to-see-tooltip). No price-fetching code or endpoint exists anywhere in `apps/mobile` or `spec/api.md` today. This section — including any "coming soon" copy, disabled timeframe-segment control, or placeholder chart glyph — is removed entirely, not rendered in any form. The screen goes directly from the score hero (item 3 above) to "Why this score?" (item 4 below). See `spec/capabilities/stock-analytics-dashboard.md`'s "Known Gaps / Future Work" for what real price/chart support would require.

4. **"Why this score?" section.** Heading "Why this score?", 19px/650 weight. Three pillar rows — Technical, Safety, Sentiment, in that order — each: label (left) + numeric value (right-aligned, colored per the standing score bands) or "Not Available" text (existing behavior, restyled, not changed — per `spec/data.md`, `sentiment_score_*` is the only pillar field that can hold `"Not Available"`; `technical_score_*`/`safety_score_*` are always numeric) + a one-line explanatory note below the label + an optional thin progress bar (track `#1A1E1A`, filled lime `#C7FF3D`, present only when the pillar has a numeric value; absent — not zero-width — when "Not Available"). Progress bar width uses the same -100..100-to-0-100% normalization as Home's signal-strength bar: `(score + 100) / 2`.

   **Explanatory note mapping (deterministic, band-derived — decided here since the backend returns no free-text explanation for any pillar):**

   | Pillar | Green (66-100) | Amber (41-65) | Red (<40) | Not Available |
   |---|---|---|---|---|
   | Technical | "Strong price structure and momentum" | "Mixed price signals, no clear direction" | "Weak price structure, momentum under pressure" | n/a — always numeric |
   | Safety | "Strong financial stability" | "Average financial stability" | "Financial stability concerns" | n/a — always numeric |
   | Sentiment | "Strong positive sentiment" | "Mixed sentiment signals" | "Weak sentiment signals" | "No recent signal" |

   The Technical-Green and Safety-Amber notes match the design brief's own given copy exactly ("Strong price structure and momentum," "Average financial stability"); the Not Available copy uses "No recent signal" per the brief's own explicit rule (not "N/A," not "Insufficient recent signal" — avoids false precision, matches the existing screen's already-correct N/A handling, which this redesign keeps and only restyles). None of these notes use buy/sell/avoid/invest framing (Standing Platform Rule 1) — they describe the stock's signal state, never an instruction to the user.

**Removed from design (no fabricated data, no stub — 2026-08-26):** the design brief also called for a "Signal drivers" section (Momentum / Trend strength / Volume confirmation / Financial safety, each a tappable evidence row) and a "More on this stock" section (five expandable disclosure rows: Fundamentals, Earnings & financials, News & sentiment, Peer comparison, Score history). No per-driver breakdown is computed or stored anywhere in `spec/data.md`'s score tables, and none of the five disclosure rows have a backing data source today. Both sections — including any "Coming soon" row text, disabled chevrons, or expandable stub bodies — are removed entirely, not rendered in any form. `spec/capabilities/stock-analytics-dashboard.md`'s "Known Gaps / Future Work" tracks what each would need before it could be a real, un-stubbed feature.

**"Ask AI about this" (2026-12-27; audit item 9, owner approved; built on staging 2026-12-27 (not on main)).** Checked 2026-12-27: the screen has no Ask AI entry today. At the bottom of the Finwerse score card (after its pillar rows), one full-width secondary button: chat icon + "Ask AI about this" (Text primary on secondary surface, 44 pt minimum height, `accessibilityRole="button"`, `accessibilityHint="Opens Ask AI with a question about this stock"`). Tap: switch to the Ask AI tab with the route parameter `ask` = "Why does <SYMBOL> have this score for <range>?", the range being the Finwerse score card's selected tab (7-30 days / 1-4 months / 4-12 months); the question is filled into the message box, not sent (`ask-ai-chatbot.md` K2, K3). Shown also when the score failed to load (the question still makes sense); hidden while the screen's first load is in progress.

**States** (per `harness/patterns/ui-ux.md`'s bar):
- **Loading:** header (back button, ticker, favorite toggle) and the timeframe control render immediately; the score hero and "Why this score?" section show a skeleton (matching their final shape) while `GET /stocks/{symbol}/score` resolves. **Scores card (owner 2026-12-24, "the card is blank and smaller, then grows; the tab is white then blue"):** its title and tabs render from the first frame; while the first copy loads, its body is a placeholder built from the real tiles' styles and line heights (move tile, two ring tiles, one box, rank and footer lines: every stored row has one box and a rank), so nothing below moves when the numbers arrive. A saved copy under 10 minutes old is shown without asking the server. Home starts loading the scores, the scores card and the company name when a finger touches a stock (`src/stock/warm.ts`), and the header shows the name on its first frame when it is in memory. A segmented control keeps the selected segment's own colour until its sliding highlight is placed.
- **Error/retry:** `GET /stocks/{symbol}/score` fails (including `404` — symbol not found) — human copy naming what failed ("Couldn't load {symbol}'s score. Please try again." or, for a 404 specifically, "We don't have data for {symbol}.") plus a tap-to-retry action, scoped to the score-hero/pillar area only (header and timeframe control still render — an error on the score fetch doesn't blank the whole screen). Never a raw error body or stack trace.
- **Populated:** score hero + pillar breakdown render real data. Nothing else renders below the pillar breakdown — this is the full screen this pass, not an in-between state waiting to resolve into something else.

**Success Criteria**
- [ ] Header, timeframe control, score hero, and "Why this score?" section render using only Design System tokens — no ad hoc colors/sizes.
- [ ] Switching the timeframe control re-fetches `GET /stocks/{symbol}/score` for the newly selected timeframe and updates the score hero + pillar breakdown; behavior is unchanged from the existing implementation, only presentation changes.
- [ ] The status pill's text/color follows the 3-way mapping above exactly, matching the standing score-band thresholds (Red <40, Amber 41-65, Green 66-100) — no new threshold invented.
- [ ] Each pillar row's explanatory note and progress-bar presence/absence follow the deterministic mapping above; "Not Available" never renders as `0` or with a filled progress bar.
- [ ] The favorite toggle changes visual state on tap (star outline ↔ filled lime), does not error or crash, and does not persist across an app restart (no backend call, by design this pass).
- [ ] No "coming soon" text, disabled control, placeholder chart, or stub disclosure row renders anywhere on this screen — the price/chart, signal-drivers, and more-on-this-stock sections are entirely absent, not present in stub form; the screen goes directly from the score hero to "Why this score?" with nothing below it.
- [ ] All 3 states (loading, error/retry, populated) render distinctly and are reachable via a real interaction (a failed/slow request, a valid symbol).

### Screen: Portfolio (`portfolio.tsx`) — REDESIGNED 2026-08-25 (spec'd, not yet built)

**Purpose:** Let a user see and manage their manually-tracked equity portfolio — add, edit, sell (fully or partially), and delete positions, and understand invested capital and realized standing at a glance. Same underlying feature (Feature 2, Portfolio Connect, `spec/roadmap.md` Build Status row 2) as the existing screen; see `spec/capabilities/portfolio-connect.md`. Full CRUD already works today — this is a presentation-only redesign, not a data-plumbing rebuild.

**Data source — unchanged, no new wiring:** `GET/POST/PATCH/DELETE /portfolio/holdings`, `POST /portfolio/holdings/{id}/sell` (`spec/api.md`), all already wired via `usePortfolioStore`. Symbol autocomplete unchanged (`searchStocks`, same as Home's search).

**Structure (top to bottom):**
1. **Header row.** "Portfolio" title, screen-title token (30px/650, Text primary `#F5F7F2`); directly below, "{N} position(s)" subtitle, 13px, Text secondary `#A4AAA3` — same copy pattern as today, restyled.
2. **Portfolio summary, via typography, not cards.** Total invested amount across Held holdings (`Σ quantity × avg_price`) as a large numeral — Major-numeral size (44-56pt, same size class as a Major score, but Text primary color, never score-colored, since this is a rupee amount not a score). Directly below: total realized P&L across Sold holdings (`Σ (sold_price − avg_price) × sold_quantity`, existing per-card math, newly aggregated here) in a calm semantic color — Positive `#B8F35A` if ≥0, Negative `#FF6B67` if <0 — never rendering the whole screen in an alarming color, per the Design System's calm philosophy.
3. **"View portfolio health →" link row** (judgment call, documented — see Simplified section below): a single text row, Body token, Text secondary `#A4AAA3` + trailing chevron, tapping it navigates to the Health tab. No new fetch — purely a navigation affordance.
4. **Filter row** (All / Held / Sold), restyled to the segmented-control token language: track `#131613`; selected segment lime `#C7FF3D` background + `#090B0A` text; unselected transparent + `#A4AAA3` text. Same counts in each label as today ("All (N)", "Held (N)", "Sold (N)").
5. **Holdings list**, each row restyled to a premium list-item card (elevated surface `#131613`, 14-18px corner radius):
   - Ticker (16px/600, Text primary) + status pill — HELD (lime-tinted) / SOLD (secondary-surface `#191D19`, Text tertiary).
   - Held rows: quantity · avg buy price · total invested, inline (Text secondary labels, Text primary values) — tightened from today's 2-column grid into a single inline row per the design's list-item language.
   - Sold rows: sold qty · sold price · realized P&L (with %, colored Positive/Negative), inline.
   - Holding-period tag (SHORT/MEDIUM/LONG), small secondary-surface pill, Text tertiary.
   - Purchase/sold date line, 12px, Text tertiary — unchanged content, restyled.
   - Row divider `#1A1E1A`.
6. **Row actions** — existing tap-based Edit / Mark as Sold / Delete buttons, kept exactly as-is functionally (see Simplified section below re: swipe gesture), restyled to token colors: Sell → Positive `#B8F35A`-tinted, Delete → Negative `#FF6B67`-tinted, Edit → neutral secondary-surface.
7. **"+ Add Stock" FAB**, restyled to the accent token (lime `#C7FF3D` background, `#090B0A` text), same position/behavior. The existing Add/Sell/Edit modals are unchanged functionally — their surfaces/inputs restyle to the token system (elevated-surface `#131613` inputs, `#1A1E1A` borders) without rearchitecting the modal flows or fields.

**Removed from design (no fabricated data):**
- **Portfolio-value sparkline/trend chart** — no portfolio-value-history data exists anywhere (no table or endpoint in `spec/data.md`/`spec/api.md` tracks a portfolio's total value over time; `StockHistoricalScore` is per-stock technical score history, not a portfolio value series). Removed entirely, not stubbed.
- **"Today's change" stat** — no live/daily price-change data exists anywhere in the API (no price-feed endpoint at all — consistent with Stock Detail's own price/chart stub finding, `spec/capabilities/stock-analytics-dashboard.md`). Removed; the summary shows only real aggregates computed from actual holdings data (invested amount, realized P&L).

**Simplified from design (documented, not silent):**
- **Mini health-gauge / technical-safety-diversification bars borrowed from Health** — simplified to the single "View portfolio health →" link-out row (item 3 above) rather than wiring a second `GET /portfolio/health` fetch into this screen. Judgment call: a second fetch of the same data Health's own tab already owns would be new data-plumbing, not a restyle, and would risk the two screens drifting out of sync with each other.
- **Per-holding score badge** — simplified out entirely (not shown). Showing a real score per holding would require a new per-symbol `GET /stocks/{symbol}/score` fetch per row (N+1 calls) — new wiring beyond this pass's presentation-only scope, not a restyle. If a per-holding score becomes a real requirement, it should be scoped as its own small capability change (e.g. a portfolio-holdings-with-scores endpoint), not bolted on here.
- **Swipe-to-reveal Edit/Sell gesture** — simplified to the existing tap-based action buttons. Confirmed: no gesture-handling library (`react-native-gesture-handler`, `Swipeable`, `reanimated` gesture APIs) exists in `apps/mobile/package.json` today, and this pass does not add one.

**States** (per `harness/patterns/ui-ux.md`'s bar):
- **Loading (initial):** header, summary, and filter row render immediately once holdings begin fetching; the list area shows a skeleton (matching the row shape) while `GET /portfolio/holdings` resolves — same treatment as Home's skeleton rows.
- **Populated:** real holdings render per the structure above.
- **Filtered-empty:** the selected filter (Held/Sold) has zero matching holdings while others don't — existing copy kept, restyled ("No sold positions yet." / "No portfolio positions yet.").
- **Empty (no holdings at all):** existing copy kept, restyled ("Add your stocks to unlock real-time Portfolio Health analysis.").
- **Error/retry:** `usePortfolioStore`'s `error` is set — human copy ("Couldn't load your positions. Please try again.") plus tap-to-retry, scoped to the list area only (header, summary, filter row, and FAB still render). **New this pass** — the existing screen does not render an error state today; adding one is required to meet the states bar, not a data or scope change.

**Success Criteria**
- [ ] Header, summary, filter row, and holdings list all render using only Design System tokens — no ad hoc colors/sizes.
- [ ] The summary's invested amount and realized P&L are computed from real holdings data only — no fabricated "today's change" or chart anywhere on the screen.
- [ ] Tapping "View portfolio health →" navigates to the Health tab with no new network call fired from this screen.
- [ ] Add / Edit / Sell / Delete all function exactly as today (same modals, same validation, same store calls) — only their visual presentation changes.
- [ ] No per-holding score badge, sparkline, or "today's change" value renders anywhere — confirms the two Removed items above are actually absent, not silently present in a different form.
- [ ] All 5 states (loading, populated, filtered-empty, empty, error/retry) render distinctly and are reachable via a real interaction.

### Screen: Portfolio Health (`health.tsx`) — REDESIGNED 2026-08-25 (spec'd, not yet built)

**Purpose:** Give a portfolio-health snapshot — an overall weighted score, technical/safety/sentiment evidence, sector diversification vs. an ideal reference, and (on demand) an AI-generated narrative naming the worst holdings. Same underlying feature (Feature 3, Portfolio Health, `spec/roadmap.md` Build Status row 3); see `spec/capabilities/portfolio-health.md`.

**Data source — unchanged, no new wiring:** `GET /portfolio/health?timeframe=...` (`spec/api.md`) via `useHealthStore.fetchHealth`. Presentation-only redesign.

**Structure (top to bottom):**
1. **Header row** (new this pass — the existing screen has no title at all): "Portfolio Health" title, screen-title token, Text primary. Added for consistency with every other redesigned screen in this initiative, not a data change.
2. **Timeframe control** — 3-way segmented control (Short/Medium/Long), restyled to Home's segmented-control token, replacing the current ad hoc `#333`-bordered toggle. Drives the `timeframe` query param, unchanged behavior.
3. **Score hero.** Overall score rendered as a semi-circle gauge, arc fill proportional to `(score + 100) / 2` (same -100..100-to-0-100% normalization as Home's signal-strength bar and Stock Detail's pillar bars), arc color per the standing score bands (Red <40, Amber 41-65, Green 66-100). Score numeral centered at Major-score size (44-56pt), tabular-nums, colored per band, with "/ 100" decorative suffix (real -100..100 value displayed un-rescaled, same pattern as Stock Detail's hero). Below the gauge: Green Score / Red Score (existing `healthData.green_score`/`red_score`, real data), Green in Positive `#B8F35A`, Red in Negative `#FF6B67`.
4. **Evidence rows** (not repeated identical cards) — Technical, Safety, Sentiment, in that order: label (left) + numeric value or "Not Available" (right, colored per band; `sentiment_score` is the only nullable field per `healthData`'s shape, matching Stock Detail's pillar "Not Available" handling) + thin progress bar below (same `(score+100)/2` normalization), present only when numeric.
5. **Diversification section.** Section header + diversification score numeral inline, colored per band. Sector allocation — actual vs. ideal — via the existing two horizontal stacked bars ("Your Allocation" from real `healthData.sectors`; "Ideal Reference" from the existing 10-equal-sectors reference), restyled: bar track `#1A1E1A`, segment colors keep the existing categorical palette (sector-identity colors are exempt from the single-accent-color rule — they encode category, not status/selection state).
6. **Sector summary sentence** — the one real `sector_summary_sentence` string (Body token, Text secondary), directly below the bars. See Simplified section below re: the design's ranked "Diagnostics" list.
7. **AI Bottleneck Report button** — restyled to a lime `#C7FF3D` filled button with a sparkle icon and `#090B0A` text, functionally unchanged: navigates to the Ask AI tab and auto-sends the existing prompt template via `sendMessage` (same 300ms transition delay). **Updated 2026-12-19: the former buy/sell-language exception is removed (owner decision; Standing Platform Rule 1, `spec/capabilities/portfolio-health.md`).** The report must be rewritten in descriptive wording in a later code change; this restyle neither carries nor extends any exception. The handoff itself is kept.
8. **Holdings Impact list** — per-holding rows (ticker, weight %, overall/technical/safety scores), restyled to the same list-item language as Portfolio's holdings cards (elevated surface, row dividers) for visual consistency between the two screens. Content and server-side worst-to-best sort unchanged.

**Removed from design (no fabricated data):**
- **"Health over time" trend line chart** — no historical portfolio-health-score time series exists anywhere (`StockHistoricalScore` is per-stock technical score history, not a portfolio-level health score, and nothing computes or stores a dated portfolio health score). Removed entirely — not stubbed, per this batch's explicit remove-over-stub instruction.

**Simplified from design:**
- **Ranked "Diagnostics" list** (numbered issues with severity + action links) — simplified to displaying the one real `sector_summary_sentence` string prominently (item 6 above), existing behavior restyled only. No per-issue severity or action links — none of that is backend-computed or stored anywhere.

**States** (per `harness/patterns/ui-ux.md`'s bar):
- **Loading:** existing `loading && !healthData` check — restyle to a skeleton matching the gauge + evidence-row shape, replacing the current spinner-only treatment.
- **Error:** `useHealthStore`'s `error` is set — **fixed this pass:** the current implementation renders the raw `error` string directly in red text, which violates `harness/patterns/ui-ux.md`'s "never a raw error body" rule; replace with human copy ("Couldn't load your portfolio health. Please try again.") plus tap-to-retry.
- **Empty portfolio:** per `spec/capabilities/portfolio-health.md`, `GET /portfolio/health` returns an all-zero response for an empty portfolio, not an error — **new this pass:** add a distinct "You haven't added any holdings yet" explanatory state instead of rendering a confusing all-zero gauge (0/100, empty evidence rows), since the existing implementation doesn't special-case this today.
- **Populated:** real data renders per the structure above.

**Success Criteria**
- [ ] Header, timeframe control, score hero, evidence rows, and diversification section all render using only Design System tokens — no ad hoc colors/sizes.
- [ ] Switching the timeframe control re-fetches `GET /portfolio/health` and updates every section; behavior unchanged from today, only presentation changes.
- [ ] No "Health over time" chart or per-issue ranked diagnostics list renders anywhere — confirms the Removed/Simplified items above.
- [ ] The Bottleneck Report button's chat-tab handoff behavior (navigation + auto-sent prompt) is unchanged. (Updated 2026-12-19: it is no longer an exception, buy/sell-adjacent language is not allowed anywhere; the shipped report still contains some until it is rewritten, `portfolio-health.md`.)
- [ ] The error state shows human copy and a retry action, never the raw error string (fixes the identified gap).
- [ ] An empty portfolio shows the new explanatory empty state, not a confusing all-zero gauge.
- [ ] All 4 states (loading, error/retry, empty-portfolio, populated) render distinctly and are reachable via a real interaction.

**Health fixes (2026-12-27; audit item 8, owner approved; built on staging 2026-12-27 (not on main); supersede items 2 and 7 and the empty state above where they differ).** Rules H1-H5 in `spec/capabilities/portfolio-health.md`.
- **Empty state:** title "You haven't added any holdings yet", body "Add a stock to see how strong your portfolio is and how spread out it is.", primary button "Add your first stock" (accent filled, 44 pt) that opens the existing `AddHoldingModal` on this screen; on success the health data is fetched again.
- **Timeframe control:** two-line segments as on Home (name plus "7-30 days" / "1-4 months" / "4-12 months"). Directly under it, Text secondary, 13 px: "Scores here use Medium (1-4 months) for every holding. Your own holding periods are not used." (period name and range follow the selection).
- **Report (replaces item 7's auto-sent chat prompt):** the button reads "What's holding your portfolio back" (accent filled, sparkle icon kept). Tapping it calls `POST /portfolio/health/bottleneck-report` with the selected timeframe and shows, under the button, a card titled "What's holding your portfolio back · Medium (1-4 months)": loading line "Reading your portfolio…" (no spinner over the rest of the screen), the report text, the footer "Not advice. This describes your scores; it does not tell you what to do." in Text tertiary, and a text link "Ask AI about this" that opens Ask AI with "What is weak in my portfolio for Medium (1-4 months), and why?" filled in, not sent (`ask-ai-chatbot.md` K2). Error: "Couldn't make the report. Please try again." with "Try again". Changing the timeframe clears the card (the report was for the old period). The word "Bottleneck" appears nowhere on screen.

### Screen: Ask AI (`chat.tsx`) — REDESIGNED 2026-08-25 (spec'd, not yet built)

**Purpose:** Let the user ask free-text questions about a stock, their portfolio, technical indicators, fundamentals, news/Twitter sentiment, or NSE filings, and get a streamed plain-English answer — also the landing point for Portfolio Health's Bottleneck Report handoff. Same underlying feature (Feature 4, Ask AI Chatbot; full agent design in `spec/agent.md`); see `spec/capabilities/ask-ai-chatbot.md`.

> **Superseded in part by "Ask AI rebuild — mobile changes" below (spec'd 2026-12-19; v2 screen built behind `EXPO_PUBLIC_CHAT_V2`, default off).** When the flag is turned on, the data source, the 500-character limit, the plain-text response rendering (item 6), the clear-history button, the loading indicator copy and the in-thread error handling described in this redesign are replaced as stated there. Until then this section describes the shipped screen.

**Data source — unchanged, no new wiring:** `POST /chatbot/ask` (`spec/api.md`) via `useChatStore.sendMessage`. Presentation-only redesign — does not touch the request/response contract and does not resolve the already-tracked "no markdown rendering" known gap (`spec/ui.md`'s mobile screens table, above) — that gap is unaffected by this restyle.

**Structure (top to bottom):**
1. **Header row**, restyled to tokens: "Ask AI" title at the Design System's section-title size (18-20px/650, Text primary) rather than the current larger ad hoc 22px/800 — deliberately more modest than Home/Portfolio's screen-title size, since this is a tab-level header, not a full landing-screen moment. Subtitle unchanged copy ("Finwerse Intelligence & Analysis", 12px, Text tertiary). Clear-history button — small secondary-surface `#191D19` pill, only rendered when `messages.length > 0` (unchanged behavior).
2. **Empty state.** Existing copy kept as-is ("What would you like to analyze?" headline + subtitle) — **decision:** the design brief's own example wording ("What would you like to understand?") is not substituted in; the shipped app's copy is already on-brand and this pass restyles, it doesn't rewrite product copy without being asked. Sparkle icon circle restyled to tokens. The existing 4 suggestion chips keep their exact copy, restyled to the list-row language (elevated surface `#131613`, trailing arrow icon) replacing the current bordered-pill look.
3. **Message list.** User and assistant bubbles both restyled to neutral token surfaces — user: elevated surface `#131613`, Text primary; assistant: secondary surface `#191D19`, Text primary/secondary — **decision:** lime accent is deliberately NOT used for the user bubble, since the Design System's token table reserves lime for "selected / actionable / primary-interaction / positive-momentum," not decorative bubble backgrounds. Bot avatar (small circular icon, secondary-surface background, lime sparkle icon) kept, restyled to tokens.
4. **Typing/loading indicator**, restyled: a three-dot pulse animation (replacing the current spinner + "Analyzing data..." text) using the Design System's micro-interaction motion token (120-250ms per-dot stagger), dots in Text tertiary pulsing toward Text secondary. This is a fresh application of the redesign's existing motion tokens for this screen, not a reused pre-built component from Home/Stock Detail (neither of those screens has a dot-pulse pattern in the shipped code today — both use static skeleton blocks for their loading states).
5. **Composer**, restyled to a premium floating-input treatment: input field on elevated surface `#131613`, no heavy border, 12px radius; send button as a circular lime `#C7FF3D` accent button — **not** the current WhatsApp-style rounded-pill/green-circle look. Same disabled-while-streaming behavior, same 500-char limit, unchanged.
6. **Response layout.** **Decision, documented:** no structural title/score-line parsing is added to the streamed response. The backend returns a single plain-text string (`spec/agent.md`) with no structural markers (no JSON, no delimiter convention); building client-side ticker-detection/regex parsing to fake structure risks misrepresenting the AI's actual answer for a benefit that doesn't exist today. The response renders as restyled plain-text (Body token, 15-17px) inside the assistant bubble — same rendering approach as today, tokens only.
7. **In-thread error handling** — unchanged: a failed request still renders as a normal assistant-bubble message ("Sorry, I encountered an error. Please try again.") rather than a separate screen-level error state; restyled with a subtle Negative `#FF6B67`-tinted bubble border to visually distinguish it as an error response, without inventing new error-state machinery.

**Removed from design:** none — this screen's design brief maps cleanly onto real, already-wired data (the chat request/response itself); nothing here required fabricating data.

**States** (per `harness/patterns/ui-ux.md`'s bar):
- **Empty:** `messages.length === 0` — empty-state headline + 4 suggestion chips.
- **Populated:** message thread renders, auto-scrolls to the latest message (unchanged).
- **Streaming:** the pending assistant message renders the dot-pulse typing indicator in place of content.
- **In-thread error:** the apology message renders in an assistant bubble with the Negative-tinted border (item 7 above) — not a separate screen state.

**Success Criteria**
- [ ] Header, empty state, message bubbles, and composer all render using only Design System tokens — no ad hoc colors/sizes.
- [ ] Sending a message (typed or via a suggestion chip) still calls `POST /chatbot/ask` unchanged and streams into the same assistant-message bubble.
- [ ] The typing indicator is a dot-pulse animation, not the previous spinner+text treatment.
- [ ] No structural parsing of the response is added — the response renders as plain restyled text, confirming the documented decision above.
- [ ] The Bottleneck Report handoff from the Health tab (auto-sent prompt via `sendMessage`) still lands correctly in this screen's message thread.
- [ ] All 4 states (empty, populated, streaming, in-thread error) render distinctly and are reachable via a real interaction.

### Ask AI rebuild — mobile changes (spec'd 2026-12-19; v2 screen built on `staging` 2026-12-20 behind `EXPO_PUBLIC_CHAT_V2`, default off; `apps/mobile` only)

**Scroll position (bug fix 2026-12-22):** the message list stays pinned to the newest message: it jumps to the end when a chat opens or is switched, when the user sends a message, and, while the reader is at (or within 80 pt of) the bottom, whenever the content grows or the list gets shorter (keyboard, composer, error bar). The jump is repeated after layout settles, because long answers measure their cards after the first frame. A reader who scrolls up to read an earlier answer is left where they are. Logic in `apps/mobile/src/chat/scroll.ts`, tested in `chat.test.ts`.


**Build status (2026-12-20).** Built behind the flag `EXPO_PUBLIC_CHAT_V2` (default off; with the flag off the current screen and `POST /chatbot/ask` are unchanged). Built: the SSE client through `expo/fetch` (still **unverified on a device for SDK 57**), the notice and consent gate (the notice text is a placeholder draft for owner and legal review), choice chips, the confirm card (destructive confirms use the Negative style), feedback, the threads list, delete-my-chats (a `404` on delete counts as success), screen-reader announcements for new messages, and link domains shown. **Not done:** device testing, flipping the flag, owner review of the notice text, removal of the old screen path after the app update is out (owner decision: remove once the new one is built). Items below are the design; where this paragraph and an item differ, this paragraph states what is built.

**Purpose:** change the Ask AI screen (`chat.tsx`) to work with the rebuilt agent (`spec/agent.md`, `spec/capabilities/ask-ai-chatbot.md`) and its contract (`spec/api.md` -> "Ask AI chatbot (rebuild)"). `apps/web` is not touched (it stays a static prototype, `spec/roadmap.md`). Follow `harness/patterns/ui-ux.md` and the existing Design System in this file (tokens by **role name**: Text primary/secondary/tertiary, elevated surface, secondary surface, accent, Positive/Negative/Warning, divider; the hex values quoted in the Ask AI redesign above predate the 2026-08-25 palette replacement and are not repeated here). No new ad hoc colours or sizes. `/design-review` applies to the build.

**Changes (top to bottom of the experience):**
1. **Real streaming.** The screen consumes the event stream (`token`, `tool_status`, `choices`, `confirm`, `done`, `error`), not a whole-text response. A streaming-capable fetch (for example Expo's `expo/fetch`, **Unverified for SDK 57; confirm at build**, otherwise an event-source library) replaces the current whole-response `axios` call for this route. Tokens append to the assistant bubble as they arrive (they are the already-verified answer, so text never changes after it appears). Each user message carries a fresh `client_message_id`; a retry after a dropped connection reuses it.
2. **Live status lines.** Between sending and the first token the bubble shows the three-dot pulse plus the latest `tool_status.label` ("Checking the latest price...") in Text tertiary, replacing the generic dots-only wait; labels are plain text from the server; with reduced-motion on, the dots are static. Never a fake progress bar.
3. **Server-held history.** No messages are persisted on the device. Opening the screen loads the caller's most recent thread (`GET /chat/threads`, `GET /chat/threads/{id}`) or an empty new thread; a "Chats" control in the header opens a list of threads (title, last active) to switch or start a new one. The old header clear-history pill is replaced by this control and the delete-chat control below.
4. **Choice lists.** A `choices` event renders a card in the list-row language: the prompt, then one tappable row per option (label, optional sublabel), minimum 44 pt touch target, and a "Type instead" field when `allow_free_text`. Tapping a row sends `resume`; the card then becomes read-only and shows the chosen option. After `expires_at` (15 minutes) the card is disabled with "This question has expired, ask again". A new unrelated message while a card is open simply sends (the server drops the old question).
4a. **Button questions (2026-12-20, D8, D9, D10).** The same `choices` card carries the short button questions: "Record it in my portfolio" / "Analyse this trade" for a past-tense trade statement; "Add this trade" (or "Add a trade", or "Record the sale") / "Never mind" when a trade to analyse is not saved; "Top scored stocks" / "Check a specific stock" / "Review my portfolio" when the router is unavailable and the request is unclear. With two or three options the rows may be shown as buttons; touch targets, expiry, read-only-after-choice and typed-text behaviour are unchanged, and a typed "record" or "analyse" works as the tap (`ask-ai-chatbot.md` rules 15b, 21e, 21f). The add-this-trade confirmation is the ordinary confirmation card of item 5, listing every detail (stock, quantity, purchase and sale dates and prices, the gain or loss, shares remaining for a partial sale). No new component.
5. **Confirmation cards.** A `confirm` event renders a card that states in plain words exactly what will change (the `summary` and its `fields`, e.g. "Add 10 shares of TCS at 3,500.00"), with **Confirm** (primary) and **Cancel** (secondary) controls that call `/chat/confirm`. A destructive action (removing a holding, deleting an alert) names what will be lost and uses the Negative role for its Confirm control. Both controls disable immediately on tap (no double submit); the result appears as the next assistant message; an expired card is disabled with the same expiry wording. Typing "yes" (or "confirm") also confirms, under the server's safeguards (C16, closed; 15-minute window, single pending action, exact word only); any other typed text is a new message and the card is dropped. When the old chat endpoint has been removed (C21, closed), a build of this screen that gets the "app update needed" response shows the plain message "Ask AI is being updated. Please update the app to keep using it." in place of the chat, not a raw error.
5a. **Placeholder, pending cards and the streaming state (decided 2026-12-20 after the phone test).** The empty assistant placeholder bubble must not render before a pending card (`choices` or `confirm`) or before the first token; until then only the status line of item 2 shows. A `choices` event ends the streaming state: no stuck "Thinking..." and no Stop button while a card waits, and the composer is usable. Pending cards from a superseded attempt (a retry, or a new message while a card was open) must not stack as duplicates: only the latest card for the open question is shown, older ones are removed or shown read-only as superseded.
6. **Markdown rendering.** Assistant messages render through a markdown renderer: bold, short lists, headings kept small, tables if ever sent (horizontally scrollable inside the bubble, never clipped; the agent's answer shape sends none, `spec/agent.md`), and tappable links (https only, opened in the in-app browser; no raw HTML, no images). This closes the known "no markdown rendering" gap in the mobile screens table above. The library choice is made at build and recorded in `spec/architecture.md` -> Stack. Score bands in answers are named in words, so colour is never the only signal.
7. **Longer input.** The composer accepts up to 2,000 characters (up from 500; `ask-ai-chatbot.md` C2), grows to about six lines then scrolls, and shows a remaining-character counter only within the last 200 characters. Send stays disabled while a run is streaming (unchanged).
7b. **More -> "Check connection" (owner report 2026-12-23; 2026-12-27: the More row is removed, the screen is kept and reached from Home's load-error box, see "Screen: More").** A screen (`app/connection.tsx`) that, on "Run check", tests from the phone in turn: our server directly (expo fetch), our server the way the app asks (API client, with the sign-in step), the sign-in read, the database (one Supabase read) and the app update server, each limited to 15 s, and shows works / failed with the time. It also shows the app update in use (id and date), so "did the update arrive?" can be answered from the phone. Nothing is sent or saved.
8a. **Jump buttons (owner 2026-12-23, like Claude).** While the reader scrolls the Ask AI list, two small quiet round buttons (34 pt, touch target 50 pt with hit slop) show at the bottom right: ↑ goes to the start of the message above the top of the screen (the most recent message's start first, then the one before), ↓ goes to the bottom. ↑ hides near the top, ↓ hides at the bottom, and both fade 2 s after scrolling stops once the reader is back at the bottom. Screen-reader labels: "Go to the start of the previous message", "Go to the latest message". (`ChatV2Screen.tsx`, `chat/scroll.ts previousStart`.)
8. **"As of" labels.** Under each assistant answer with data, a small caption in Text tertiary: "Data 18 Dec 2026 · Not advice" (owner 2026-12-23: the one compliance line of the answer, at its end; a card dated the same day shows no "As of" of its own), from `done.data_as_of` (the date of the answer's main data: scores, price, holdings; see `spec/agent.md`). No caption for education, out-of-scope or declined replies. The answer text itself still states each figure's date, so the caption is a convenience, not the only place a date appears.
9. **Suggestion chips that match what the agent can do.** The empty state shows 3-4 chips; a chip appears only if the agent can answer it at the current build phase (`spec/roadmap.md` Next, phases), so no chip leads to "not available yet". Phase 2: price ("What is the price of Reliance?"), overview ("Tell me about TCS"). Phase 3 adds portfolio ("Why is my portfolio weak?"), compare, news and market. Phase 4 adds education ("What does RSI mean?"). Phase 5 adds ranked lists, sector, patterns and past performance only when their data products exist. Chip copy is plain text, tapping sends it as a message. (The four current chip texts are kept only while they are still answerable.) **2026-12-27 (audit item 9, built on staging 2026-12-27, not on main):** the v2 empty state shows "What is weak in my portfolio?", "Review my past trades", "Why does Reliance have this score?", "What does RSI mean?" (`ask-ai-chatbot.md` K1); the chat tab also accepts the one-time `ask` route parameter that fills the message box without sending (K2).
10. **Delete-chat control.** A thread menu in the header has **Delete this chat**; the chat list has **Delete all chats**. Each shows a confirmation naming what will be lost ("This removes this conversation and its saved summary from your account. This can't be undone."), then calls `DELETE /chat/threads...` and shows the result; on failure it says what failed and offers Retry. Available even before the notice is accepted.
11. **Consent screen.** Shown full-screen on first opening of Ask AI after login, and again whenever the notice version changes: the plain-language notice (draft in `ask-ai-query-log.md` Privacy Design: what is collected, why, that Groq and Anthropic receive your question, how long it is kept, how to delete), an **Acknowledge** primary button (required to use Ask AI), and, **separately and off by default**, a toggle "Help improve Ask AI with my questions" with its own one-paragraph explanation; neither is pre-selected on the user's behalf. A later "Privacy" entry in the thread menu reopens the screen to show the current state, withdraw the improvement consent and delete chats. The exact wording is not final (Open Decision `ask-ai-query-log.md` Q2).
12. **Feedback.** After `done`, thumbs up and thumbs down controls under each assistant answer (labelled for screen readers); thumbs-down opens a small sheet with the closed reason list and an optional short text; a confirmation toast acknowledges.
13. **Bottleneck Report handoff (C9, closed 2026-12-19; 2026-12-27: replaced on staging (built, not on main) by the report shown on the Health screen plus an optional "Ask AI about this" prefill; owner confirmation O-H2 in `portfolio-health.md` still open).** Production on `main` keeps the old handoff (the Health tab opens Ask AI and auto-sends the report prompt) until the staging-to-main PR ships. The agent treats any report text as ordinary context and its own answer passes the wording check like any other; buy/sell wording is not allowed anywhere, and the report's descriptive rewrite is built on staging (`capabilities/portfolio-health.md` H5).

**States (each designed, per `harness/patterns/ui-ux.md`):**
- **Empty (new thread):** headline, 3-4 chips (item 9).
- **Loading a thread:** skeleton bubbles, not a blank screen.
- **Streaming:** status lines and, after verification, tokens.
- **Populated:** thread with captions and feedback controls; auto-scroll to the newest message.
- **Paused (open question or card):** the card is the last element; the composer remains usable.
- **Expired pending:** card disabled with the expiry wording.
- **In-thread error:** an assistant-bubble message in plain language with a **Try again** button (resends with the same `client_message_id`); never a stack trace or raw code.
- **Rate-limited:** "You've reached the limit for now. You can try again in about N minutes." using `retry_after_seconds`.
- **Notice required:** the consent screen.
- **Offline / provider unavailable:** plain message; the stored thread stays readable.

**Accessibility:** new assistant messages are announced to screen readers; every control has a text label and a >=44 pt target; focus moves to a new card; respects reduced motion; the tab bar still hides with the keyboard on this screen (swipe-gesture spec above).

**Success Criteria**
- [ ] No empty assistant bubble is visible before a pending card or before the first token; a `choices` event clears the streaming state (no "Thinking..." and no Stop button while a card waits); sending again while a card is open leaves only one live card (no duplicate stack).
- [ ] The answer appears progressively from `token` events, with `tool_status` lines during the wait, not as one block after the whole response.
- [ ] Closing and reopening the app shows the same thread from the server; nothing is read from device storage.
- [ ] A choice list can be answered by tapping a row or by typing; the card becomes read-only; after 15 minutes it is disabled with the expiry wording.
- [ ] A confirmation card shows exactly what will change; Confirm and Cancel work once (double tap does not double submit); a removal names what will be lost; an expired card cannot be confirmed.
- [ ] Markdown renders (bold, list, table, link); a link opens in the in-app browser; raw HTML and images are not rendered; a table wider than the bubble scrolls horizontally.
- [ ] A 2,000-character message can be typed and sent; a 2,001st character is not accepted; the counter appears only near the limit.
- [ ] The "as of" caption matches `done.data_as_of` and is absent for education and declined replies.
- [ ] No chip is shown for a capability the current phase cannot answer.
- [ ] Delete this chat and Delete all chats both confirm, then remove the thread(s) from the list; a failure shows a plain message with Retry.
- [ ] First open after login shows the consent screen; Acknowledge is required; the improvement toggle is separate and off by default; withdrawing it works later; a new notice version re-shows the screen.
- [ ] All listed states render distinctly and are reachable by a real interaction (manual smoke on a device or simulator, since the app has no screen-level automated tests).
- [ ] Thumbs-down sends feedback and appears in the log view; a repeat tap updates rather than duplicates.

### Ask AI answer experience v3: blocks, chips and the answer layout (spec'd 2026-12-20, not built; `apps/mobile` only, inside the v2 chat screen behind `EXPO_PUBLIC_CHAT_V2`)

**Purpose.** An assistant answer reads in 2 to 3 seconds: the conclusion first, the numbers as visual blocks in order of importance, then what they mean, then what to tap next. Contract: `spec/api.md` -> "Answer experience v3"; block data contracts and the ordering rule: `spec/agent.md` 15.3 and 15.4; behaviour: `spec/capabilities/ask-ai-chatbot.md` rules 10j-10p and section E2. The client sends `blocks_v: 1` on every `/chat/stream` request. `apps/web` is not touched. Tokens by **role name** from the Design System (Text primary/secondary/tertiary, elevated and secondary surface, divider, Positive, Warning, Negative, accent); no hard-coded colours or sizes. `/design-review` applies to the build.

**Wording (owner, 2026-12-21):** all text is plain, beginner-level English; the middle band label is "Okayish" (Weak / Okayish / Strong); the label text comes from the server and is shown as received.

**Answer layout, top to bottom, in one assistant message:**
1. **Summary** (the `token` events with `part = summary`): body text, Text primary; the first sentence is the answer. The fixed not-advice line follows in Text secondary, smaller, directly under it (no icon, no border).
2. **Blocks** (the `blocks` event), in the order received (the server's importance order; the client never re-sorts). Each block is an elevated-surface card with: a title row (title in the section-title style; a status word "Under review" or "Older than usual" in Warning style plus text when the block's `status` is not `fresh`), the **caption** in Text secondary (what it shows, how to read it), the body, and a footer line "As of 18 Dec 2026" in Text tertiary.
3. **What these mean** (the `token` events with `part = meaning`): rendered as a short list under a small heading, each item the row's name in bold followed by its meaning; the limits line last in Text secondary.
4. **Chips** (the `chips` event): a horizontal wrap of rounded chips under the answer, secondary surface, text label, 44 pt minimum height; tapping sends the chip (`chip` request field), the chip's label appears as the user's message, and all chips of that answer become disabled while the new turn runs. Chips of older answers stay visible and tappable only on the **latest** assistant message; older answers show them disabled (they stay in history).
5. **As-of caption, feedback controls**: as in items 8 and 12 above, unchanged.

**Components (new, `apps/mobile/src/components/chat/blocks/`; one component per type, all pure functions of the block `data`):**
| Block | Visual |
|---|---|
| `score_strip` | Three pills in a row (Short, Medium, Long), each: period name, the score in large type, a band-coloured fill or ring, and the band label text beneath ("Weak", "Okayish", "Strong", "No score yet"). The highlighted period has a stronger outline. A missing score shows "No score yet", unbanded, in the empty-score style of the Home screen |
| `driver_list` | Rows: rank, label, a horizontal bar from -100 to +100 with a centre tick (the bar's fill uses the band colour; its length is a visual aid only), the value and band label on the right, an influence tag ("Large", "Medium", "Small" influence), and the one-line meaning under the label in Text secondary. Rows are in the given order |
| `price_card` | Price large, the change with an up or down arrow icon **and** the word "up" or "down" and the percent, the source word ("live quote" or "last close") and the as-of date |
| `ranked_list` | The fixed heading, then numbered rows: rank, name and symbol, the score pill with its band label; with three periods, a three-segment control (Short, Medium, Long) switches the rows; a tap on a row does nothing in the first release (a chip does the follow-up) |
| `compare_grid` | Stocks as columns when the screen width allows (at most 4), driver names as rows, each cell the value and the band label; otherwise stacked cards, one per stock, with the same rows. No winner marking |
| `holdings_list` | Rows: holding, weight of the portfolio as a thin bar, score pill with band label, the holding's period |
| `trade_card` | Header (stock, quantity), a two-point timeline from purchase to sale with the dates, the days held and the bucket, the gain or loss with the word "gain" or "loss" and the percent, then the score at purchase and at sale as small pills, and the range line (or the outside-range notice, rule 26). Several cards are collapsed to header and gain, expand on tap |
| `news_list` | Rows: headline (plain text), date and source, a tone chip with the word ("positive", "neutral", "negative", "unknown"); a link opens in the in-app browser (https only) |
| `fact_list` | Rows of label, value and a one-line meaning |

**States (each designed):**
- **Streaming (before the summary):** unchanged: dots and the latest status line (item 2 above).
- **Summary arrived, blocks not yet:** the summary is shown at once; no skeleton and no fake progress; the blocks appear when the `blocks` event arrives (it follows immediately in practice, since both are produced after verification).
- **Answer with no numbers** (education without bands, fixed messages, not-available answers): summary and meaning only, no empty block frame.
- **A block with `status = missing`:** the block shows its title and "Not available" in plain words (never zeros, never a blank card).
- **Under review / older than usual:** the block title row carries the status word in Warning style plus text, and the limits line explains it.
- **Error / provider down:** the existing in-thread error message with Try again (item 5a and the States list above); no blocks, no chips.
- **Populated history:** blocks render from `payload`; a message with no `payload` (an older answer, or a client downgrade) renders `content` as markdown.
- **Question and confirmation cards:** unchanged; no chips.

**Accessibility.** Every block has one accessibility label (the `a11y` text from the server) that reads the title, the as-of date and then row by row in the displayed order; inner decorative elements (bars, rings) are hidden from the screen reader; colour is never the only cue (each coloured fill is accompanied by its band label text; each change by "up" or "down"); every chip and expandable row has a text label and a 44 pt target; the layout works in the light and dark themes (checked against the contrast audit above) and wraps rather than truncates at large text sizes up to 200%, with the compare grid falling back to stacked cards; reduced motion removes bar and ring animation; a "read as text" action in the message menu reads or copies the plain version (`content`); focus moves to the first block when the answer completes and new messages are announced once (the summary, then "details below").

**Success Criteria**
- [ ] With the server stubbed to a captured v3 stream, the message renders in the order summary, not-advice line, blocks (in received order), what these mean, chips; no block is re-sorted by the client; no block shows a number that is not in the received `data`.
- [ ] Every coloured element has its band label text; every change shows "up" or "down" in words; a screen reader reads each block as one labelled element, row by row, with the as-of date.
- [ ] At the largest text size and in both themes, no block clips or scrolls horizontally except by falling back to stacked cards (compare grid); nothing overlaps.
- [ ] Tapping a chip sends only `message_id` and `chip_id` (no text), shows its label as the user's message and disables the chips until the run ends; chips of older answers are disabled.
- [ ] A message without `payload` renders `content` markdown as before; a message with `payload` never shows `content` and blocks together.
- [ ] A block with `status = missing` reads "Not available"; a score of 0 reads 0, never "no score".
- [ ] The prose parts contain no table; markdown tables are not produced by the server (item 6 above remains for safety).
- [ ] All states above are reachable by a real interaction on a device or simulator (manual smoke).

### Screen: Alerts (`alerts.tsx`) — REDESIGNED 2026-08-25 (spec'd, not yet built)

**Purpose:** Let a user create, view, and delete score-threshold alerts (universe-wide, specific-stock, or portfolio-only) and see recently-triggered alert history. Same underlying feature (Feature 5, Alerts, `spec/roadmap.md` Build Status row 5); see `spec/capabilities/alerts.md`.

**Data source — unchanged, no new wiring:** `GET/POST/DELETE /alerts` (`spec/api.md`) via `useAlertsStore`. Presentation-only redesign — the entire current implementation is styled in an unrelated light/iOS theme (`#F2F2F7` background, white cards, iOS blue `#007AFF`) that predates the Design System; this pass is a full token migration, not a partial touch-up.

**Structure (top to bottom):**
1. **Header row.** "Alerts" title (screen-title token, Text primary). "+" action restyled to the 38x38 `#131613` rounded-icon-button pattern established by Home/Stock Detail's header icons, replacing the current bare iOS-blue plus glyph.
2. **Empty state** (no alerts at all — neither triggered nor active): see Removed section below — a simple `IconSymbol` icon (e.g. a bell) in Text tertiary, with the design's exact copy: "Nothing needs your attention." (section-title-adjacent size, Text primary) / "Create an alert and Finwerse will watch it for you." (Body token, Text secondary), centered.
3. **New-alert form** (existing single-screen form kept — see Simplified section below), restyled to token surfaces (elevated surface `#131613` card, `#1A1E1A` dividers), reorganized into two labeled sections matching the design's information hierarchy:
   - **"What are you watching?"** — scope chips (Portfolio / Specific stock / Universe-wide) + conditional stock-symbol input, restyled choice-chip treatment (selected: lime `#C7FF3D` background + `#090B0A` text; unselected: secondary-surface `#191D19` + Text secondary) replacing the current light-blue `#E5F1FF` selection style.
   - **"What should trigger it?"** — score-type chips (overall/technical/safety — same set as today, unchanged) + timeframe chips (short/medium/long) + direction chips (Drops above/below) + threshold numeric input, same restyled chip treatment.
   - Save/Cancel actions restyled (Save = lime filled button; Cancel = plain-text Negative-tinted action).
4. **Triggered alerts section**, shown first (existing behavior kept). Each card restyled to an elevated-surface card with a Warning `#FFB84D` accent, replacing the current light-yellow `#FFF9E6` card — **decision:** the 🚨 emoji is dropped in favor of a Warning-colored status dot (same dot+label pattern used for Stock Detail's momentum pill), since an emoji siren reads as decorative "fake urgency," which the Design System's philosophy explicitly avoids. Copy otherwise unchanged ("Fired on {date}" / "{symbol} crossed {direction} {threshold} on {timeframe} {score_type}.").
5. **Active alerts**, grouped by target (existing grouping logic kept — by stock symbol / "My Portfolio" / "Universe-wide"). Group headers restyled to the 12px letter-spaced section-label token (matches Stock Detail's "MORE ON THIS STOCK" label). Each alert row restyled to the list-item language (elevated surface, `#1A1E1A` row divider, trailing delete icon in Negative `#FF6B67`) replacing the current white iOS-card look.

**Removed from design:**
- **Custom "thin line crossing a threshold" SVG empty-state graphic** — simplified to a simple `IconSymbol` icon (item 2 above) rather than hand-building bespoke SVG/animation, per the user's explicit instruction for this batch. The copy and calm tone carry the empty state, not a bespoke graphic.

**Simplified from design:**
- **3-step progressive bottom-sheet new-alert flow** — kept as the existing single-screen form (no new bottom-sheet infrastructure this pass), reorganized into 2 section-header groups ("What are you watching?" / "What should trigger it?", item 3 above) to approximate the design's information hierarchy without new UI infrastructure.

**States** (per `harness/patterns/ui-ux.md`'s bar):
- **Loading:** skeleton list matching the alert-card shape while `GET /alerts` resolves — new this pass, replacing the lack of any loading treatment today.
- **Empty (no alerts at all):** the empty-state graphic + copy (item 2 above).
- **Active-only:** alerts exist but none triggered — Triggered section omitted entirely (existing behavior, unchanged).
- **Triggered-and-active:** both sections render, Triggered first (existing behavior, unchanged).
- **Error/retry:** `useAlertsStore`'s `error` is set — human copy ("Couldn't load your alerts. Please try again.") plus tap-to-retry — **new this pass**, the existing screen has an `error` field in the store but never renders it.

**Success Criteria**
- [ ] Every element on this screen renders using only Design System tokens — no remaining light/iOS-theme colors anywhere (full token migration, not partial).
- [ ] The empty state uses a simple `IconSymbol` icon, not a custom SVG graphic, with the exact specified copy.
- [ ] The new-alert form's fields, validation, and submission behavior are unchanged from today (same `createAlert` call, same required-field checks) — only its visual organization into two labeled sections changes.
- [ ] Triggered alerts render before Active alerts whenever both exist (unchanged ordering).
- [ ] All 5 states (loading, empty, active-only, triggered-and-active, error/retry) render distinctly and are reachable via a real interaction.

### Screen: Impulse Analyzer (`impulse.tsx`) — REDESIGNED 2026-08-25 (spec'd, not yet built)

**Purpose:** Quantify the avoidable rupee cost of a user's impulse-timed trades by comparing actual buy/sell timing against data-backed counterfactual timing, for either the user's own sold portfolio trades or arbitrary hypothetical trades. Same underlying feature (Feature 6, Impulse Analyzer, `spec/roadmap.md` Build Status row 6); see `spec/capabilities/impulse-analyzer.md`.

**Data source — unchanged, no new wiring:** `GET /analyzer/impulse`, `POST /analyzer/custom-impulse` (`spec/api.md`) via `useAnalyzerStore`. Presentation-only redesign.

**Structure (top to bottom):**
1. **Header row**, restyled: "Impulse Analyzer" title + subtitle "Identify avoidable losses from trading against market data" (unchanged copy).
2. **Mode switcher** (Custom / Portfolio Sold Trades), restyled to the segmented-control token, replacing the current ad hoc pill-tab styling.
3. **Trade entry form** (custom mode only), restyled to the design's cleaner large-input look: each trade-input card on elevated surface `#131613`, labeled inputs restyled (Text tertiary micro-labels, `#1A1E1A` borders replacing the current ad hoc `#202020`/`#303030` grays), Add/Remove-row controls restyled to lime/Negative tokens respectively, "Scan & Analyze Impulse" primary action restyled to a lime filled button.
4. **Results summary card.** "Total Avoidable Impulse Cost" plus a real, computable trade count — "{N} trade(s) analyzed" (`impulseTrades.length`, existing real data, no new fetch) shown alongside it. **Fixed this pass:** the current implementation renders this card in an alarming Negative-tinted red treatment (`#220D0D` background) unconditionally, even when the total cost is ₹0 — this violates the Design System's calm philosophy ("never make the whole screen red"). Redesign: the Negative-tinted treatment only applies when `totalCost > 0`; a ₹0 result renders the same card on a neutral elevated surface with Text primary numerals.
5. **Per-trade results list** — side-by-side "Your Execution" vs. "Data-Backed Timing" (actual vs. counterfactual) comparison, restyled to tokens; structure and content unchanged (dates, prices, and profit/loss figures are all real fields already returned by `evaluate_single_trade`, `apps/api/routers/analyzer.py`).

**Removed from design (no fabricated data):**
- **"What happened?" per-trade factors list** (e.g. "Timing — Early exit," "Technical signal — Neutral") — the API returns only actual/counterfactual dates, prices, and profit numbers per trade (`ImpulseTrade` type, `apps/mobile/src/store/analyzerStore.ts`); no discrete named factor/reason field exists anywhere in `spec/data.md` or the `/analyzer/*` response shape. Removed entirely rather than inventing factor labels.
- **Aggregate "Behavioral insight" cross-trade sentence** (e.g. "3 trades, 2 early exits, 1 profitable exit") — **judgment call, documented:** not built. Two reasons: (1) every trade returned by `/analyzer/impulse` is, by construction, already an impulse trade (the endpoint filters to `is_impulse: true` before returning), so an "N early exits out of M trades" count would be uninformative there (always M of M); (2) the underlying `is_impulse` field has an inconsistent response shape for one case (see Known Gap below) that makes building a reliable cross-trade classification risky without also fixing that gap first, which is out of scope for a visual-only pass. The only aggregate added is the real, trivially-computable "{N} trade(s) analyzed" count (item 4 above) — a count, not an invented behavioral-psychology sentence.

**Known Gap found during this pass (flagged in `spec/capabilities/impulse-analyzer.md`):** `evaluate_single_trade` (`apps/api/routers/analyzer.py`) returns an `is_impulse` boolean per trade; for the "already well-timed but still a losing trade" case (`is_buy_right and is_sell_right`, still possible since the function only screens for `actual_profit < 0` up front), it returns a dict with `id`/`stock_symbol`/`quantity`/`is_impulse: false`/`rupee_cost: 0.0` but **no `actual`/`counterfactual` keys**, while every other returned shape includes both. The current mobile UI (`impulse.tsx`) unconditionally accesses `trade.actual.buy_date` when rendering — a real trade submission that hits this case via `/analyzer/custom-impulse` would crash the results list. Not fixed in this visual-only pass; flagged as a known gap, not silently worked around.

**States** (per `harness/patterns/ui-ux.md`'s bar):
- **Loading (custom scan):** existing `isLoading` spinner on the "Scan & Analyze Impulse" button, restyled.
- **Loading (portfolio fetch):** existing full-area loading treatment when switching to Portfolio mode, restyled to match the redesign's loading language.
- **Empty results:** "No Impulse Losses Flagged" — existing copy kept, restyled with a calm Positive-tinted icon (not alarming), tab-specific subtext unchanged.
- **Populated:** trade list renders per the structure above.
- **Error/retry:** `useAnalyzerStore`'s `error` is set — human copy plus tap-to-retry — **new this pass**, the existing screen has an `error` field in the store but never renders it.

**Success Criteria**
- [ ] Header, mode switcher, trade entry form, and results all render using only Design System tokens — no ad hoc colors/sizes.
- [ ] The summary card only uses the Negative-tinted treatment when `totalCost > 0`; a ₹0 result renders neutrally (fixes the identified calm-philosophy violation).
- [ ] No per-trade "What happened?" factors list or aggregate behavioral-insight sentence renders anywhere — confirms the Removed items above; only the real `{N} trade(s) analyzed` count is shown.
- [ ] Submitting custom trades and switching to Portfolio mode both function exactly as today (same store calls, same validation) — only visual presentation changes.
- [ ] All 4 states (loading×2, empty, populated) plus the new error/retry state render distinctly and are reachable via a real interaction.

**Impulse Analyzer clarity fixes (2026-12-27; audit item 5, owner approved; built on staging 2026-12-27 (not on main); supersede the copy above).** Rules I1-I6 in `spec/capabilities/impulse-analyzer.md`.
- **Copy:** subtitle "Compare your trade dates with what the Finwerse score showed on those days." (replaces "Identify avoidable losses from trading against market data"); button "Check my trades" (replaces "Scan & Analyze Impulse"); summary label "Timing cost by the score rule" (replaces "Total Avoidable Impulse Cost"); per-trade label "Timing cost" (replaces "Avoidable Cost"); the two columns "Your dates" and "Score rule dates" (replace "Your Execution" and "Data-Backed Timing"); empty result "No timing cost found by the score rule." (replaces "No Impulse Losses Flagged"). A "How this works" row under the subtitle expands the rule text of I3 in place.
- **Dates:** typed `YYYY-MM-DD` (no date picker package is installed; none is added), placeholder "2025-01-10", with the I6 checks before sending; each problem shows under its field in Negative colour ("Use the form 2025-01-10", "10 Jan 2025 is a Saturday. The market was closed.", "This date is in the future.", "The sale date is before the purchase date."). A `422 not_trading_day` from the server shows its `message` under the named trade's named field.
- **Per trade:** the bucket line "Checked as Medium (1-4 months)"; the rename line "You entered ZOMATO. Results are for ETERNAL." when `input_symbol` differs; when `rupee_cost` is 0, the I2 sentence for its `zero_cost_reason` in Text secondary instead of a bare ₹0.
- **Scroll to the result:** when a check finishes, the screen scrolls so the summary card's top is at the top of the view (animated 250 ms, instant under Reduce Motion), and a screen reader hears "Results ready." followed by the summary label and amount.

### Screen: Market News (`news.tsx`) — REDESIGNED 2026-08-25, shipped; article tap behavior updated 2026-08-31

**Purpose:** Let a user browse a sentiment-scored news feed — market-wide or scoped to their portfolio's held stocks — and search across it. A browsable feed in its own right, not just chatbot input. Same underlying feature (Feature 7, Sentiment Feed, `spec/roadmap.md` Build Status row 7); see `spec/capabilities/sentiment-feed.md`.

**Data source — unchanged, no new wiring:** `GET /sentiment-feed/market`, `/portfolio`, `/search` (`spec/api.md`) via `useSentimentStore`. Presentation-only redesign; the 2026-08-31 tap-behavior change (below) is the one non-presentation change since the redesign shipped.

**Structure (top to bottom):**
1. **Header row**, restyled: "Market News" title + subtitle (unchanged copy).
2. **Mode switcher** (All Market News / My Portfolio News), restyled to the segmented-control token, replacing the current ad hoc pill-tab styling.
3. **Search field**, restyled to Home's search-field token treatment (elevated surface, 12px radius, leading search icon, Text tertiary placeholder). Same real search behavior (`searchSentiment`), unchanged.
4. **Article feed**, each card restyled: symbol badge (elevated-surface pill, Text primary), sentiment badge (Bullish/Bearish/Neutral, restyled to Positive / Negative / Warning tokens respectively, replacing the current ad hoc RGBA greens/reds/oranges), **real `item.headline` (added 2026-08-31; `extractHeadline`'s URL-slug-guessing heuristic is removed — `StockNews` now has a real `headline` column, `spec/data.md`)**, source domain (`extractDomain`, now a shared helper — see below) + date footer (Metadata token, Text tertiary), row divider between cards. **Tapping a card navigates to the new in-app Article Detail screen below (`router.push('/article/{id}')`) instead of `Linking.openURL` (changed 2026-08-31)** — see `spec/capabilities/sentiment-feed.md` → "In-App Article Reading" for why this is now possible.
5. **Loading treatment**, restyled from a full-screen spinner to skeleton article cards matching the populated card shape, consistent with Home/Stock Detail's preference for skeletons over spinners for list-shaped content.

**Shared helper (added 2026-08-31):** `extractDomain` moves out of `news.tsx` into a small shared utility (e.g. `apps/mobile/src/utils/url.ts`) so both this screen's card footer and the new Article Detail screen's "Read full article on {domain}" fallback link use the same domain-parsing logic instead of duplicating it — `extractHeadline` is deleted outright (no longer needed, no other caller).

**Removed from design (no fabricated data):**
- **Market-context strip** (NIFTY 50 / SENSEX / BANK NIFTY live index values) — no market index data exists anywhere (no index-price entity in `spec/data.md`, no index endpoint in `spec/api.md`). Removed entirely — no placeholder row, no "coming soon" stub. Still open, unrelated to the 2026-08-31 change.
- ~~**News Detail expanded view**~~ — **superseded 2026-08-31**, see "Screen: Article Detail" below and `spec/capabilities/sentiment-feed.md` → "In-App Article Reading" for what is and isn't now real. The four AI-enrichment sub-sections from the original brief ("Why this matters" / "Market impact" / "Related stocks" / "Explain this news") still have no backing data and remain out of scope.

**States** (per `harness/patterns/ui-ux.md`'s bar):
- **Loading:** skeleton article cards (item 5 above) while a fetch is in flight and not a pull-to-refresh.
- **Populated:** real article feed renders per the structure above.
- **Empty (no results):** existing copy kept, restyled — branches on whether a search query is active ("No news recorded matching '{query}'." vs. "Pull down to refresh latest market news.").
- **Error/retry:** `useSentimentStore`'s `error` is set — human copy plus tap-to-retry.

**Success Criteria**
- [x] Header, mode switcher, search field, and article feed all render using only Design System tokens — no ad hoc colors/sizes.
- [x] No market-index strip renders anywhere.
- [x] Switching between All Market News / My Portfolio News and searching both still call the same real endpoints (`fetchMarketNews`/`fetchPortfolioSentiment`/`searchSentiment`) unchanged.
- [x] All 4 states (loading, populated, empty, error/retry) render distinctly and are reachable via a real interaction.
- [x] `extractHeadline` no longer exists anywhere in `news.tsx`; every card's headline is `item.headline`
- [x] Tapping any card navigates to `/article/{id}` (Article Detail); no card calls `Linking.openURL` directly anymore

**News fixes (2026-12-27; audit items 1-3, owner approved; built on staging 2026-12-27 (not on main); supersede items 1, 3 and 4 above where they differ).** Rules N15-N19 in `spec/capabilities/sentiment-feed.md`.
- **Header:** title "Market News"; subtitle "Newest story: 1 Dec 2026" from `GET /sentiment-feed/freshness` ("No stories yet" when null; while it loads, the subtitle is empty, never "Real-time"). When the newest story is more than 2 days old: a one-line note in Warning colour with an info icon, "No new stories since 1 Dec 2026. News updates may be paused."
- **Who sets the label:** one line under the mode switcher, Text tertiary, 12 px: "Sentiment is set by an AI reading the headline and start of the article. It can be wrong."
- **Search placeholder:** "Search company or symbol" (single line).
- **Card label:** Positive / Neutral / Negative (Positive / Warning / Negative tokens, word always shown, so colour is never the only cue), only when the item has `sentiment_label`; otherwise no badge and no empty space reserved. Extra subject stocks (`other_symbols`) show as up to 2 more symbol badges.
- **One-stock lists** (a search for a stock, and the portfolio tab): the stock's own stories first, then a section header "Also mentioned" (section-label style) with the `relevance: "mentioned"` items; the header is not shown when there are none.

### Screen: Article Detail (`article/[id].tsx`, new) — ADDED 2026-08-31

**Purpose:** In-app reader for a single Sentiment Feed article — the mobile-side half of "In-App Article Reading" (`spec/capabilities/sentiment-feed.md`). Reached only from Market News's article feed (`router.push('/article/{id}')`); not a tab, not reachable any other way.

**Data source:** `GET /sentiment-feed/article/{id}` (`spec/api.md`, no auth) — a new plain async function (e.g. `getArticleDetail(id)` in a new `apps/mobile/src/api/sentimentService.ts`, mirroring `stockService.ts`'s pattern), called from local component state (`data`/`loading`/`error`, same shape as `stock/[symbol].tsx`'s own fetch pattern) — not a Zustand store, since this is single-article, view-only data with no cross-screen sharing need.

**Navigation shell:** a standalone `Stack.Screen` (registered in `apps/mobile/app/_layout.tsx` alongside `stock/[symbol]`, `alerts`, `impulse`, `news` — `headerShown: false`, screen builds its own internal header), reached via `useLocalSearchParams<{ id: string }>()`. Not part of the 5-tab swipeable pager (`spec/ui.md` → "Tab Navigation — Swipe Gestures") — same structural treatment as Stock Detail.

**Structure (top to bottom):**
1. **Header**, matching Stock Detail's own in-screen header convention: back chevron (`router.back()`) + stock symbol badge (reusing the list's `symbolBadge` visual treatment).
2. **Sentiment score.** A numeric score `round(polarity * 100)` (platform -100..100 scale), band-colored via the existing `getBand()`/`getBandColor()`/`getBadgeBackground()` (`apps/mobile/src/theme/score-band.ts`) — same standing color bands as everywhere else in the app (Red <40, Amber 41-65, Green 66-100), reusing Stock Detail's own Strong/Steady/Weak status-word mapping for the accompanying label rather than inventing a new one. This is a separate, standard-scale display from the list's own pre-existing Bullish/Bearish/Neutral badge (a different, unrelated -1..1-threshold scheme that stays as-is on the list).
3. **Headline** — `item.headline`, large/bold (Section-title-ish size, larger than the list's headline treatment since it's the page's primary content here).
4. **Metadata row** — article date + source domain (`extractDomain`, shared helper — see Market News entry above).
5. **Body**, inside a vertical `ScrollView`, per the missing-data table in `spec/capabilities/sentiment-feed.md` → "In-App Article Reading":
   - `full_text` present: the full extracted body as scrollable Body-token text, plus a small, non-prominent "Source: {domain}" attribution line at the bottom (tappable, opens `source_url` externally, but not styled as a call-to-action).
   - `full_text` null, `summary` present: the summary text, plus a prominent, clearly-labeled "Read full article on {domain}" button (accent-outlined or filled per the app's existing primary/secondary button language) that calls `Linking.openURL(source_url)` — the correct fallback path, not a regression.
   - Both null: a short "Full article text isn't available for this story." note, plus the same prominent "Read full article on {domain}" button.

**States** (per `harness/patterns/ui-ux.md`'s bar):
- **Loading:** skeleton lines matching the populated layout (header metadata + several body lines), same skeleton-over-spinner preference as every other redesigned screen.
- **Populated:** one of the three body variants above, chosen by `full_text`/`summary` nullability — never a blank screen.
- **Error/retry:** fetch failure (network error or `404`) — human copy ("Couldn't load this article.") plus tap-to-retry, same pattern as Market News's own error state; no raw error body or status code shown.

**Success Criteria**
- [ ] All three body variants (full text present / summary-only / neither) render a complete, non-blank screen, verified against real rows in each state — code-traced as structurally correct for all 3 branches (`qa-auditor`, 2026-08-31), but **not yet run against a real device/simulator** (none available in this environment) — leave unchecked until an actual runtime pass happens
- [x] The numeric sentiment score equals `round(polarity * 100)` and its band/color matches `getBand()`'s standard thresholds — no bespoke banding invented for this screen
- [x] The "Read full article on {domain}" button, when shown, opens `source_url` via `Linking.openURL` and is labeled with the real domain (via the shared `extractDomain` helper), never a generic "Read more"
- [ ] Back navigation (`router.back()`) returns to Market News in its prior scroll/search/mode state — not yet verified at runtime, no device/simulator available
- [ ] Loading and error/retry states render distinctly and are reachable via a real interaction (slow network, invalid/deleted id) — code confirmed present, not yet exercised at runtime

**Article Detail fixes (2026-12-27, built on staging 2026-12-27 (not on main); supersede item 2 above).** The numeric sentiment score (`round(polarity * 100)`) and its Strong/Steady/Weak word are removed (`sentiment-feed.md` N17). In their place: the Positive / Neutral / Negative label when `sentiment_label` is set (nothing when not), and under it, Text tertiary, "Sentiment is set by an AI reading the headline and start of the article. It can be wrong." When `also_mentioned` is not empty, a metadata line under the date: "Also mentioned: HDFCBANK, ICICIBANK". The criterion above about `round(polarity * 100)` is retired with it.

### Screen: More (`more.tsx`, new) — NEW 2026-08-25

**Purpose:** Menu screen replacing the 3 tabs (Alerts, Impulse Analyzer, Sentiment Feed) that no longer fit in the 5-tab bar — lets the user reach them without shrinking the tab bar below 5 items.

**Structure:** Screen title ("More"), using the Design System's screen-title type token, followed by a simple vertical list of navigable rows — one per moved screen: Alerts, Impulse Analyzer, Market News. Each row: icon + label (body text token) + trailing chevron, `#1A1E1A` row dividers, surfaces per the Design System's elevated-surface token. Tapping a row navigates to that screen's existing route (`alerts.tsx`, `impulse.tsx`, `news.tsx` respectively) — those screens' content is unchanged.

**States:** static menu, no network call — only the populated state applies (no loading/error/empty needed).

**Success Criteria**
- [ ] All 3 rows (Alerts, Impulse Analyzer, Market News) are present and each navigates to its corresponding existing, unmodified screen.
- [ ] Row visuals use only Design System tokens (no ad hoc colors/sizes).

**More fixes (2026-12-27; audit items 10 and 11, owner approved; built on staging 2026-12-27 (not on main)).** Before this fix the screen also had a "Check connection" row, an Appearance choice (Dark / Light) and Sign Out.
- **"Check connection" row removed** (item 10). Decision: the `/connection` screen (`app/connection.tsx`, item 7b of the Ask AI section) is kept, because it answers "did the update arrive / can the phone reach the server" when something is wrong, but it is reached only from Home's load-error box: a text link "Check connection" under "Tap to retry" there. No other screen links to it in this pass.
- **Appearance: System, Light, Dark** (item 10), in that order. System follows the phone's setting (`useColorScheme()` from React Native) and switches live when the phone changes; when the phone reports nothing, System shows light. System is the default for a new install; a choice already saved on the phone is kept as it is (the store cannot tell an old default from a real choice, so nobody is moved). The theme store's `ThemeMode` becomes `'system' | 'light' | 'dark'`, with the resolved light/dark used for tokens. **Needs a native build:** `app.json` had `userInterfaceStyle: "dark"`, which makes the phone always report dark to the app; it is now `"automatic"` on staging, but only a new native build (not an EAS update) carries that change to phones. Until that build, System shows what the phone reports under the old setting; owner action to schedule the build.
- **"Delete my account"** (item 11): a row below Sign Out, Negative colour, trash icon, label "Delete my account". It opens a full screen: title "Delete your account?", body "Your portfolio, alerts, chats and login are deleted. This cannot be undone.", a text box with the label "Type DELETE to confirm" (`autoCapitalize="characters"`, exact match needed), and a "Delete my account" button in the Negative style, disabled until the box holds exactly DELETE, plus "Cancel". While the request runs, the button shows a spinner and both controls are disabled. On success: the existing sign-out path runs (every saved copy wiped) and the login screen shows "Your account is deleted." On failure: the server's plain message and "Try again". Rules: `spec/capabilities/account-deletion.md`.

**Success Criteria (2026-12-27)**
- [ ] More has no "Check connection" row; Home's load-error box links to the connection screen.
- [ ] Appearance offers System, Light, Dark; a fresh install starts on System; with System chosen and a native build carrying `userInterfaceStyle: "automatic"`, changing the phone's dark mode changes the app without a restart; an existing saved choice is unchanged after the update.
- [ ] The delete button stays disabled for "delete", "DELET" and "DELETE " and enables for exactly "DELETE"; success signs out and shows "Your account is deleted." (manual smoke with a throw-away account).

## Stock detail: the new probability card (2026-12-22, probability-scores.md rule 62; owner: test on staging, keep every current score)
Under "Why this score?", for the selected timeframe, `components/stock/ProbabilityCard.tsx` reads `GET /stocks/{symbol}/probability` (shown from the saved copy at once and re-checked with the server on every open, a 304 when unchanged; saved under a layout-versioned key, 2026-12-23) and shows, in the words of `src/probability/lines.ts` (tested, `npm run test:probability`):
- a "NEW · LIVE TRIAL" tag; "What happened next in past cases like this: the next 2 weeks / 1.5 months / 6 months"; "Score place today: the top fifth of all stocks" (fifths in words);
- "Did better than most stocks: N times in 100";
- "Against the Nifty 50: <fifth>", with, at Short and Medium only, "Stocks ranked here beat the Nifty 50 about N times in 100. The average stock did it M times.";
- Short and Medium only, whichever is more likely (never both; an even 50 shows the rise): "Went up: N times in 100" with "Went up by more than X% (its usual move in this time): N times in 100", or "Went down: 100-N times in 100" with "Fell by more than X%…"; both add "When it fell, the usual loss was about Y%.";
- the note "Live trial: these numbers come from similar past cases and are being checked on new days. Confidence: Low for now." (plus the limited-history note when set), "Not a recommendation." and the date.
The card is hidden when the stock has no rows. Wording sign-off (ask-ai-chatbot.md C10) is done by the owner on staging.

**Rule 65 update (2026-12-22, owner: "a proper spread, not shy of extremes").** When the row has the new fields, the card instead shows: "Ranked 37th of 2,014 stocks today (the top 2%)" as its place line (13 groups in words: the bottom 1% / 2% / 5% / 10% / 20%, below the middle, the middle, above the middle, the top 20% / 10% / 5% / 2% / 1%); "(average stock: N)" after every number; at Short and Medium "Beat the Nifty 50: N times in 100 (average stock: M)" with "Its place against the Nifty 50: <group> of stocks."; the fall side drops "Fell by more than X%" and keeps "When it fell, the usual loss was about Y% (average stock: Z%)". Rows without the new fields keep the fifth wording above.

**Visual layout (2026-12-22, owner: "too much text; a user should understand everything in 3-5 seconds; best visual").** The card no longer shows sentences on screen: (1) header "NEW · LIVE TRIAL" and the period ("Next 1.5 months"); (2) a big rank "#274 of 2,014" with a group pill ("Top 20%") and a Lowest-to-Highest bar with a dot where the stock sits; (3) under the caption "Out of 100 similar past cases", up to three rows (Went up or Went down, Beat most stocks, Beat Nifty 50), each with one big number, a 0-100 bar with a tick for the average stock, and "+5 vs average stock (50)"; the number is green when it is at least 2 better than average, red when at least 2 worse, else plain (for "Went down", higher is worse); (4) up to two chips ("▲ Rose over 13.7%: 21/100 avg 19", "▼ Usual loss 6.8% avg 7.5%"; at Long "Vs Nifty 50: Middle"); (5) one footer line "Live trial · Low confidence · Not a recommendation · 22 Dec 2026". Each element keeps its full plain-language sentence as its accessibility label (platform rule 4). Built by `visualFor` in `src/probability/lines.ts` (tested). **Rule 69 (2026-12-22):** when the row has `dir_n`, the first stat row is the direct model's more probable direction ("Went up" or "Went down", the number `dir_n`, on every timeframe including Long) with "Past accuracy: came true N in 100 (years: low-high)" under it and the bar's tick at the past accuracy; it is green or red only when the number is 60 or more. **Rule 70 (2026-12-22):** when the row has `tup_n` and `tdn_n`, those two rows replace it: "Rose X%+ at some point" and "Fell X%+ at some point" (X = `touch_pct`: 5%, 10%, 20%), each with its past accuracy line; the "rose over its usual move" chip is not shown. **Rule 71 (2026-12-23):** when the row has `mv_up_pct` and `mv_dn_pct`, two rows replace those: "Rose at some point" with the big number "+X%" and "Fell at some point" with "-Y%" (bars scaled to 10% / 20% / 40% for Short / Medium / Long, green and red), each with "at least this much in 60 of 100 cases" and its past accuracy line. **Owner 2026-12-23 [superseded 2027-01-02: both are shown, see "Both move lines" below]:** only ONE of the two is shown, decided by the rank: the top half of the day's stocks (`score_rank` <= `rank_total` / 2) always shows the rise row; the bottom half shows the fall row unless its rise chance (past accuracy, `mv_up_came_true`) beats its fall chance (`mv_dn_came_true`) by 7 points or more (`PROFIT_OVERRIDE_PTS`), then the rise row. One-sided, chosen from every stock-day 2016-2026 (`research/probability-p3/row-choice.md`); the row's content is unchanged. **Beat-most and beat-Nifty rows (owner 2026-12-23, same idea):** a stock at or above the average stock shows "Beat most stocks N" / "Beat Nifty 50 N"; one below average shows "Did worse than most stocks 100-N" / "Did worse than Nifty 50 100-N" against the average stock's 100-M (red when worse than average). Same stored past-case numbers; nothing new is trained.

**Layout and look (owner 2026-12-24; supersedes the matching parts above).** (1) Order: the scores card is the FIRST thing under the stock name; the overall score, its status pill and "Why this score?" come below it, wrapped in one "Finwerse score" card. (2) Each card carries its own Short / Medium / Long tabs (both start on the timeframe chosen on Home; switching one does not change the other). (3) The scores card is titled "Chances from past cases" with a "LIVE TRIAL" pill and is visual first: a big rank "#27 of 2,054" with "stocks today · next 1.5 months", a group pill ("Top 2%") and a bar filled to where the stock sits; one tinted move tile (green for the rise row, red for the fall row) with "▲ Rose at some point", the big "+4.8%", "Came true 64 in 100" and a ring gauge of that 64; two ring tiles side by side for "Beat most stocks" / "Beat Nifty 50" (or the did-worse side), each ring with the number in the middle, a tick at the average stock and "avg 50  +8" under it; the chips and the one-line footer as before. Rings fill in 600 ms, instantly under Reduce Motion (`components/ui/Ring.tsx`). (4) **No "at least this much in 60 of 100 cases" line and no single-year range ("years: 45-81") anywhere** (stock page, accessibility labels and Ask AI); "came true N in 100" is enough. [2027-01-02: the one shared line "In 60 of 100 similar past cases the price reached at least this level at some point. Both can happen." is back, see "Both move lines" below; the year range stays hidden.]

**Plain words first (owner 2026-12-24, later the same day; supersedes item 3 above).** "A 5th standard kid should understand it in 5 seconds." Title "What happened before" with the LIVE TRIAL pill, the tabs, then one intro line: "When stocks looked like this before, here is what happened next." Every number sits inside a short sentence: the move tile reads "▲ The price went up at least / +3.1% / at some time within 2 weeks", with a small ring and "When we showed this before, it was right 58 of 100 times." under a thin line; the ring tiles read "Did better than most stocks" / "Did better than the Nifty 50" (or the did-worse side) with "58 of 100 times · usual stock: 50"; the loss chip reads "▼ When it fell, it usually fell / 3.2% / Usual stock: 4.3%". The day's rank is no longer a headline: one small grey line at the end, "Rank today: 15 of 2,054 stocks (top 1%)", above the footer. While the card's first copy loads, its space is held so the screen does not jump. Words built in `src/probability/lines.ts` (`plainWords`, `INTRO`, `rightLine`, `rankLine`; tested).

**Shorter words for a total beginner (owner 2026-12-24, final; supersedes the wording in the two notes above).** Scores card: title "How this stock did in times like now" (no punctuation) with a "NEW" pill; under the tabs one line with the period ("Next 2 weeks" / "Next 1.5 months" / "Next 6 months"); no intro line; move tile "▲ Went up 3.1% or more", the big "+3.1%", and "Accuracy 58%" beside a small ring; ring tiles "Beat most stocks" / "Beat the market (Nifty 50)" (or "Did worse than ..."), "58 of 100 times", "others 50"; loss row "▼ If it fell: usually −3.2%", "others −4.3%"; rank line "#15 of 2,054 stocks today"; footer "Test version · Not advice · 23 Dec 2026" ("Short price history" added when history is limited). (The single move tile and "Accuracy 58%" are replaced by the two tiles of "Both move lines" below, 2027-01-02.) Finwerse score card: under its tabs "7–30 days" / "1–4 months" / "4–12 months"; the score with "scale −100 to 100" under it; the status pill is the band word only (Weak / Okayish / Strong; "Steady" and "momentum" retired); rows renamed "Price trend" (technical), "Company finances" (safety), "News mood" (sentiment), each showing "Strong 68" in the band colour with no note line; no sentiment shows "No recent news". Accessibility labels keep full sentences.

## Motion and caching (mobile, 2026-12-22, owner: "smooth, lively, professional; snappy and instant")
Built from Emil Kowalski's animate-expo / improve-animations rules (`research/mobile-ui-audit-2026-12-22.md`). Motion runs on the UI thread (Reanimated), uses transform and opacity only, stays under 300 ms, and is reduced under the system Reduce Motion setting.
- **Segmented switches** (Short / Medium / Long on Home, Stock, Health): the highlight slides, 220 ms strong ease-in-out (`components/ui/SegmentedControl.tsx`).
- **Stock detail:** the score and pillar texts fade to the new timeframe (150 ms); bars grow or shrink to the new value (250 ms ease-out, `AnimatedBar`). Pull to refresh.
- **Home list:** fades in on a timeframe change (150 ms); rows and search results shrink to 0.97 while pressed (`PressableScale`, 120 ms) and start loading that stock's scores on touch.
- **Pushed screens** (stock, article, alerts, impulse, news) slide in from the right on both platforms; fade under Reduce Motion.
- **Sheets** (Add / Sell / Edit holding, chat feedback): the backdrop fades, the panel slides up (`SheetEnter`, 280 ms iOS sheet curve).
- Not animated on purpose: scrolling, the keyboard, tab changes beyond the existing swipe, every number tick, rows of virtualized lists.

**Caching** (`apps/mobile/src/cache/cache.ts`): every screen shows its last saved copy at once (memory, then phone storage) and refreshes quietly behind it; a placeholder appears only when nothing is saved yet, and "no results" only after a real load finished.
- Stock detail: one request holds all three timeframes, cached per symbol (10 min), so switching timeframe never re-downloads; also warmed when a row is touched.
- Home: each timeframe's list is kept separately; the other two load quietly after the first, so switching is instant.
- Portfolio holdings and Portfolio Health: saved per signed-in user (and per timeframe for Health).
- Private entries are keyed by user id and every saved copy is wiped on Sign Out.
- **Nothing waits forever (owner report 2026-12-23).** On mobile data the app showed a startup spinner for a long time, a home pull-to-refresh that never stopped and stock pages whose loader never ended, with no request reaching the server: one stalled Supabase call (a sign-in renewal, which holds Supabase's sign-in lock) made every screen wait, and a shared fetch that never finished was joined by every later refresh. Limits now: every Supabase network call 15 s (`packages/shared/src/supabase.ts fetchWithTimeout`); the session read before an API request 5 s, then the last known session is used (`sessionQuick`); one shared screen fetch 45 s, then it fails, the screen shows its "Couldn't refresh" state and the next refresh sends a new request (`cache.ts FETCH_LIMIT_MS`); the opening spinner 8 s, then the app opens with the session saved on the phone while the renewal finishes in the background (`auth-context.tsx`). Tests: `npm run test:limits`. **Transport (same day, after the limits did not cure it):** Render and Supabase logs showed that, on mobile data, the app's API requests (axios over React Native's XMLHttpRequest) stopped reaching the server after the first minutes of a session while Ask AI's requests (Expo's native `expo/fetch`) from the same phone kept arriving. All API requests now go through `expo/fetch` via an axios adapter (`apps/mobile/src/api/fetchAdapter.ts`), each aborted at its `timeout` (30 s, one retry on a timeout or a 502/503/504).
- Alerts, Market News, Portfolio News, Impulse Analyzer and Ask AI (the last chat and chat list) open on their saved copy too (per user, wiped on Sign Out); Ask AI refreshes the shown chat quietly, never replacing a chat the user has since changed.
- "Has it changed?": the API fingerprints its read answers (ETag, `services/etag.py`); the app keeps the last answer per address in memory and an unchanged answer comes back as an empty 304.
- **Haptics** (`apps/mobile/src/haptics.ts`, `expo-haptics`, needs an app build made on or after 2026-12-22; older builds load the same update and simply do nothing): a selection tick when a segmented switch changes; success when a holding is added or sold, or an alert saved; light when a holding is edited or deleted, or an alert deleted. Only after the action succeeded; never on scroll; always with a visible change.
- Press feedback (`PressableScale`) on list rows, Portfolio card actions, More, Alerts, Login, News and Impulse buttons; the Portfolio All / Held / Sold filter uses the sliding switch; the Health gauge arc draws in on first load (600 ms) and glides on a timeframe change (300 ms).

## Error States

Not verified screen-by-screen during this migration. `harness/patterns/ui-ux.md` (once ported) sets the bar every screen should be checked against: empty / loading / error / populated states all designed, errors in plain language (never a raw stack trace), destructive actions (delete holding, delete alert) confirm before executing.

## Cross-Cutting UI Rules (from `PRODUCT_CONTEXT.md`, apply on every screen showing scores)

- Score color bands: Red <40, Amber 41-65, Green 66-100 — must be visually consistent across Discover/Home, StockDetail, Portfolio Health, and anywhere else a score renders
- Three holding-period labels (Short/Medium/Long) must read identically everywhere they appear — no per-screen wording drift
- For screens under the mobile visual redesign (see "Design System — Mobile Redesign" above), color bands render using the redesign's palette (positive/negative/warning tokens) but the band **thresholds** never change — Red/Amber/Green cutoffs stay exactly as above regardless of which color tokens paint them

**Stock screen pass 3 (owner 2026-12-24, from a screenshot).** The company name sits in the top row beside the back button (20 pt, ticker and exchange under it), not as a separate big heading. The tabs on both stock cards say how long, not Short / Medium / Long: the "How this stock did in times like now" card uses "2 weeks / 1.5 months / 6 months" and the Finwerse score card "7–30 days / 1–4 months / 4–12 months"; the period line under the tabs is gone because the tab says it (same three buckets, platform rule 3). In the move tile the move ("+4.8% or more", 40 pt) is the main number and accuracy is second (48 pt ring, small grey "Accuracy" label). The two ring tiles show the number once, in the ring, with "times out of 100" under the label; their "others N" line and the average tick on the ring are removed (the accessibility sentence still names the average). The loss chip keeps "others −N%".

**Both move lines, price levels and the live price (owner 2027-01-02, `probability-scores.md` rule 72; built on staging 2027-01-02 (3dfbf8f api, 35e41d5 mobile), switch off until the owner turns it on; not yet published by EAS update; open wording items in rule 72g).** Supersedes, for rows with `mv_up_pct` and `mv_dn_pct`: the one-row choice (owner 2026-12-23 and 2026-12-25), the single move tile and its "Accuracy N%" ring (2026-12-24 notes above), the caption "Shown because the <side> reading has come true more often.", and item 4 of "Layout and look" only for the one shared line below (the "years: low-high" range stays hidden). Applies on every tab (2 weeks, 1.5 months, 6 months). Words and numbers are built in `src/probability/lines.ts` (tested); `moveSide` and its constants are deleted.
- **Base line** (above the tiles, small grey): "From ₹1,234.55 (close on 1 Jan 2027)" = `base_close` and `base_date`. Prices: rupee sign, Indian digit grouping, 2 decimals.
- **Two tiles side by side, equal width, same order on every stock:** left "▲ Rose to", right "▼ Fell to". Each tile: the big number is the level (`mv_up_price` / `mv_dn_price`, e.g. "₹1,286.40"); under it the change "+₹51.85 · +4.2%" / "−₹45.70 · −3.7%" (rupees = level − `base_close`; % = the stored size, one decimal; the minus is U+2212); then a small ring filled to the side's own came-true number (`mv_up_came_true` / `mv_dn_came_true`, no number inside the ring) with the label "Past accuracy" and "58 in 100" beside it. A side whose came-true number is null shows no ring and no "Past accuracy". Both tiles use the same neutral surface and text colours and the same accent colour for the ring: never the green/red positive/negative tokens, because neither side is good or bad. The "Past accuracy" label and the ring without a number keep these rings visibly different from the "Did better than most stocks" / Nifty 50 rings (number in the middle, "times out of 100").
- **One shared line under the tiles:** "In 60 of 100 similar past cases the price reached at least this level at some point. Both can happen." (60 = `mv_conf`).
- **No base price** (`base_close` null): no base line; the big numbers are "+4.2%" and "−3.7%" and the change line is not shown; everything else is the same.
- **Large text:** at the largest accessibility text sizes the two tiles stack, rise above fall.
- **Accessibility:** each period's two tiles and the shared line are one element with one sentence, e.g. "Next 2 weeks, from 1,234 rupees 55 paise, the close on 1 Jan 2027. In 60 of 100 similar past cases the price rose to at least 1,286 rupees 40 paise, up 4.2 percent, and fell to 1,188 rupees 85 paise or lower, down 3.7 percent, at some point. Both can happen. Past accuracy: the rise reading was right 58 of 100 times, the fall reading 57 of 100 times." (Without a base price: "rose at least 4.2 percent ... fell at least 3.7 percent ...".)
- **Live price (on tap only).** Under the shared line, a text button "Check the live price" (44 pt touch target). Tapping calls `GET /stocks/{symbol}/live-price` once; while it runs the button reads "Checking the live price…" and is disabled. On success two lines appear and the button becomes "Check again":
  - line 1: "Now ₹1,250.10 (2:05 PM)"; when `market_open` is false: "Now ₹1,250.10 (3:29 PM, market closed)"; when `as_of` is not today (IST): "Now ₹1,250.10 (31 Dec, 3:29 PM, market closed)". Time from `as_of`, h:mm AM/PM, IST.
  - line 2, two parts joined by " · ": rise part "₹36.30 below the rise level" (= `mv_up_price` − live price), or "Already above the rise level today" when the live price is at or above `mv_up_price`; fall part "₹61.25 above the fall level" (= live price − `mv_dn_price`), or "Already below the fall level today" when the live price is at or below `mv_dn_price`. Subtraction only, 2 decimals; the levels, percents and accuracies on the tiles never change.
  - line 2 is not shown when the levels are null, or when the live price is below 0.6× or above 1.6× `base_close` (the batch's unexplained-move limits, a sign of a split or bonus since the score date); then line 1 is followed by "The saved levels may be out of date." (Assumed guard, see the spec change summary.)
  - The live price is kept in memory for the open stock page only (never saved to the phone cache, never shown on a later visit); switching the tab recomputes line 2 against that period's levels without a new request. It is announced as a polite live region.
  - Errors: 503 shows "Live price is not available right now."; 429 shows "Too many checks. Please try again in a minute."; a network failure shows the 503 sentence. The button stays tappable ("Check again").
  - The button is shown only to a signed-in user and only when the stock has a scores-card row.

**Default theme (owner 2026-12-24; changed 2026-12-27, built on staging 2026-12-27 (not on main): a first launch uses System, see "Screen: More" -> More fixes).** A first launch uses System (light when the phone reports nothing); a theme the user already chose (saved on the phone) still wins. `userInterfaceStyle` in `app.json` is now `"automatic"` on staging, but phones only get it (and any native splash change) with the next native build.
