# News sentiment validation (Part D, spec/capabilities/sentiment-feed.md N12-N14)

Labelled 2026-12-27 by Claude (owner said to proceed; owner may relabel any row). Labels were set from the headline and the first lines of the stored article text, **before** any new-model answer was seen.

The labels live in `news-sentiment-validation/sample.csv`. Columns:
- `id`: the `stock_news.id`
- `symbol`: the stock it is tagged to
- `group`: how the row was picked
- `label`: positive / neutral / negative, for that stock
- `relevance`: subject / mentioned / not_relevant
- `clearly_negative`: yes / no

The headline is not copied into the file. Join on `id`.

## How the 100 were picked
The pick order is fixed: `order by md5(id::text || 'fw-val-1')`.

| Group | Count | Rule |
|---|---|---|
| random | 60 | The first 60 in the fixed order |
| bad_word | 17 | Old score above 0.9 and a bad word in the headline (strike, crash, fall, loss, fraud, probe, penalty, downgrade, plunge, slump, default, raid); 3 of the first 20 were already in the random group |
| old_negative | 6 | Old score below -0.05; the other 4 of the first 10 were already in the random group |
| list | 10 | List-style headlines ("stocks to buy", "top stocks to watch", "record date next week") taken from the random order |
| random_extra | 7 | The next ones in the random order, to make 100 |

## What the labels show about today's data
- **Tagging:**
  - Only 43 of 100 articles are mainly about the stock they are tagged to.
  - 45 only mention it, mostly in lists.
  - 12 are not about it at all. One example: ITI Ltd is tagged on a story about Industrial Training Institutes.
- **Sentiment on the 43 "subject" rows:** 26 positive, 8 neutral, 9 negative.
- **The old scorer (FinVADER on the whole article):**
  - It gives almost every neutral row a score above 0.9.
  - It labels several clearly bad stories positive:
    - RBL Bank "crashes 8%": 0.98
    - Suzlon "tanks 10% to 52-week low": 1.00
    - Goldman "Ola Electric Downgrade": 0.99
    - Solar Industries "fall up to 10%": 0.99
    - Tata stocks "fall": 0.97

## Ship rule (N13)
The new scorer can be switched on only if all of these hold:
- At least 75% of rows agree on the label.
- No row with `clearly_negative = yes` is labelled positive.
- The confusion matrix is reported here.

If the prompt is changed after seeing results, a fresh sample of 50 must also pass.

## Results: version ai-1, 2026-12-27
- **Run:** dry run with real Groq (openai/gpt-oss-120b for all 100), no database writes.
- **Command:** `python -m scripts.rescore_news_sentiment --compare-csv ../../research/news-sentiment-validation/sample.csv`

**Label confusion** (rows = person, columns = model):

| person \ model | positive | neutral | negative |
|---|---|---|---|
| positive | 27 | 0 | 0 |
| neutral | 28 | 26 | 3 |
| negative | 0 | 2 | 14 |

**Relevance confusion** (rows = person, columns = model). This is reported only, not a ship rule.

| person \ model | subject | mentioned | not_relevant |
|---|---|---|---|
| subject | 42 | 1 | 0 |
| mentioned | 5 | 27 | 13 |
| not_relevant | 0 | 6 | 6 |

Relevance agreement is 75 of 100.

**Gate:**
- Overall label agreement: **67/100, FAIL** (the rule is at least 75).
- Clearly negative stories labelled positive: **0, PASS**.
- **On the 43 rows the person marked "subject"** (the only rows that count toward scores): **36/43 = 84%**. All 7 misses are neutral against a mild sign:
  - Laser Power, Advance Agrolife, Titan, Aastha Spintex, Poonawalla: neutral → positive.
  - Berger Paints, Man Infra: neutral → negative.
- **Where the misses come from:** 21 of the 28 "neutral → positive" rows are list or "mentioned" articles. For those, the person labelled the effect on that one stock, while the model labelled the mood of the whole article.

**Decision:** `SENTIMENT_AI_ENABLED` stays off until the owner chooses among A, B and C (open item O-N6 in `spec/capabilities/sentiment-feed.md`).

## Option A check (2026-12-27)
The owner chose A: labels shown and counted only on stories mainly about the stock. In use, the **model's** relevance call decides which rows get a label, so the gate is judged on the rows the model marked `subject` (same dry-run answers, no new model calls):

| Measure | Result |
|---|---|
| Rows the model marked `subject` | 47 (42 the person also marked `subject`, 5 the person marked `mentioned`) |
| Label agreement on those 47 | 35 of 47 = **74%** (gate 75%) |
| Clearly negative stories labelled positive | 0 |
| Opposite-direction misses (positive vs negative) | 0 |
| Person-`subject` rows the model did not mark `subject` | 1 of 43 |

All 12 misses: the person said neutral, the model said mildly positive (10) or mildly negative (2): Laser Power, Hexaware, Genus Power, Coal India, Advance Agrolife, Godrej Industries, Titan, Cyient, Aastha Spintex, Poonawalla (positive); Berger Paints, Man Infra (negative). The switch stays off until the owner accepts 74% or asks for option B.

**Owner decision (2026-12-27):** 74% accepted. `SENTIMENT_AI_ENABLED` switched on for the staging batch; all 3,466 stored rows re-scored at `ai-1` (0 failed). `subject` rows after the re-score: 1,394 positive (73%), 112 neutral (6%), 394 negative (21%), against 91% positive under the old scores.
