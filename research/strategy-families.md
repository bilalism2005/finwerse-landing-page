# Strategy research: what to test for the new probability scores

Status: first pass, 2026-12-19. This is research, not spec. `spec/` stays the single source of truth until a spec is written from this.

## What we are trying to predict

Two separate models per stock and per timeframe (Short, Medium, Long), each shown as a 0-100 score:

| Score | Question it answers |
|---|---|
| Profit | Will the stock end the period above 0% after estimated trading costs? |
| Beating the market | Will the stock end the period ahead of Nifty 50? |

Training uses fixed trading-day checkpoints inside the ranges (about 15, 60 and 170 trading days). The app still shows the ranges.

## Data check

| Need | Result |
|---|---|
| Stock prices and volume | Held already, back to listing (1,458 stocks have 5+ years, 1,046 have 10+) |
| Nifty 50 daily prices | **Available from Angel One**: 8,119 daily candles, 6 Jul 1990 to 18 Dec 2026 (index token 99926000 on NSE, tested live) |
| Company financials over time | Not stored. Only the latest values exist, so they cannot be backtested yet |
| News tone | About 15 months, patchy, and none since 1 December |
| Daily Safety, Sentiment, Overall scores | Not stored, so no history |

## Strategy families to test

"Evidence" is what I found for India. Most links are secondary sources or summaries and have not been checked against full texts.

| Family | What it looks at | Data we have? | Evidence for India | Plan |
|---|---|---|---|---|
| **Relative strength / price momentum** (how a stock did over the last 3-12 months, especially against Nifty) | Price | Yes | Fairly strong across several studies. Return fades over time | First priority |
| **Closeness to the 52-week high** | Price | Yes | One study of 4,400+ stocks (2004-2023) calls it a robust, more stable effect than plain momentum. Source is a Scribd copy, so unverified | First priority |
| **Low volatility** (calm stocks) | Price | Yes | Consistent in several index studies; strong risk-adjusted results | Test, mainly for the profit score |
| **Trend and momentum indicators** (CCI, RSI, MACD, moving-average crossovers) | Price | Yes | Not found for India. They largely repeat each other | Keep as one family, tested at many settings |
| **Oversold bounce / mean reversion** (RSI low, price far below its average) | Price | Yes | Not found for India | Test for Short only |
| **Breakouts and volume surges** (new highs on high volume, volatility squeezes) | Price, volume | Yes | Mostly practitioner claims | Test |
| **Candlestick patterns** (Marubozu, Engulfing, Hammer) | Price | Yes | **Weak.** A 2008-2017 Sensex study found them beating buy-and-hold in only 3 of 10 years. Other small studies conflict and do not net out costs | Test last, as filters on other signals |
| **Delivery percentage** (share of volume actually taken into accounts) | NSE daily data | No | No rigorous research found. A "68% of 709 cases" figure comes from a screen whose method I could not verify | Add data later, low priority |
| **FII / DII flows** | NSE daily data | No (we only store quarterly FII holding) | **Weak.** One study finds flows follow prices; another finds weak or negative links to later returns; a daily test of 4,401 days found yesterday's flows don't predict today | Low priority |
| **Quality / value fundamentals** | Financials | No history | Quality depends heavily on liquidity; value has deep drawdowns | Needs stored history first |
| **Post-earnings drift** | Earnings dates, results | No | Nothing found for India | Later |
| **News and filings** | Text | Short history | Not tested | Later |

Two notes worth acting on:
- **"FII Activity" is the heaviest part of Safety today (20% in every timeframe).** The studies I found do not support flows as a strong predictor. It deserves a test of its own, separate from this project.
- **Market regime** (Nifty trending or sideways, calm or volatile) is a good way to decide which strategies to trust on a given day. It is not a strategy by itself.

## How we test without fooling ourselves

