# Colour system and stock card alignment (24 Dec 2026)

Owner: "the alignment looks off ... colours aren't good. Come up with a new colour system. Look professional."
Skills used: design-review (contrast, alignment, platform conventions) and dataviz (`validate_palette.js`).

## New tokens

See `spec/ui.md` -> "Colour system 2026-12-24" for the table. Dark: deep slate (`#0E1116` / `#171C23` / `#202731`),
calm blue accent `#6EA8FF`, teal-green / gold / coral bands. Light: cool off-white canvas, white cards, blue `#1F5FD1`,
deep teal / dark gold / maroon bands.

## Contrast (WCAG ratio; text needs 4.5)

| Token | Dark: canvas / card / tile | Light: canvas / card / tile |
|---|---|---|
| textPrimary | 15.94 / 14.43 / 12.68 | 16.94 / 18.50 / 16.18 |
| textSecondary | 8.82 / 7.99 / 7.02 | 7.25 / 7.92 / 6.93 |
| textTertiary | 6.88 / 6.23 / 5.48 | 5.73 / 6.26 / 5.48 |
| accent | 7.84 / 7.10 / 6.24 | 5.32 / 5.81 / 5.08 |
| positive | 8.56 / 7.74 / 6.81 | 5.00 (lowest) |
| warning | 11.29 / 10.22 / 8.98 | 4.72 (lowest) |
| negative | 6.37 / 5.77 / 5.07 | 7.78 (lowest) |

## Band colours, dataviz validator

| Set | Worst colour-blind gap (target 8) | Normal-vision gap (floor 15) |
|---|---|---|
| Old dark (lime / amber / coral) | red-green pairs close | — |
| First try, green / amber / red | dark 6.5, light 1.0 | light 11.3 (fail) |
| **Chosen dark** `#22C3B0 #F2C230 #F26D4F` | **12.5** | **20.9** |
| **Chosen light** `#08736A #876500 #8F1D1D` | **10.1** | **15.2** |

Red-green pairs fail for colour-blind readers whatever the shade; moving green toward teal and red toward coral (dark) or
maroon (light) separates them on the blue-yellow axis and by lightness.

## Alignment fixes on the stock scores card

- One left edge: the ▲ / ▼ characters indented their lines by their own side spacing; the words "went up / went down /
  fell" and the +/− sign already carry the direction, so the characters are gone.
- The two ring tiles were centred while the rest of the card was left-aligned: now left-aligned, same 14 padding as every
  tile, and each label gets two lines of room so "58 of 100 times" lines up across both tiles.
- The NEW pill sits above the title, so the title uses the full width (no lone "now" on a second line).
- The loss row: words and number stacked on the left, "others" on the right, on one baseline.
- Finwerse score card: the big score is on the left edge with "scale −100 to 100" under it and the band pill on the right.

## Dark mode rebuilt from the light colours (same day)

Owner: "light mode looks good, dark doesn't; use the same colours as light, switch their proportions."
Method (`derive_dark.py`, OKLCH): keep each light colour's hue and chroma; raise only lightness until it reads at
4.5:1 on the dark canvas, card and tile and on its own 15% badge tint. Neutrals: the light canvas hue at dark lightness.

| Role | Light | Dark (same hue, lifted) | OKLCH L light -> dark |
|---|---|---|---|
| Accent | `#1F5FD1` | `#5391FF` | 0.52 -> 0.67 |
| Positive | `#08736A` | `#49A197` | 0.50 -> 0.65 |
| Warning | `#876500` | `#DDB968` | 0.53 -> 0.80 (lifted above red so the pair stays apart) |
| Negative | `#8F1D1D` | `#E46D64` | 0.43 -> 0.67 |

Validator (dark, `--pairs all`): colour-blind gap 8.9 (target 8), normal-vision gap 18.4 (floor 15).
First try with gold at the same lightness as red failed (3.7 / 13.3), so gold was raised, mirroring light mode where
maroon is the darkest of the three.
