"""DRY RUN ONLY: find candidate short names for our stocks from Wikidata (owner 2026-12-25: "on Angel One I type cairn and
see Vedanta; make name matching as robust as the big apps, not hand-made").

Writes NOTHING to the database. It reads symbol_mapping (plain SELECT) and two public sources, and writes a review file:

  1. NSE EQUITY_L.csv: SYMBOL -> ISIN (the official share id), so each of our stocks is matched to Wikidata exactly.
  2. Wikidata (query.wikidata.org, public SPARQL) for every company with an Indian ISIN (INE...):
       - its other English names (aliases)
       - companies that MERGED INTO it or were REPLACED BY it (Cairn India -> Vedanta, HDFC Ltd -> HDFC Bank)
       - its subsidiaries (parent organization / owned by) and its brands (Jio Platforms -> Reliance)

Every candidate is cleaned and checked before it is listed:
  - normalized as the stock search normalizes; at least 3 letters; Latin letters only
  - not the stock's own ticker or name, not one of its current short names
  - not a single ordinary English word ("Jet", "Power" alone)
  - not another listed company's ticker, name or short name, and not claimed by two of our stocks (listed as a conflict)

    cd apps/api && python -m scripts.alias_candidates_wikidata --out <dir>

Output in <dir>: alias_candidates.json ({SYMBOL: [{"alias", "source", "from"}]}) and alias_candidates.md (counts, samples,
conflicts). After the owner reviews it, the accepted list becomes a checked-in source that scripts/sync_company_names.py reads
(that script rebuilds every stock's short names monthly, so anything written straight into the table would be wiped).
"""
import argparse
import json
import os
import sys
import time

import httpx

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from scripts.sync_company_names import (BROWSER_HEADERS, EQUITY_L_URL, NameSyncAbort, decode_aliases, download_csv, normalize,  # noqa: E402
                                        _read_rows)
from agent.plain_words import is_plain_word  # noqa: E402

WDQS = "https://query.wikidata.org/sparql"
# A generic client name only (no personal details in requests to outside services).
UA = {"User-Agent": "FinwerseAliasDryRun/0.1 (stock-name research script)", "Accept": "application/sparql-results+json"}

Q_COMPANIES = """
SELECT ?item ?isin ?label (GROUP_CONCAT(DISTINCT ?alt; separator="|") AS ?alts) WHERE {
  ?item wdt:P946 ?isin . FILTER(STRSTARTS(?isin, "INE"))
  OPTIONAL { ?item rdfs:label ?label FILTER(LANG(?label) = "en") }
  OPTIONAL { ?item skos:altLabel ?alt FILTER(LANG(?alt) = "en") }
} GROUP BY ?item ?isin ?label
"""
# ?src relates to ?target (a company with an Indian ISIN). P7888 merged into, P1366 replaced by: src is a former company now
# part of target. P749 parent organization, P127 owned by: src is a subsidiary of target. Target P1716 brand: src is a brand.
Q_RELATED = {   # one query per link (a single joined query times out on Wikidata)
    "merged into": "?src wdt:P7888 ?target .",
    "replaced by": "?src wdt:P1366 ?target .",
    "subsidiary": "?src wdt:P749 ?target .",
    "owned by": "?src wdt:P127 ?target .",
    "brand": "?target wdt:P1716 ?src .",
}
Q_RELATED_TPL = """
SELECT ?isin ?srcLabel (GROUP_CONCAT(DISTINCT ?alt; separator="|") AS ?alts) WHERE {
  ?target wdt:P946 ?isin . FILTER(STRSTARTS(?isin, "INE"))
  LINK
  ?src rdfs:label ?srcLabel FILTER(LANG(?srcLabel) = "en")
  OPTIONAL { ?src skos:altLabel ?alt FILTER(LANG(?alt) = "en") }
} GROUP BY ?isin ?srcLabel
"""
# Words that say nothing about which company it is; an alias made only of these is dropped.
GENERIC = {"limited", "ltd", "india", "indian", "private", "pvt", "company", "co", "corporation", "corp", "group", "industries",
           "the", "and", "of", "holdings", "services", "bank", "finance", "foundation", "trust"}


def sparql(query: str, client) -> list:
    for attempt in range(3):
        try:
            r = client.get(WDQS, params={"query": query, "format": "json"}, headers=UA, timeout=120.0)
            if r.status_code == 200:
                return r.json()["results"]["bindings"]
            if r.status_code in (429, 503):
                time.sleep(10 * (attempt + 1))
                continue
            raise NameSyncAbort(f"Wikidata returned HTTP {r.status_code}")
        except httpx.HTTPError as e:
            if attempt == 2:
                raise NameSyncAbort(f"Wikidata request failed: {e}")
            time.sleep(5)
    raise NameSyncAbort("Wikidata kept refusing (rate limit)")


def parse_isins(csv_text: str) -> dict:
    """{SYMBOL: ISIN} from EQUITY_L.csv."""
    out = {}
    for sym, isin in _read_rows(csv_text, ("SYMBOL", "ISIN NUMBER"), "EQUITY_L.csv"):
        if sym and isin:
            out[sym.upper()] = isin.upper()
    if len(out) < 1500:
        raise NameSyncAbort(f"EQUITY_L.csv gave only {len(out)} ISINs")
    return out


def latin(s: str) -> bool:
    return all(ord(c) < 0x250 for c in s)


