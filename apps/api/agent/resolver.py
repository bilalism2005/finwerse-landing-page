"""Entity resolver: a Python port of the on-device stock-search matcher
(apps/mobile/src/search/matcher.ts, spec/capabilities/stock-search.md rules 11-19) plus the
decision layer the chat needs (one clear match, a short choice list, or none).

The ranking rules are identical to the TypeScript matcher so the chat and the app agree on what
"relaince" means: normalise, strip trailing noise words, strict tiers 1-7 (ticker equal, ticker
prefix, name/alias equal, prefix, word-start, substring, then typo tolerance with an optimal
string alignment distance), curated priority, news tier, shorter match, alphabetical.
Data comes from symbol_mapping.company_name/aliases (nothing is hand-listed here).
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .plain_words import is_plain_word

MAX_RESULTS = 10
MAX_CHOICES = 5
NOISE_WORDS = {"limited", "ltd", "industries", "industry", "corporation", "corp", "company", "co", "inc", "pvt", "private"}

# IndexItem: (symbol, company_name | None, aliases, news_tier, priority)
IndexItem = Tuple[str, Optional[str], List[str], int, int]


def normalize(text: str) -> str:
    s = unicodedata.normalize("NFKD", text)
    s = re.sub(r"[̀-ͯ]", "", s).lower()
    s = s.replace(" & ", " and ").replace("&", "")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return s.strip()


def strip_noise(normalized: str) -> str:
    words = normalized.split(" ")
    end = len(words)
    while end > 1 and words[end - 1] in NOISE_WORDS:
        end -= 1
    return normalized if end == len(words) else " ".join(words[:end])


def display_name(name: str) -> str:
    out = []
    for word in name.strip().split():
        if not re.search(r"[aeiou]", word, re.IGNORECASE):
            out.append(word.upper())
        else:
            low = word.lower()
            out.append(re.sub(r"[a-z]", lambda m: m.group(0).upper(), low, count=1))
    return " ".join(out)


def _bigrams(text: str) -> frozenset:
    return frozenset(text[i:i + 2] for i in range(len(text) - 1))


@dataclass
class _Form:
    text: str
    via: str
    alias: Optional[str] = None
    bigrams: frozenset = frozenset()


@dataclass
class _Prepared:
    symbol: str
    name: Optional[str]
    tier: int
    priority: int
    ticker_compact: str
    forms: List[_Form]
    ticker_bigrams: frozenset = frozenset()
    haystack: str = ""       # every normalised form and the ticker, for one C-speed substring pre-check


@dataclass
class PreparedIndex:
    items: List[_Prepared]


def _push_forms(out: List[_Form], raw: str, via: str, alias: Optional[str] = None) -> None:
    full = normalize(raw)
    if not full:
        return
    out.append(_Form(full, via, alias, _bigrams(full)))
    stripped = strip_noise(full)
    if stripped != full:
        out.append(_Form(stripped, via, alias, _bigrams(stripped)))


def build_index(items: Iterable[Sequence[Any]]) -> PreparedIndex:
    prepared: List[_Prepared] = []
    for it in items:
        symbol, name, aliases, tier = it[0], it[1], it[2], it[3]
        priority = it[4] if len(it) > 4 and isinstance(it[4], int) else 0
        forms: List[_Form] = []
        if name:
            _push_forms(forms, name, "name")
        for a in aliases or []:
            _push_forms(forms, a, "alias", a)
        compact = normalize(symbol).replace(" ", "")
        prepared.append(_Prepared(symbol, name, int(tier), priority, compact, forms, _bigrams(compact),
                                  "\x00".join([f.text for f in forms] + [compact])))
    return PreparedIndex(prepared)


def parse_aliases(text: Optional[str]) -> List[str]:
    """symbol_mapping.aliases is a JSON array as text; anything malformed means no aliases."""
    if not text:
        return []
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return []
    return [a for a in value if isinstance(a, str)] if isinstance(value, list) else []


def index_from_rows(rows: Iterable[Sequence[Any]], priorities: Optional[Dict[str, int]] = None) -> PreparedIndex:
    """rows: (symbol, company_name, aliases_text, news_tier), as GET /stocks/search-index reads them."""
    priorities = priorities or {}
    return build_index((sym, name, parse_aliases(al), tier if tier is not None else 3, priorities.get(sym, 0))
                       for sym, name, al, tier in sorted(rows, key=lambda r: r[0]))


# ------------------------------------------------------------------ fuzzy: OSA with a budget
def osa_slice(a: str, b: str, b_start: int, b_len: int, budget: int) -> int:
    """OSA distance between `a` and b[b_start:b_start+b_len]; budget+1 as soon as it is known to exceed."""
    n, m = len(a), b_len
    if abs(n - m) > budget:
        return budget + 1
    if n == 0:
        return m if m <= budget else budget + 1
    if m == 0:
        return n if n <= budget else budget + 1
    prev2 = [0] * (m + 1)
    prev = list(range(m + 1))
    cur = [0] * (m + 1)
    for i in range(1, n + 1):
        cur[0] = i
        row_min = i
        ai = a[i - 1]
        a_prev = a[i - 2] if i > 1 else ""
        for j in range(1, m + 1):
            bj = b[b_start + j - 1]
            v = prev[j - 1] + (0 if ai == bj else 1)
            d = prev[j] + 1
            if d < v:
                v = d
            ins = cur[j - 1] + 1
            if ins < v:
                v = ins
            if j > 1 and ai == b[b_start + j - 2] and a_prev == bj:
                tr = prev2[j - 2] + 1
                if tr < v:
                    v = tr
            cur[j] = v
            if v < row_min:
                row_min = v
        if row_min > budget:
            return budget + 1
        prev2, prev, cur = prev, cur, prev2
    return prev[m] if prev[m] <= budget else budget + 1


def osa_distance(a: str, b: str, budget: int) -> int:
    return osa_slice(a, b, 0, len(b), budget)


INF = 10 ** 9


def _fuzzy_against(q: str, c: str, k: int, word_starts: bool) -> int:
    best = INF
    q_len = len(q)
    start = 0
    while start < len(c):
        avail = len(c) - start
        for L in (q_len - 1, q_len, q_len + 1):
            if L < 1 or L > avail:
                continue
            d = osa_slice(q, c, start, L, min(k, k if best == INF else best - 1))
            if d <= k and d < best:
                best = d
        if best == 0 or not word_starts:
            break
        sp = c.find(" ", start)
        if sp == -1:
            break
        start = sp + 1
    return best


def _word_start_match(form: str, q: str) -> bool:
    frm = 0
    while True:
        sp = form.find(" ", frm)
        if sp == -1:
            return False
        frm = sp + 1
        if form.startswith(q, frm):
            return True


def _one_edit(a: str, b: str) -> bool:
    """True when a and b differ by exactly one inserted, deleted or changed letter."""
    if abs(len(a) - len(b)) > 1 or a == b:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    s_, l_ = (a, b) if len(a) < len(b) else (b, a)
    for i in range(len(l_)):
        if l_[:i] + l_[i + 1:] == s_:
            return True
    return False


@dataclass
class Match:
    symbol: str
    name: Optional[str]
    tier: int
    priority: int
    match_tier: int
    distance: int
    matched_via: str
    alias: Optional[str] = None
    exact: bool = False      # ticker, name or alias equals the query (decision layer only)


@dataclass
class _Scored:
    item: _Prepared
    match_tier: int
    distance: int
    length: int
    via: str
    alias: Optional[str]
    exact: bool


def _lexical(item: _Prepared, q_forms: List[str], compact_q: str, q_len: int) -> Optional[_Scored]:
    state = {"tier": 99, "len": 0, "via": "ticker", "alias": None}
    exact = False

    def consider(tier: int, length: int, via: str, alias: Optional[str] = None) -> None:
        if tier < state["tier"]:
            state.update(tier=tier, len=length, via=via, alias=alias)
        elif tier == state["tier"] and length < state["len"]:
            state["len"] = length

    tk = item.ticker_compact
    if tk == compact_q:
        consider(1, len(tk), "ticker")
        exact = True
    elif tk.startswith(compact_q):
        consider(2, len(tk), "ticker")

    if state["tier"] > 1:
        for f in item.forms:
            for q in q_forms:
                tier = 99
                if f.text == q:
                    tier = 3
                    exact = True
                elif q_len >= 2 and f.text.startswith(q):
                    tier = 4
                elif q_len >= 2 and _word_start_match(f.text, q):
                    tier = 5
                elif q_len >= 3 and q in f.text:
                    tier = 6
                if tier < state["tier"] or (tier == state["tier"] and len(f.text) < state["len"]):
                    consider(tier, len(f.text), f.via, f.alias)
        if state["tier"] > 6 and q_len >= 3 and len(compact_q) >= 3 and compact_q in tk:
            consider(6, len(tk), "ticker")
    if state["tier"] == 99:
        return None
    return _Scored(item, state["tier"], 0, state["len"], state["via"], state["alias"], exact)


def _could_match(q: str, q_big: frozenset, target_big: frozenset, k: int) -> bool:
    """Cheap necessary condition for an edit distance of at most k: one edit (a transposition included)
    destroys at most three of the query's bigrams, so enough of them must survive in the target."""
    need = len(q) - 1 - 3 * k
    return need <= 0 or len(q_big & target_big) >= need


