/**
 * Stock search matcher -- pure, deterministic, synchronous, dependency-free.
 * Implements spec/capabilities/stock-search.md rules 11-19. No React Native imports,
 * so it runs under plain Node (see matcher.test.ts).
 *
 * Usage: const idx = buildIndex(items); const matches = search(idx, 'zomato');
 */

/**
 * [symbol, company_name | null, aliases, news_tier (1 = Nifty 100 ... 3 = rest), priority?]
 * priority is optional (older 4-element tuples = 0); higher wins ties within a match tier.
 */
export type IndexItem = [string, string | null, string[], number] | [string, string | null, string[], number, number];

export type MatchedVia = 'ticker' | 'name' | 'alias';

export interface Match {
  symbol: string;
  /** Company name exactly as stored (full legal name, noise words kept). */
  name: string | null;
  /** symbol_mapping.news_tier, used as a popularity proxy. */
  tier: number;
  /** Curated priority (default 0); beats news tier within the same match tier. */
  priority: number;
  /** Matching tier 1..7 (spec rule 14). */
  matchTier: number;
  /** Edit distance; 0 for tiers 1-6. */
  distance: number;
  matchedVia: MatchedVia;
  /** The original alias string, when matchedVia === 'alias'. */
  alias?: string;
}

export const MAX_RESULTS = 10;

const NOISE_WORDS = new Set([
  'limited', 'ltd', 'industries', 'industry', 'corporation', 'corp',
  'company', 'co', 'inc', 'pvt', 'private',
]);

/** Spec rule 12. */
export function normalize(input: string): string {
  return input
    .normalize('NFKD')
    .replace(/[̀-ͯ]/g, '')
    .toLowerCase()
    .replace(/ & /g, ' and ')
    .replace(/&/g, '')
    .replace(/[^a-z0-9]+/g, ' ')
    .trim();
}

/** Spec rule 13: drop the trailing run of noise words, never to empty. Returns the input if nothing to strip. */
export function stripNoise(normalized: string): string {
  const words = normalized.split(' ');
  let end = words.length;
  while (end > 1 && NOISE_WORDS.has(words[end - 1])) end--;
  return end === words.length ? normalized : words.slice(0, end).join(' ');
}

/** Display title-casing (spec/ui.md): each word title-cased, vowel-less words (HDFC, NTPC) stay upper case. */
export function displayName(name: string): string {
  return name
    .trim()
    .split(/\s+/)
    .map((word) => {
      if (!/[aeiou]/i.test(word)) return word.toUpperCase();
      return word.toLowerCase().replace(/[a-z]/, (c) => c.toUpperCase());
    })
    .join(' ');
}

// ---------------------------------------------------------------------------
// Prepared index
// ---------------------------------------------------------------------------

interface Form {
  text: string; // normalized (full or stripped)
  via: 'name' | 'alias';
  alias?: string;
}

interface PreparedItem {
  symbol: string;
  name: string | null;
  tier: number;
  priority: number;
  tickerCompact: string; // normalized ticker, spaces removed
  forms: Form[]; // name forms first, then alias forms
}

export interface PreparedIndex {
  items: PreparedItem[];
}

function pushForms(out: Form[], raw: string, via: 'name' | 'alias', alias?: string): void {
  const full = normalize(raw);
  if (!full) return;
  out.push({ text: full, via, alias });
  const stripped = stripNoise(full);
  if (stripped !== full) out.push({ text: stripped, via, alias });
}

export function buildIndex(items: IndexItem[]): PreparedIndex {
  const prepared: PreparedItem[] = items.map(([symbol, name, aliases, tier, priority]) => {
    const forms: Form[] = [];
    if (name) pushForms(forms, name, 'name');
    for (const a of aliases ?? []) pushForms(forms, a, 'alias', a);
    return {
      symbol,
      name,
      tier,
      priority: Number.isFinite(priority) ? (priority as number) : 0,
      tickerCompact: normalize(symbol).replace(/ /g, ''),
      forms,
    };
  });
  return { items: prepared };
}

const preparedCache = new WeakMap<IndexItem[], PreparedIndex>();

// ---------------------------------------------------------------------------
// Fuzzy: optimal string alignment with a budget and early termination
// ---------------------------------------------------------------------------