1. **One fixed label per model**: the stock's result at the checkpoint day, not "at any point in the range".
2. **Train on the past, test on the future** (walk-forward), with a gap equal to the holding period so the future never leaks into training (purging and embargo).
3. **Count every attempt.** Testing 20 strategies across 2,440 stocks guarantees some lucky winners. We apply a penalty for the number of tries (the Deflated Sharpe approach and Harvey and Liu's "haircut").
4. **Per-stock recipes only where earned**: start from a group result and let a stock depart from it only when its own history clearly supports it. Show the number of past cases behind each score.
5. **Costs included**, using brokerage, taxes and the buy/sell gap.
6. **Survivorship**: our list is today's listed stocks, so delisted failures are missing and results look better than they were. Compare with the full NSE history before trusting the numbers.
7. **Edges fade.** Published factor returns often shrink after publication, so every result is re-tested on the most recent years, and models are retrained on a schedule.
8. **Calibration**: a score of 75 must mean about 75 of 100 similar past cases ended well, checked on later data.

Before anything is trained, we must also confirm that past prices are adjusted for splits and bonus issues. If they are not, the returns are wrong.

## What I could not do

- I could not watch the videos in your document. I know them only by title: a Capsule playlist, Marubozu, Engulfing and Hammer, and FII/DII.
- No proper Indian study on delivery percentage or post-earnings drift turned up.
- Most sources were summaries. The factor and 52-week-high claims should be read from the original papers before we rely on them.

## Decisions made so far (2026-12-19)

1. Price adjustment comes first: fix price history for splits and bonus issues, and drop ETFs and barely-traded stocks. Checked on a sample of 250 stocks: most of the 15 extreme one-day moves since 2016 are unadjusted splits or bonuses (for example Cordelia -90%, Artemis Medicare -91%, Tech Mahindra -48% on 29 Nov 2026, TD Power -49% in Aug 2026), and four are ETFs. Today's scores for those stocks are distorted by this.
2. Three ways of choosing between strategies compete, with the same pass mark and the same penalty for number of tries: (a) a fixed blend, (b) weights chosen by market condition, (c) recent winner.
3. Models: gradient boosting as the main model, logistic regression as the baseline, a blend on top, then calibration. Two separate models per strategy, one for Profit and one for Beating Nifty 50.
4. Testing: latest ~5 years locked as a one-time final exam; rolling tests inside the older years; calendar-based splits; a gap equal to the holding period; shuffled-answer checks; pass mark written before looking.
5. Outliers: fix data errors, keep real shocks, soften extreme input values lightly. Outcomes are yes or no, so a huge move counts once.
6. The user-facing screen should warn when a known event is coming (for example results due) and say what we know about it. We cannot predict the surprise itself.

## Event data: stored, needs extraction, or not available

"Needs extraction" means we do not store it today but can probably fetch and keep it. "Source not checked" means I have not yet confirmed the source exists or how far back it goes.

| Data | Status | Note |
|---|---|---|
| Stock prices and volume | Stored | Unadjusted for splits and bonuses |
| Nifty 50 daily prices | Needs extraction | Confirmed live from Angel One back to 1990 |
| Splits, bonuses and other corporate actions | Needs extraction | Source not checked (NSE corporate actions) |
| Past quarterly and yearly results | Needs extraction | We fetch them but keep only the latest. Re-fetching uses IndianAPI quota |
| Results dates (calendar) | Needs extraction | Source not checked (NSE board meetings) |
| ASM/GSM surveillance lists, F&O ban list | Needs extraction | Source and history not checked |
| Bulk and block deals | Needs extraction | Source not checked |
| SEBI orders | Needs extraction | Text, needs reading by an AI. Source not checked |
| India VIX and market breadth | Needs extraction | Breadth can be computed from our own prices |
| Daily FII/DII flows, delivery percentage | Needs extraction | Source not checked |
| Corporate filings | Stored, but stopped on 12 Nov | Known fault: redirect from nseindia.com to nseindia.in |
| News | Stored, partial | Since Sept 2025, patchy, none since 1 Dec (IndianAPI quota) |
| Analyst expected results ("consensus") | Not found | Our sources give ratings, not estimates. Needed to measure real surprise |
| Social media sentiment | Not decided | Noisy, last priority |

## Sources

- [52-week-high and momentum in India, 4,400+ stocks (Scribd copy, unverified)](https://www.scribd.com/document/694152012/SSRN-id4587697)
- [Relative and absolute strength momentum in India, 2024](https://www.emerald.com/insight/content/doi/10.1108/IJOEM-09-2023-1518/full/html)
- [NSE research paper on momentum and overreaction](https://nsearchives.nseindia.com/content/research/res_paperfinal223.pdf)
- [NSE Indices momentum whitepaper, 2026](https://www.niftyindices.com/docs/default-source/indices/nifty200-momentum-30/momentum-strategy-whitepaper_2026.pdf)
- [Factor investing in India, S&P Dow Jones Indices](https://www.spglobal.com/spdji/en/research/article/an-index-approach-to-factor-investing-in-india)
- [Factor performance and turnover, freefincal](https://freefincal.com/does-factor-investing-outperformance-fail-for-high-turnover-stocks/)
- [Smallcase factor index comparison](https://www.smallcase.com/blog/factor-investing-india-nifty-factor-indices/)
- [Candlestick study on the Sensex, 2008-2017 (Scribd copy)](https://www.scribd.com/document/420963270/Abstract)
- [Bullish engulfing in five Nifty 50 stocks](https://www.ijisrt.com/statistical-validity-of-the-bullishengulfing-candlestick-in-largecap-indian-equities-evidence-from-five-nifty50-stocks)
- [FII and DII trading and returns, Arora 2016](https://ideas.repec.org/a/sae/globus/v17y2016i3p654-664.html)
- [Index returns and institutional trading](https://doi.org/10.34293/management.v9is1.4863)
- [FII flows and next-day market moves, Groww](https://digest.groww.in/p/what-if-the-story-we-tell-about-fiis)
- [The Deflated Sharpe Ratio, Bailey and Lopez de Prado](https://papers.ssrn.com/abstract=2460551)
- [Backtesting and the haircut Sharpe ratio, Harvey and Liu](https://www.cmegroup.com/content/dam/cmegroup/education/files/backtesting.pdf)
- [Purged cross-validation](https://en.wikipedia.org/wiki/Purged_cross-validation)
- [Angel One forum: Nifty 50 historical data](https://smartapi.angelone.in/smartapi/forum/post/10519)
