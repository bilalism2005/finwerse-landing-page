"""Shared reader for config/stock_aliases.json (spec/capabilities/stock-search.md).

Entry value forms: "SYMBOL", or a list of items, each "SYMBOL" or
{"symbol": "SYMBOL", "priority": <int>} (priority default 0; higher ranks first
among equal match tiers on the device). Priority is per symbol: a symbol's
priority is the max over every entry targeting it.
"""
import json
import os

CURATED_VERSION = 1
CURATED_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), '..', 'config', 'stock_aliases.json'))


def parse_curated(data) -> tuple:
    """-> ({alias: [SYMBOL, ...]}, {SYMBOL: priority}); raises ValueError if malformed."""
    if not isinstance(data, dict) or data.get("version") != CURATED_VERSION:
        raise ValueError(f"unknown version (expected {CURATED_VERSION})")
    aliases = data.get("aliases")
    if not isinstance(aliases, dict):
        raise ValueError("'aliases' must be an object")
    out, prio = {}, {}
    for alias, target in aliases.items():
        items = target if isinstance(target, list) else [target]
        if not isinstance(alias, str) or not alias.strip() or not items:
            raise ValueError(f"bad entry {alias!r}: {target!r}")
        symbols = []
        for it in items:
            p = 0
            if isinstance(it, dict):
                p = it.get("priority", 0)
                it = it.get("symbol")
                if isinstance(p, bool) or not isinstance(p, int):
                    raise ValueError(f"bad priority in entry {alias!r}")
            if not isinstance(it, str) or not it.strip():
                raise ValueError(f"bad entry {alias!r}: {target!r}")
            sym = it.strip().upper()
            symbols.append(sym)
            prio[sym] = max(prio.get(sym, 0), p)
        out[" ".join(alias.split())] = symbols
    return out, prio


def load_curated_file(path: str = CURATED_PATH) -> tuple:
    with open(path, encoding="utf-8") as f:
        return parse_curated(json.load(f))