def clean_candidate(alias: str):
    """The normalized form, or None when it can never be a safe short name."""
    if not alias or not latin(alias):
        return None
    n = normalize(alias)
    words = n.split()
    if len(n.replace(" ", "")) < 3 or not words or all(w in GENERIC for w in words):
        return None
    if len(words) == 1 and is_plain_word(words[0]):
        return None
    return n


def build(rows: dict, isins: dict, companies: list, related: list) -> dict:
    """rows: {SYMBOL: (company_name, aliases_text)} from symbol_mapping."""
    by_isin = {isin: sym for sym, isin in isins.items() if sym in rows}
    # every name already taken by one of our stocks: its ticker, its name, its current short names
    taken = {}
    for sym, (name, al) in rows.items():
        for t in [sym, name or ""] + decode_aliases(al):
            n = normalize(t)
            if n:
                taken.setdefault(n, set()).add(sym)
    found = {}                                   # SYMBOL -> {norm alias: (alias, source, from)}
    for b in companies:
        sym = by_isin.get(b["isin"]["value"])
        if not sym:
            continue
        for alt in (b.get("alts", {}).get("value") or "").split("|"):
            found.setdefault(sym, {}).setdefault(clean_candidate(alt) or "", (alt, "other name", "Wikidata"))
    for b in related:
        sym = by_isin.get(b["isin"]["value"])
        if not sym:
            continue
        kind, label = b["kind"]["value"], b["srcLabel"]["value"]
        for alt in [label] + (b.get("alts", {}).get("value") or "").split("|"):
            found.setdefault(sym, {}).setdefault(clean_candidate(alt) or "", (alt, kind, label))
    claims = {}
    for sym, d in found.items():
        d.pop("", None)
        for n in d:
            claims.setdefault(n, set()).add(sym)
    accepted, conflicts, dropped_same = {}, [], 0
    for sym, d in sorted(found.items()):
        for n, (alias, source, frm) in sorted(d.items()):
            owners = taken.get(n, set())
            if owners == {sym}:
                dropped_same += 1                   # already its ticker, name or short name
                continue
            if owners - {sym}:
                conflicts.append({"symbol": sym, "alias": alias, "source": source, "from": frm, "already_names": sorted(owners - {sym})})
                continue
            if len(claims[n]) > 1:
                conflicts.append({"symbol": sym, "alias": alias, "source": source, "from": frm, "also_claimed_by": sorted(claims[n] - {sym})})
                continue
            accepted.setdefault(sym, []).append({"alias": alias, "source": source, "from": frm})
    return {"accepted": accepted, "conflicts": conflicts, "already_known": dropped_same,
            "stocks_matched": len({by_isin[b["isin"]["value"]] for b in companies if b["isin"]["value"] in by_isin}),
            "stocks_total": len(rows)}


def report_md(res: dict, rows: dict, watch=("VEDL", "RELIANCE", "HDFCBANK", "PWL", "ETERNAL", "LTIM", "TATAMOTORS", "TMPV")) -> str:
    acc = res["accepted"]
    n_alias = sum(len(v) for v in acc.values())
    by_src = {}
    for v in acc.values():
        for a in v:
            by_src[a["source"]] = by_src.get(a["source"], 0) + 1
    lines = ["# Wikidata short-name candidates (dry run, nothing written)", "",
             f"- Our stocks matched to Wikidata by ISIN: {res['stocks_matched']} of {res['stocks_total']}",
             f"- New candidate short names: {n_alias} for {len(acc)} stocks",
             f"- By source: " + ", ".join(f"{k} {v}" for k, v in sorted(by_src.items(), key=lambda x: -x[1])),
             f"- Already known (skipped): {res['already_known']}",
             f"- Conflicts held back (would point at another stock, or two stocks claim it): {len(res['conflicts'])}", "",
             "## Stocks to check by eye", ""]
    for sym in watch:
        if sym in rows:
            got = ", ".join(f"{a['alias']} ({a['source']})" for a in acc.get(sym, [])) or "none"
            lines.append(f"- **{sym}** ({rows[sym][0]}): {got}")
    lines += ["", "## First 40 stocks with candidates", ""]
    for sym in sorted(acc)[:40]:
        lines.append(f"- {sym}: " + ", ".join(f"{a['alias']} ({a['source']})" for a in acc[sym][:8]))
    lines += ["", "## First 30 conflicts", ""]
    for c in res["conflicts"][:30]:
        lines.append(f"- {c['symbol']}: {c['alias']} ({c['source']}) -> " + (", ".join(c.get("already_names") or c.get("also_claimed_by") or [])))
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, help="folder for alias_candidates.json and alias_candidates.md")
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    with httpx.Client() as client:
        isins = parse_isins(download_csv(EQUITY_L_URL, client))
        companies = sparql(Q_COMPANIES, client)
        related = []
        for kind, link in Q_RELATED.items():
            for row in sparql(Q_RELATED_TPL.replace("LINK", link), client):
                row["kind"] = {"value": "subsidiary" if kind == "owned by" else kind}
                related.append(row)
            print(f"{kind}: {len(related)} rows so far", flush=True)
            time.sleep(2)
    from scripts.sync_company_names import DbStore
    rows = DbStore().read()                      # plain SELECT; nothing is written
    res = build(rows, isins, companies, related)
    with open(os.path.join(a.out, "alias_candidates.json"), "w", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False, indent=1)
    md = report_md(res, rows)
    with open(os.path.join(a.out, "alias_candidates.md"), "w", encoding="utf-8") as fh:
        fh.write(md)
    print(md[:3000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