def _fuzzy(item: _Prepared, q_forms: List[str], compact_q: str, k: int, q_bigs: Dict[str, frozenset]) -> Optional[_Scored]:
    best = INF
    best_len = 0
    via, alias = "ticker", None
    if _could_match(compact_q, q_bigs[compact_q], item.ticker_bigrams, k):
        d0 = _fuzzy_against(compact_q, item.ticker_compact, k, False)
        if d0 < best:
            best, best_len = d0, len(item.ticker_compact)
    for f in item.forms:
        for q in q_forms:
            if not _could_match(q, q_bigs[q], f.bigrams, k):
                continue
            d = _fuzzy_against(q, f.text, k, True)
            if d < best or (d == best and d != INF and len(f.text) < best_len):
                if d < best:
                    via, alias = f.via, f.alias
                best, best_len = d, len(f.text)
    if best == INF:
        return None
    return _Scored(item, 7, best, best_len, via, alias, False)


def _sort_key(s: _Scored):
    return (s.match_tier, s.distance, -s.item.priority, s.item.tier, s.length, s.item.symbol)


def search(index: PreparedIndex, query: str, fuzzy_when_exact: bool = True, max_typos: Optional[int] = None) -> List[Match]:
    """Spec rules 11-19; pure and deterministic; at most MAX_RESULTS matches. The chat passes
    fuzzy_when_exact=False: once an exact ticker/name/alias hit exists, typo candidates cannot change
    the clear-or-choices decision, so the costly fuzzy pass is skipped."""
    q = normalize(query)
    if not q:
        return []
    q_len = len(q)
    compact_q = q.replace(" ", "")
    q_stripped = strip_noise(q)
    q_forms = [q, q_stripped] if q_stripped != q else [q]
    scored: List[_Scored] = []
    lexical_hit = set()
    max_tier = 6 if q_len >= 3 else (5 if q_len == 2 else 2)
    for item in index.items:
        hay = item.haystack
        if compact_q not in hay and not any(q in hay for q in q_forms):
            continue   # every lexical tier needs the query as a substring of a form or of the ticker
        m = _lexical(item, q_forms, compact_q, q_len)
        if m and m.match_tier <= max_tier:
            scored.append(m)
            lexical_hit.add(id(item))
    if len(scored) < MAX_RESULTS and q_len >= 4 and max_typos != 0 and (fuzzy_when_exact or not any(m.exact for m in scored)):
        k = 1 if q_len <= 5 else 2
        if max_typos is not None:
            k = min(k, max_typos)
        q_bigs = {t: _bigrams(t) for t in set(q_forms) | {compact_q}}
        for item in index.items:
            if id(item) in lexical_hit:
                continue
            m = _fuzzy(item, q_forms, compact_q, k, q_bigs)
            if m:
                scored.append(m)
    scored.sort(key=_sort_key)
    # An exact ticker / name / alias hit is never cut by the result limit (owner 2026-12-23: "VI" is Vodafone Idea's exact alias, but a
    # dozen tickers starting with VI filled the list first, so the chat offered Vedanta Iron and Steel and others instead).
    exact_hits = [s_ for s_ in scored if s_.exact]
    if exact_hits and not all(s_ in scored[:MAX_RESULTS] for s_ in exact_hits):
        scored = exact_hits + [s_ for s_ in scored if not s_.exact]
    return [Match(s.item.symbol, s.item.name, s.item.tier, s.item.priority, s.match_tier, s.distance, s.via,
                  s.alias if s.via == "alias" else None, s.exact) for s in scored[:MAX_RESULTS]]


