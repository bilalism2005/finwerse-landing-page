"""Populate symbol_mapping.company_name and symbol_mapping.aliases for stock search.

Manual, run once after the company_name/aliases DDL and then roughly monthly (or after
a known rename) -- NOT part of any cron. See spec/capabilities/stock-search.md rules 1-10.

    cd apps/api && python -m scripts.sync_company_names [--dry-run]

Sources: NSE EQUITY_L.csv (current names), NSE symbolchange.csv (former tickers and
former company names), and the checked-in curated nicknames in
config/stock_aliases.json. Only `company_name` and `aliases` are ever written, only
for existing rows we can match; rows are never inserted. Fails closed: any bad
download / non-200 / missing header / too few rows / malformed curated JSON /
match rate below MIN_MATCH_RATE (80%) exits non-zero with NO database writes.
--dry-run does everything except the write and logs the would-be changes.
"""
import argparse
import csv
import io
import json
import logging
import os
import re
import sys
import unicodedata

# Ensure the parent directory (apps/api) is on the path when run as a plain script.
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import httpx
from services.stock_aliases import parse_curated
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

EQUITY_L_URL = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
SYMBOLCHANGE_URL = "https://nsearchives.nseindia.com/content/equities/symbolchange.csv"
CURATED_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), '..', 'config', 'stock_aliases.json')
)

MIN_EQUITY_ROWS = 1500
MIN_SYMBOLCHANGE_ROWS = 500  # real file is ~1,100 rows; a truncated file must not strip aliases
MIN_MATCH_RATE = 0.80  # real data: ~84.8% (rest are ETFs/*NSETEST/delistings); a wrong file matches far lower
MAX_CHAIN_DEPTH = 10
MAX_ALIASES = 12
CURATED_VERSION = 1

