# Where extra stock names can come from (dry run, 2026-12-25)

Owner: "On Angel One I type cairn and see Vedanta; make name matching as robust as the big apps, not hand-made."
Nothing was written to the database. Script: `apps/api/scripts/alias_candidates_wikidata.py` (reads only).

| Source | What it gave | Verdict |
|---|---|---|
| NSE symbolchange.csv (already used) | renames only (Zomato -> Eternal) | keep |
| NSE corporate actions (our `corporate_actions` table, 105 merger / scheme rows) | only "Demerger" or "Scheme of Arrangement" on the surviving stock; the other company is never named | cannot give names |
| Wikidata, matched by ISIN | only 68 of our 2,440 stocks carry an ISIN there; 669 candidates for 52 stocks: 58 other names and 6 "replaced by" look good, 605 from subsidiaries / owned-by are mostly noise (patents, power plants, a cricket team) next to a few good ones (Jio, Jaguar Land Rover, Firstpost); no "merged into" links at all (Cairn India not found); 42 conflicts held back | too thin and too noisy on its own |
| Wikidata, matched by company name | not run: Wikidata was rate-limiting every client (outage) | try later |

## What would actually reach every stock

1. **A monthly model pass, checked by code (recommended):** for each of the 2,440 stocks, a model is asked for the names
   people use for it in India: former names, companies merged into it, well-known brands and short forms. Every answer
   goes through the same checks as the Wikidata run (no ordinary words, never another listed company's name, nothing two
   stocks claim) and into a review file before anything is used.
2. **Learn from the chat:** when the chat asks "Do you mean Vedanta Limited?" for "cairn oil" and the user taps Yes, that
   pair is saved as a candidate short name, reviewed, and then used by stock search too. This is the closest thing to how
   the big apps learn from their own search logs.
3. Keep Wikidata's "other names" and "replaced by" (the clean parts) as a small extra source.