# ====================================================================== decision layer
@dataclass
class Mention:
    phrase: str
    kind: str                       # "clear" | "choices" | "confirm" | "none"
    chosen: Optional[Match] = None
    candidates: List[Match] = field(default_factory=list)
    assumed: bool = False           # the answer says "assuming you mean X"
    confidence: str = ""            # "exact" | "near" (auto-resolves) | "confirm" (a typo too loose to use silently: ask "Do you mean ...?")


def classify(matches: List[Match]) -> Mention:
    """One clear match, a short choice list, or none (ask-ai-chatbot.md rule 15)."""
    if not matches:
        return Mention("", "none")
    exact = [m for m in matches if m.exact]
    if len(exact) == 1:
        m = exact[0]
        return Mention("", "clear", m, [m], assumed=m.match_tier != 1)
    if len(exact) > 1:
        return Mention("", "choices", None, exact[:MAX_CHOICES])
    top = matches[0]
    if top.match_tier == 7:
        ties = [m for m in matches if m.match_tier == 7 and m.distance == top.distance]
        # A typo that fits several names equally is settled by the matcher's own popularity order
        # (curated priority, then news tier) only when the first is strictly ahead of the second.
        if len(ties) == 1 or (-ties[0].priority, ties[0].tier) < (-ties[1].priority, ties[1].tier):
            return Mention("", "clear", top, [top], assumed=True)
        return Mention("", "choices", None, ties[:MAX_CHOICES])
    same = [m for m in matches if m.match_tier == top.match_tier]
    if len(same) == 1:
        return Mention("", "clear", top, [top], assumed=True)
    return Mention("", "choices", None, same[:MAX_CHOICES])