// Reused DP rows (the matcher is synchronous and single-threaded, so sharing is safe).
const BUF = 64;
let rowA = new Int32Array(BUF);
let rowB = new Int32Array(BUF);
let rowC = new Int32Array(BUF);

/**
 * OSA distance (insert, delete, substitute, adjacent transposition each cost 1) between `a` and
 * `b.slice(bStart, bStart + bLen)`. Returns budget + 1 as soon as the distance is known to exceed
 * `budget`; otherwise the exact distance.
 */
function osaSlice(a: string, b: string, bStart: number, bLen: number, budget: number): number {
  const n = a.length;
  const m = bLen;
  if (Math.abs(n - m) > budget) return budget + 1;
  if (n === 0) return m <= budget ? m : budget + 1;
  if (m === 0) return n <= budget ? n : budget + 1;
  if (m + 1 > rowA.length) {
    rowA = new Int32Array(m + 1);
    rowB = new Int32Array(m + 1);
    rowC = new Int32Array(m + 1);
  }
  let prev2 = rowA;
  let prev = rowB;
  let cur = rowC;
  for (let j = 0; j <= m; j++) prev[j] = j;

  for (let i = 1; i <= n; i++) {
    cur[0] = i;
    let rowMin = i;
    const ai = a.charCodeAt(i - 1);
    const aPrev = i > 1 ? a.charCodeAt(i - 2) : -1;
    for (let j = 1; j <= m; j++) {
      const bj = b.charCodeAt(bStart + j - 1);
      let v = prev[j - 1] + (ai === bj ? 0 : 1);
      const del = prev[j] + 1;
      if (del < v) v = del;
      const ins = cur[j - 1] + 1;
      if (ins < v) v = ins;
      if (j > 1 && ai === b.charCodeAt(bStart + j - 2) && aPrev === bj) {
        const tr = prev2[j - 2] + 1;
        if (tr < v) v = tr;
      }
      cur[j] = v;
      if (v < rowMin) rowMin = v;
    }
    if (rowMin > budget) return budget + 1;
    const t = prev2;
    prev2 = prev;
    prev = cur;
    cur = t;
  }
  return prev[m] <= budget ? prev[m] : budget + 1;
}

export function osaDistance(a: string, b: string, budget: number): number {
  return osaSlice(a, b, 0, b.length, budget);
}

/** Best fuzzy distance of query `q` against candidate `c` over its word-start suffixes (spec rule 16), or Infinity. */
function fuzzyAgainst(q: string, c: string, k: number, wordStarts: boolean): number {
  let best = Infinity;
  const qLen = q.length;
  let start = 0;
  while (start < c.length) {
    const avail = c.length - start;
    for (let L = qLen - 1; L <= qLen + 1; L++) {
      if (L < 1 || L > avail) continue;
      const d = osaSlice(q, c, start, L, Math.min(k, best === Infinity ? k : best - 1));
      if (d <= k && d < best) best = d;
    }
    if (best === 0 || !wordStarts) break;
    const sp = c.indexOf(' ', start);
    if (sp === -1) break;
    start = sp + 1;
  }
  return best;
}

// ---------------------------------------------------------------------------
// Tiered match
// ---------------------------------------------------------------------------

function wordStartMatch(form: string, q: string): boolean {
  // word-start at index > 0 (index 0 is the prefix tier)
  let from = 0;
  for (;;) {
    const sp = form.indexOf(' ', from);
    if (sp === -1) return false;
    from = sp + 1;
    if (form.startsWith(q, from)) return true;
  }
}

interface Scored {
  item: PreparedItem;
  matchTier: number;
  distance: number;
  len: number; // length of the matched string (rule 17c)
  via: MatchedVia;
  alias?: string;
}