# nsearchives.nseindia.com rejects requests without a browser User-Agent + Referer.
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/csv,*/*;q=0.8",
    "Referer": "https://www.nseindia.com",
}


class NameSyncAbort(Exception):
    """Raised for any condition that must abort with no DB writes."""


def download_csv(url: str, client=None) -> str:
    try:
        getter = client.get if client is not None else httpx.get
        resp = getter(url, headers=BROWSER_HEADERS, timeout=30.0, follow_redirects=True)
    except Exception as e:
        raise NameSyncAbort(f"download failed for {url}: {e}")
    if resp.status_code != 200:
        raise NameSyncAbort(f"download of {url} returned HTTP {resp.status_code}")
    return resp.content.decode("utf-8-sig", errors="replace")


# ---------------------------------------------------------------- pure helpers

def collapse(s) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()


def normalize(s: str) -> str:
    """Mirror of the on-device normalizer (spec rule 12): NFKD, strip marks,
    lower-case, ' & ' -> ' and ', other '&' removed, non a-z0-9 -> space."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = s.replace(" & ", " and ").replace("&", "")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return collapse(s)


def _read_rows(csv_text: str, required: tuple, label: str):
    reader = csv.reader(io.StringIO(csv_text))
    try:
        header = next(reader)
    except StopIteration:
        raise NameSyncAbort(f"{label} is empty")
    cols = {(h or "").strip().lower(): i for i, h in enumerate(header)}
    missing = [r for r in required if r.lower() not in cols]
    if missing:
        raise NameSyncAbort(f"{label} is missing header(s) {missing}; found {sorted(cols)}")
    idx = [cols[r.lower()] for r in required]
    for row in reader:
        yield tuple(collapse(row[i]) if i < len(row) else "" for i in idx)


def parse_equity_l(csv_text: str) -> dict:
    """{SYMBOL: company name} (symbols trimmed + upper-cased, names whitespace-collapsed)."""
    out = {}
    for sym, name in _read_rows(csv_text, ("SYMBOL", "NAME OF COMPANY"), "EQUITY_L.csv"):
        sym = sym.upper()
        if sym and sym not in out:
            out[sym] = name
    if len(out) < MIN_EQUITY_ROWS:
        raise NameSyncAbort(
            f"EQUITY_L.csv parsed to only {len(out)} symbols (< {MIN_EQUITY_ROWS}); refusing to sync")
    return out


def parse_symbolchange(csv_text: str) -> list:
    """[(company name, OLD, NEW)] with symbols upper-cased; rows with an empty or
    identical old/new symbol are skipped."""
    rows = []
    for name, old, new in _read_rows(
            csv_text, ("NAME OF THE COMPANY", "OLD SYMBOL", "NEW SYMBOL"), "symbolchange.csv"):
        old, new = old.upper(), new.upper()
        if old and new and old != new:
            rows.append((name, old, new))
    if len(rows) < MIN_SYMBOLCHANGE_ROWS:
        raise NameSyncAbort(
            f"symbolchange.csv parsed to only {len(rows)} data rows (< {MIN_SYMBOLCHANGE_ROWS}); refusing to sync")
    return rows


def load_curated(path: str = CURATED_PATH) -> dict:
    """{alias string: [SYMBOL, ...]} from the curated JSON; aborts on any problem."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        raise NameSyncAbort(f"curated alias file missing: {path}")
    except (OSError, ValueError) as e:
        raise NameSyncAbort(f"curated alias file unreadable/malformed ({path}): {e}")
    try:
        out, _prio = parse_curated(data)
    except ValueError as e:
        raise NameSyncAbort(f"curated alias file: {e}")
    return out


def resolve_chains(changes: list, listed: set):
    """Resolve every old symbol to its terminal current symbol.

    Returns (terminals, stats): terminals = {old: terminal} for unambiguous,
    non-cyclic chains of depth <= MAX_CHAIN_DEPTH; `listed` olds are excluded."""
    graph = {}
    for _name, old, new in changes:
        graph.setdefault(old, set()).add(new)

    def terminals_of(sym):
        """(set of terminals, bad) following all branches; bad on cycle/overlong."""
        found, bad = set(), False
        stack = [(sym, (sym,))]
        while stack:
            node, path = stack.pop()
            nxt = graph.get(node)
            if not nxt:
                found.add(node)
                continue
            for n in nxt:
                if n in path or len(path) > MAX_CHAIN_DEPTH:
                    bad = True
                    continue
                stack.append((n, path + (n,)))
        return found, bad

    stats = {"chains_resolved": 0, "cycles_or_overlong": 0, "ambiguous": 0, "currently_listed": 0}
    terminals = {}
    for old in sorted(graph):
        found, bad = terminals_of(old)
        if bad:
            stats["cycles_or_overlong"] += 1
            continue
        if len(found) != 1:
            stats["ambiguous"] += 1
            continue
        if old in listed:
            stats["currently_listed"] += 1
            continue
        terminals[old] = next(iter(found))
        stats["chains_resolved"] += 1
    return terminals, stats, terminals_of


def finalize_aliases(candidates: list, symbol: str, company_name) -> list:
    """Hygiene (rule 9). `candidates` is in priority order (curated first); drop
    aliases normalizing to the symbol or company name, de-dup case-insensitively,
    cap at MAX_ALIASES (keeping highest priority), then sort alphabetically."""
    drop = {normalize(symbol), normalize(company_name or "")} - {""}
    seen, kept = set(), []
    for a in candidates:
        a = collapse(a)
        key = a.casefold()
        if not a or key in seen or normalize(a) in drop or not normalize(a):
            continue
        seen.add(key)
        kept.append(a)
    kept = kept[:MAX_ALIASES]
    return sorted(kept, key=lambda a: a.casefold())


def derive(db_symbols, equity: dict, changes: list, curated: dict) -> dict:
    """Pure plan: {"updates": {db_symbol: {"company_name": str|None, "aliases": list}},
    "unmatched": [...], "stats": {...}}. company_name None = leave untouched."""
    keymap = {}  # normalized symbol -> db symbol as stored
    for s in db_symbols:
        keymap[(s or "").strip().upper()] = s
    listed = set(equity)

    curated_targets = {}  # SYMBOL -> [alias, ...] (only symbols that exist in the DB)
    missing_curated = []
    for alias, targets in curated.items():
        for t in targets:
            if t in keymap:
                curated_targets.setdefault(t, []).append(alias)
            else:
                logger.warning(f"curated alias {alias!r} -> {t} skipped: not in symbol_mapping")
                missing_curated.append((alias, t))

    matchable = {k for k in keymap if k in equity or k in curated_targets}
    unmatched = sorted(k for k in keymap if k not in matchable)

    terminals, chain_stats, terminals_of = resolve_chains(changes, listed)

    ticker_aliases = {}  # terminal -> [old tickers as lowercase]
    for old, term in sorted(terminals.items()):
        if term in matchable and term in keymap:
            ticker_aliases.setdefault(term, []).append(old.lower())

    name_aliases = {}  # terminal -> [former company names]
    for name, _old, new in changes:
        found, bad = terminals_of(new)
        if bad or len(found) != 1:
            continue
        term = next(iter(found))
        if term in matchable and term in keymap and name:
            name_aliases.setdefault(term, []).append(name)

    updates = {}
    n_curated = n_changes = 0
    for key in sorted(matchable):
        dbsym = keymap[key]
        cname = equity.get(key)  # None when only matchable via curated alias
        cur = curated_targets.get(key, [])
        tick = ticker_aliases.get(key, [])
        nam = name_aliases.get(key, [])
        aliases = finalize_aliases(cur + tick + nam, key, cname)
        n_curated += len(cur)
        n_changes += len(tick) + len(nam)
        updates[dbsym] = {"company_name": cname, "aliases": aliases}

    stats = dict(chain_stats)
    stats.update({
        "db_rows": len(keymap),
        "matched": len(matchable),
        "unmatched": len(unmatched),
        "names_set": sum(1 for u in updates.values() if u["company_name"]),
        "rows_with_aliases": sum(1 for u in updates.values() if u["aliases"]),
        "curated_alias_links": n_curated,
        "symbolchange_alias_candidates": n_changes,
        "curated_targets_missing": len(missing_curated),
    })
    return {"updates": updates, "unmatched": unmatched, "stats": stats}


def encode_aliases(aliases: list):
    return json.dumps(aliases, ensure_ascii=False, separators=(",", ":")) if aliases else None


def decode_aliases(text) -> list:
    if not text:
        return []
    try:
        val = json.loads(text)
        return [str(x) for x in val] if isinstance(val, list) else []
    except ValueError:
        return []


def check_match_rate(plan: dict, equity: dict, db_symbols) -> float:
    """Rate = DB symbols that appear in EQUITY_L / all DB symbols (guards a wrong file)."""
    syms = [(s or "").strip().upper() for s in db_symbols]
    if not syms:
        raise NameSyncAbort("symbol_mapping is empty; nothing to sync")
    rate = sum(1 for s in syms if s in equity) / len(syms)
    if rate < MIN_MATCH_RATE:
        raise NameSyncAbort(
            f"only {rate:.1%} of symbol_mapping symbols match EQUITY_L (< {MIN_MATCH_RATE:.0%}); refusing to sync")
    return rate


# ------------------------------------------------------------------ DB access

class DbStore:
    """The only DB code. Imports are deferred so download/parse failures never
    need a connection."""

    def __init__(self):
        import models
        from database import SessionLocal
        self.models = models
        self.db = SessionLocal()

    def read(self) -> dict:
        """{stock_symbol: (company_name, aliases_text)} -- plain SELECT."""
        M = self.models.SymbolMapping
        return {r[0]: (r[1], r[2]) for r in self.db.query(M.stock_symbol, M.company_name, M.aliases).all()}

    def write(self, rows: dict):
        """rows: {stock_symbol: {"company_name": str|None, "aliases": text|None,
        "set_name": bool}}. One transaction; only these two columns are written."""
        M = self.models.SymbolMapping
        try:
            for sym, v in rows.items():
                values = {M.aliases: v["aliases"]}
                if v["set_name"]:
                    values[M.company_name] = v["company_name"]
                self.db.query(M).filter(M.stock_symbol == sym).update(values, synchronize_session=False)
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def close(self):
        self.db.close()


def main(argv=None, *, download=download_csv, store_factory=DbStore, curated_path=CURATED_PATH) -> int:
    ap = argparse.ArgumentParser(description="Sync symbol_mapping.company_name / aliases from NSE files.")
    ap.add_argument("--dry-run", action="store_true", help="do everything except the DB write")
    args = ap.parse_args(argv)

    try:
        equity_text = download(EQUITY_L_URL)
        change_text = download(SYMBOLCHANGE_URL)
        equity = parse_equity_l(equity_text)
        changes = parse_symbolchange(change_text)
        curated = load_curated(curated_path)
    except NameSyncAbort as e:
        logger.error(f"Aborting with no DB changes: {e}")
        return 1

    try:
        store = store_factory()
    except Exception as e:
        logger.error(f"Cannot open database, no changes applied: {e}")
        return 1
    try:
        existing = store.read()
        rate = check_match_rate(None, equity, list(existing))
        plan = derive(list(existing), equity, changes, curated)

        rows, changed = {}, 0
        for sym, u in plan["updates"].items():
            old_name, old_aliases = existing[sym]
            new_aliases = encode_aliases(u["aliases"])
            set_name = u["company_name"] is not None
            if (set_name and old_name != u["company_name"]) or old_aliases != new_aliases:
                changed += 1
                rows[sym] = {"company_name": u["company_name"], "aliases": new_aliases, "set_name": set_name}

        s = plan["stats"]
        logger.info(f"EQUITY_L match rate {rate:.1%}; {s}")
        logger.info(f"Unmatched symbol_mapping symbols (left untouched): {len(plan['unmatched'])}: {plan['unmatched']}")
        logger.info(f"Rows that would change: {changed} of {s['matched']} matchable")
        if args.dry_run:
            for sym in list(rows)[:10]:
                logger.info(f"[dry-run] {sym}: {rows[sym]}")
            logger.info("Dry run: no DB writes performed.")
            return 0
        if rows:
            store.write(rows)
        logger.info(f"company_name/aliases synced: {len(rows)} rows updated")
        return 0
    except NameSyncAbort as e:
        logger.error(f"Aborting with no DB changes: {e}")
        return 1
    except Exception as e:
        logger.error(f"DB error, rolled back, no changes applied: {e}")
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