STOPWORDS = set("""
a about above after again all also am an and any are as at be been being below between both but by can could did do does doing
down during each else even ever few for from further get give gives got had has have having he her here hers him his how i if
in into is it its itself just let like look me more most much must my myself no nor not now of off on once one only or other
our ours out over own please same she should so some such tell than that the their them then there these they this those
through to too under until up us very want was we were what when where which while who whom why will with would you your
yours yes
price prices quote value stock stocks share shares company companies news market markets nifty sensex sector sectors score scores
technical safety sentiment overall indicator indicators rsi cci macd crossover trend pattern patterns compare comparison versus vs
portfolio holding holdings portfolios trade trades review today tomorrow week weeks month months year years day days term long
short medium horizon term hold held good bad strong weak best top worst latest recent current currently right wrong high low
buy buying sell selling invest investing avoid analysis analyse analyze overview explain meaning mean means define what's whats
fundamentals fundamental filings filing tweets twitter happening going doing think thoughts opinion say view looks look looking
hello hi hey thanks thank bro sir please kindly info information details detail update updates data
""".split())


def _tokens(message: str) -> List[str]:
    return re.findall(r"[A-Za-z0-9&][A-Za-z0-9&'\-]*", message)


# F6 (QA round 3): capitals are a ticker signal only when they stand out and the word is short. A plain word typed in capitals counts as
# a ticker only when it is at most TYPED_PLAIN_MAX_LETTERS long ("AMBER", "OIL", "APEX"); "ECONOMY" or "GLOBAL" in capitals is shouting or
# emphasis, not a ticker. A message written entirely in capitals carries no ticker signal for plain words at all. A word that is not a
# plain word needs no such help: an exact ticker/name/alias hit is enough.
TYPED_PLAIN_MAX_LETTERS = 5