function lexicalMatch(item: PreparedItem, qForms: string[], compactQ: string, qLen: number): Scored | null {
  let bestTier = 99;
  let bestLen = 0;
  let via: MatchedVia = 'ticker';
  let alias: string | undefined;

  const consider = (tier: number, len: number, v: MatchedVia, al?: string) => {
    if (tier < bestTier) {
      bestTier = tier;
      bestLen = len;
      via = v;
      alias = al;
    } else if (tier === bestTier && len < bestLen) {
      bestLen = len;
    }
  };

  const tk = item.tickerCompact;
  if (tk === compactQ) consider(1, tk.length, 'ticker');
  else if (tk.startsWith(compactQ)) consider(2, tk.length, 'ticker');

  if (bestTier > 1) {
    for (const f of item.forms) {
      for (const q of qForms) {
        let tier = 99;
        if (f.text === q) tier = 3;
        else if (qLen >= 2 && f.text.startsWith(q)) tier = 4;
        else if (qLen >= 2 && wordStartMatch(f.text, q)) tier = 5;
        else if (qLen >= 3 && f.text.includes(q)) tier = 6;
        if (tier < bestTier || (tier === bestTier && f.text.length < bestLen)) {
          consider(tier, f.text.length, f.via, f.alias);
        }
      }
    }
    if (bestTier > 6 && qLen >= 3 && compactQ.length >= 3 && tk.includes(compactQ)) {
      consider(6, tk.length, 'ticker');
    }
  }

  if (bestTier === 99) return null;
  return { item, matchTier: bestTier, distance: 0, len: bestLen, via, alias };
}

function fuzzyMatch(item: PreparedItem, qForms: string[], compactQ: string, k: number): Scored | null {
  let best = Infinity;
  let bestLen = 0;
  let via: MatchedVia = 'ticker';
  let alias: string | undefined;

  const d0 = fuzzyAgainst(compactQ, item.tickerCompact, k, false);
  if (d0 < best) {
    best = d0;
    bestLen = item.tickerCompact.length;
  }
  for (const f of item.forms) {
    for (const q of qForms) {
      const d = fuzzyAgainst(q, f.text, k, true);
      if (d < best || (d === best && d !== Infinity && f.text.length < bestLen)) {
        if (d < best) {
          via = f.via;
          alias = f.alias;
        }
        best = d;
        bestLen = f.text.length;
      }
    }
  }
  if (best === Infinity) return null;
  return { item, matchTier: 7, distance: best, len: bestLen, via, alias };
}

function compare(a: Scored, b: Scored): number {
  if (a.matchTier !== b.matchTier) return a.matchTier - b.matchTier;
  if (a.distance !== b.distance) return a.distance - b.distance;
  if (a.item.priority !== b.item.priority) return b.item.priority - a.item.priority;
  if (a.item.tier !== b.item.tier) return a.item.tier - b.item.tier;
  if (a.len !== b.len) return a.len - b.len;
  return a.item.symbol < b.item.symbol ? -1 : a.item.symbol > b.item.symbol ? 1 : 0;
}

/**
 * Spec rules 11-19. Pure and deterministic. Accepts a prepared index (preferred) or raw items
 * (prepared once per array instance and cached). Returns at most MAX_RESULTS matches.
 */
export function search(index: PreparedIndex | IndexItem[], query: string): Match[] {
  let prepared: PreparedIndex;
  if (Array.isArray(index)) {
    let p = preparedCache.get(index);
    if (!p) {
      p = buildIndex(index);
      preparedCache.set(index, p);
    }
    prepared = p;
  } else {
    prepared = index;
  }

  const q = normalize(query);
  if (!q) return [];
  const qLen = q.length;
  const compactQ = q.replace(/ /g, '');
  const qStripped = stripNoise(q);
  const qForms = qStripped !== q ? [q, qStripped] : [q];

  const scored: Scored[] = [];
  const lexicalHit = new Set<PreparedItem>();
  const maxTier = qLen >= 3 ? 6 : qLen === 2 ? 5 : 2;

  for (const item of prepared.items) {
    const m = lexicalMatch(item, qForms, compactQ, qLen);
    if (m && m.matchTier <= maxTier) {
      scored.push(m);
      lexicalHit.add(item);
    }
  }

  if (scored.length < MAX_RESULTS && qLen >= 4) {
    const k = qLen <= 5 ? 1 : 2;
    for (const item of prepared.items) {
      if (lexicalHit.has(item)) continue;
      const m = fuzzyMatch(item, qForms, compactQ, k);
      if (m) scored.push(m);
    }
  }

  scored.sort(compare);
  return scored.slice(0, MAX_RESULTS).map((s) => ({
    symbol: s.item.symbol,
    name: s.item.name,
    tier: s.item.tier,
    priority: s.item.priority,
    matchTier: s.matchTier,
    distance: s.distance,
    matchedVia: s.via,
    ...(s.via === 'alias' ? { alias: s.alias } : {}),
  }));
}