def is_shouting(message: str) -> bool:
    """True when every word of three or more letters is in capitals (capitals then say nothing about tickers)."""
    words = [w for w in re.findall(r"[A-Za-z]+", message) if len(w) >= 3]
    return bool(words) and all(w.isupper() for w in words)


def typed_plain_ticker(phrase: str, message: str = "") -> bool:
    """A plain English word that may still be a ticker typed in capitals: short, in capitals, and capitals stand out in the message."""
    return (phrase.isupper() and 2 <= len(phrase) <= TYPED_PLAIN_MAX_LETTERS and (not message or not is_shouting(message)))


class EntityResolver:
    """Resolves stock mentions in free text over a prepared symbol_mapping index."""

    def __init__(self, index: PreparedIndex):
        self.index = index
        self._by_symbol = {i.symbol: i for i in index.items}

    def knows(self, symbol: str) -> bool:
        return symbol in self._by_symbol

    def name_of(self, symbol: str) -> Optional[str]:
        item = self._by_symbol.get(symbol)
        return item.name if item else None

    def display(self, symbol: str) -> str:
        name = self.name_of(symbol)
        return display_name(name) if name else symbol

    def _first_letter_ok(self, q: str, symbol: str) -> bool:
        """A typo rarely changes the first letter: the query's first letter must start the ticker or a word of the name or an alias."""
        item = self._by_symbol.get(symbol)
        if item is None or not q:
            return False
        if item.ticker_compact[:1] == q[0]:
            return True
        return any(w[:1] == q[0] for f in item.forms for w in f.text.split(" "))

    def resolve_phrase(self, phrase: str, scan: bool = False) -> Mention:
        """Confidence tiers (owner, 2026-12-20, D12): an exact ticker, name or alias, a lexical match, or a NEAR-exact typo (one edit,
        at least seven letters, the same first letter, not an ordinary word, e.g. "relaince") resolves by itself. Any looser typo becomes
        kind "confirm": the agent asks "Do you mean <Company>?" and never runs on it silently."""
        # The free scan only ever uses a near-exact typo (one edit, seven letters or more), so it searches no further than that.
        max_typos = (1 if len(normalize(phrase).replace(" ", "")) >= 7 else 0) if scan else None
        matches = search(self.index, phrase, fuzzy_when_exact=False, max_typos=max_typos)
        mention = classify(matches)
        mention.phrase = phrase
        q = normalize(phrase).replace(" ", "")
        fuzzy_only = bool(matches) and all(m.match_tier == 7 for m in matches[:1])
        if mention.kind == "clear" and mention.chosen:
            m = mention.chosen
            if not fuzzy_only:
                mention.confidence = "exact" if m.exact else "near"
            elif m.distance <= 1 and len(q) >= 7 and not is_plain_word(phrase) and self._first_letter_ok(q, m.symbol):
                mention.confidence = "near"
            else:
                mention.kind = "confirm"
                mention.confidence = "confirm"
        elif mention.kind == "choices" and fuzzy_only:
            mention.kind = "confirm"
            mention.confidence = "confirm"
        if mention.kind == "clear" and mention.confidence == "near" and not fuzzy_only and not mention.chosen.exact and self._plain_phrase(phrase):
            # F7: an ordinary word that only sits inside a longer ticker or name ("bond" in EUROBOND, "trace" in ULTRACEMCO) is never taken silently,
            # even when the router lists it as a mention: the user is asked "Do you mean ...?".
            mention.kind = "confirm"
            mention.confidence = "confirm"
        # A short typed word one letter away from a short ticker with the same first letter ("half" for HAL) is offered first, before
        # funds that only contain the word ("QGOLDHALF"). Never taken silently: it stays a "Do you mean ...?" (owner 2026-12-23).
        if mention.kind in ("confirm", "none") and " " not in phrase.strip() and 3 <= len(q) <= 6:
            near = [it for it in self.index.items if 2 <= len(it.ticker_compact) <= 6 and it.ticker_compact[0] == q[0]
                    and it.ticker_compact != q and _one_edit(it.ticker_compact, q)]
            if near:
                near.sort(key=lambda it: (-it.priority, it.tier, it.ticker_compact))
                cands = [Match(it.symbol, it.name, it.tier, it.priority, 7, 1, "ticker") for it in near[:3]]
                mention.kind, mention.confidence, mention.assumed = "confirm", "confirm", True
                mention.candidates = cands
                mention.chosen = cands[0]
                return mention
        if mention.kind == "confirm":
            top = matches[0]
            if top.match_tier == 7:
                close = [x for x in matches if x.match_tier == 7 and x.distance <= top.distance + 1]
            else:
                close = [x for x in matches if x.match_tier == top.match_tier]
            mention.candidates = close[:3] or [top]
            mention.chosen = mention.candidates[0]
            mention.assumed = True
        return mention

    @staticmethod
    def _plain_phrase(phrase: str) -> bool:
        words = [w for w in re.findall(r"[A-Za-z]+", phrase)]
        return bool(words) and all(is_plain_word(w) for w in words) and not all(typed_plain_ticker(w) for w in words)

    def resolve_phrase_symbol(self, phrase: str) -> Optional[str]:
        """The one symbol a phrase clearly names, or None (no match or a tie). Used for the watchlist, where a guess is not allowed."""
        m = self.resolve_phrase(phrase)
        return m.chosen.symbol if m.kind == "clear" and m.chosen else None

    def scan_message(self, message: str) -> List[Mention]:
        """Pre-match (node 3b): find stock mentions in a message without any model. Longest phrases first, tokens used once.
        Strict (D12): a plain English or Hinglish word, a number, or a number-and-word phrase never becomes a stock (not by prefix,
        not by typo); a single word needs an exact ticker/name/alias hit (a plain word only when written in capitals) or a
        near-exact typo; a phrase needs an exact hit, a name prefix or a near-exact typo; loose typos are never taken from the scan."""
        toks = _tokens(message)
        used = [False] * len(toks)
        found: List[Tuple[int, Mention]] = []
        for n in (4, 3, 2, 1):
            for i in range(0, len(toks) - n + 1):
                if any(used[i:i + n]):
                    continue
                words = toks[i:i + n]
                if all(w.lower() in STOPWORDS for w in words) or (n > 1 and (words[0].lower() in STOPWORDS or words[-1].lower() in STOPWORDS)):
                    continue
                phrase = " ".join(words)
                if n == 1 and (len(phrase) < 2 or phrase.lower() in STOPWORDS):
                    continue
                if n == 1 and (phrase.isdigit() or (is_plain_word(phrase) and not typed_plain_ticker(phrase, message))):
                    continue                    # a number or an ordinary word is not a company name
                mention = self.resolve_phrase(phrase, scan=True)
                if mention.kind in ("none", "confirm"):
                    continue
                if not self._scan_ok(words, mention):
                    continue
                for k in range(i, i + n):
                    used[k] = True
                found.append((i, mention))
        found.sort(key=lambda p: p[0])
        return [m for _, m in found]

    def lookup_words(self, message: str, max_phrases: int = 4, per_phrase: int = 2) -> List[Tuple[str, List[Match]]]:
        """What the app's stock search would show for the user's words (owner 2026-12-25: "PW" finds Physicswallah in stock search, so the
        chat must see it too). Lenient on purpose: prefixes, aliases and typos are all listed, and the router MODEL decides whether the
        user meant one. Nothing here becomes a stock by itself. Longest phrases first, each word used once, numbers and filler skipped."""
        toks = _tokens(message)
        used = [False] * len(toks)
        out: List[Tuple[int, str, List[Match]]] = []
        for n in (3, 2, 1):
            for i in range(0, len(toks) - n + 1):
                if any(used[i:i + n]) or len(out) >= max_phrases * 3:
                    continue
                words = toks[i:i + n]
                low = [w.lower() for w in words]
                if any(w in STOPWORDS for w in (low[0], low[-1])) or all(w.isdigit() for w in words):
                    continue
                phrase = " ".join(words)
                if len(phrase.replace(" ", "")) < 2:
                    continue
                everyday = all(is_plain_word(w) for w in words)
                m = self.resolve_phrase(phrase)
                if m.kind == "none":
                    continue
                pool = ([m.chosen] if m.kind == "clear" and m.chosen else []) or m.candidates
                pool = [c for c in pool if c][:per_phrase]
                if not pool:
                    continue
                if everyday and not any(c.exact for c in pool):
                    continue                     # "fall" -> GALLANTT, "another" -> MOTHERSON: look-alikes of everyday words mislead the model
                if n > 1 and m.kind != "clear" and not any(c.exact or c.match_tier <= 4 for c in pool):
                    continue                     # a phrase counts when it matches as a phrase ("lumex tech" -> LUMAXTECH), not as loose pieces
                if everyday:
                    pool = [c for c in pool if c.exact]
                    phrase = phrase + " (also an everyday word)"
                for k in range(i, i + n):
                    used[k] = True
                out.append((i, phrase, pool))
        out.sort(key=lambda p: p[0])
        return [(p, c) for _, p, c in out[:max_phrases]]

    @staticmethod
    def describe_lookup(found: List[Tuple[str, List[Match]]]) -> str:
        parts = []
        for phrase, pool in found:
            how = lambda c: "exact" if c.exact else ("close spelling" if c.match_tier == 7 else "starts like it")  # noqa: E731
            opts = " or ".join(f"{display_name(c.name) if c.name else c.symbol} ({c.symbol}, {how(c)})" for c in pool)
            mark = " (also an everyday word)"
            word, note = (phrase[:-len(mark)], mark) if phrase.endswith(mark) else (phrase, "")
            parts.append(f'"{word}"{note} could be {opts}')
        return "; ".join(parts)

    @staticmethod
    def _scan_ok(words: Sequence[str], mention: Mention) -> bool:
        pool = [mention.chosen] if mention.chosen else mention.candidates
        exact = any(m.exact for m in pool)
        if len(words) == 1:
            # A near match must be a typo of the name (one edit, seven letters or more), never a word that merely sits inside a longer
            # ticker or name ("bond" in EUROBOND, "trace" in ULTRACEMCO).
            typo = mention.kind == "clear" and mention.confidence == "near" and bool(mention.chosen) and mention.chosen.match_tier == 7
            return exact or typo
        if any(w.isdigit() for w in words) and not exact:
            return False                       # never across a number and a word ("next 30", "6 mahine")
        if all(is_plain_word(w) for w in words) and not all(typed_plain_ticker(w) for w in words):
            return False                       # "small cap", "mid cap": ordinary words are a ticker only when written in capitals
        return exact or any(m.match_tier <= 4 for m in pool) or (mention.kind == "clear" and mention.confidence == "near")
