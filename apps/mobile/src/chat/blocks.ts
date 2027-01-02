import { formatPrice } from '../format/money.ts';
// Pure logic for the Ask AI answer experience v3 (spec/api.md -> "Answer experience v3",
// spec/agent.md 15.3-15.5, spec/ui.md -> "Ask AI answer experience v3"). No React, no native imports,
// so it runs under plain Node in the chat tests. Everything here is defensive: the wire is untrusted,
// a malformed block or chip degrades to its plain-text fallback or is dropped, never a crash.
import type { Block, BlockStatus, Chip } from './types.ts';
import { getBand } from '../theme/score-band.ts';
import type { Band } from '../theme/score-band.ts';
import { formatAsOf } from './format.ts';

export const MAX_BLOCKS = 8; // spec/api.md: at most 8 per answer
export const MAX_CHIPS = 4; // CHAT_MAX_CHIPS

export const KNOWN_BLOCK_TYPES = [
  'score_strip', 'driver_list', 'price_card', 'ranked_list', 'compare_grid', 'holdings_list',
  'trade_card', 'news_list', 'fact_list',
] as const;
export type KnownBlockType = (typeof KNOWN_BLOCK_TYPES)[number];
export const isKnownBlockType = (t: string): t is KnownBlockType => (KNOWN_BLOCK_TYPES as readonly string[]).includes(t);

const isObj = (v: unknown): v is Record<string, any> => v !== null && typeof v === 'object' && !Array.isArray(v);
const str = (v: unknown): string => (typeof v === 'string' ? v : '');
const STATUSES: BlockStatus[] = ['fresh', 'stale', 'under_review', 'missing'];

/** One wire block -> a safe Block, or null when it has no usable id or type. */
export function normalizeBlock(raw: unknown): Block | null {
  if (!isObj(raw)) return null;
  const id = str(raw.id).trim();
  const type = str(raw.type).trim();
  if (!id || !type) return null;
  const status = STATUSES.includes(raw.status as BlockStatus) ? (raw.status as BlockStatus) : 'fresh';
  return {
    id, type, v: typeof raw.v === 'number' ? raw.v : 1,
    title: str(raw.title), caption: str(raw.caption),
    as_of: typeof raw.as_of === 'string' && raw.as_of ? raw.as_of : null,
    status, data: isObj(raw.data) ? raw.data : {},
    text: str(raw.text), a11y: str(raw.a11y),
  };
}

/** The `blocks` event list: not-an-array -> [], bad entries dropped, de-duplicated by id, capped. */
export function normalizeBlocks(raw: unknown): Block[] {
  if (!Array.isArray(raw)) return [];
  const seen = new Set<string>();
  const out: Block[] = [];
  for (const r of raw) {
    const b = normalizeBlock(r);
    if (!b || seen.has(b.id)) continue;
    seen.add(b.id);
    out.push(b);
    if (out.length >= MAX_BLOCKS) break;
  }
  return out;
}

const arr = (v: unknown, min = 1) => Array.isArray(v) && v.length >= min;

/** True when `data` has the minimum shape the visual component needs (spec/agent.md 15.3). */
export function validateBlockData(type: string, data: Record<string, any>): boolean {
  switch (type) {
    case 'score_strip': return arr(data.periods) && data.periods.every((p: unknown) => isObj(p) && typeof p.period === 'string');
    case 'driver_list': return arr(data.rows) && data.rows.every((r: unknown) => isObj(r) && typeof r.label === 'string');
    case 'price_card': return (typeof data.price === 'number' && Number.isFinite(data.price)) && (typeof data.symbol === 'string' || typeof data.name === 'string');
    case 'ranked_list': return arr(data.periods) && data.periods.every((p: unknown) => isObj(p) && typeof p.period === 'string' && Array.isArray(p.rows));
    case 'compare_grid': return arr(data.stocks, 2) && arr(data.rows) && data.rows.every((r: unknown) => isObj(r) && Array.isArray(r.cells));
    case 'holdings_list': return arr(data.rows) && data.rows.every((r: unknown) => isObj(r) && typeof r.symbol === 'string');
    case 'trade_card': return typeof data.symbol === 'string' && isObj(data.buy) && isObj(data.sell);
    case 'news_list': return arr(data.items) && data.items.every((i: unknown) => isObj(i) && typeof i.headline === 'string');
    case 'fact_list': return arr(data.rows) && data.rows.every((r: unknown) => isObj(r) && typeof r.label === 'string');
    default: return false;
  }
}

export type RenderMode = 'visual' | 'text' | 'missing';
/** missing -> "Not available"; known and well-formed -> visual; anything else -> the plain-text fallback. */
export function blockRenderMode(b: Block): RenderMode {
  if (b.status === 'missing') return 'missing';
  return isKnownBlockType(b.type) && validateBlockData(b.type, b.data) ? 'visual' : 'text';
}

/** The words for a block whose status is not fresh (Warning style plus text, never colour alone). */
export function statusWord(status: BlockStatus): string | null {
  if (status === 'under_review') return 'Under review';
  if (status === 'stale') return 'Older than usual';
  return null;
}

// ---- bands ------------------------------------------------------------------------------------
// The colour comes from the app's own getBand (Red < 40, Amber 40-65, Green > 65); the label travels with it.
export const BAND_LABELS: Record<Band, string> = { red: 'Weak', amber: 'Okayish', green: 'Strong' };
export const NO_SCORE_LABEL = 'No score yet';
export const BAND_COLOUR_NAMES: Record<Band, string> = { red: 'Red band', amber: 'Amber band', green: 'Green band' };
export interface BandView { band: Band | null; label: string }

/** `status` is the cell's or block's status; it only changes the words of a missing score, never its colour. */
export function bandView(score: unknown, status?: unknown): BandView {
  if (typeof score !== 'number' || !Number.isFinite(score)) {
    if (status === 'under_review') return { band: null, label: 'Under review' };
    if (status === 'missing' || status === 'not_available') return { band: null, label: 'Not available' };
    return { band: null, label: NO_SCORE_LABEL };
  }
  const band = getBand(score);
  return { band, label: BAND_LABELS[band] };
}

/** Scores to 1 decimal. A score of 0 is "0.0", never "no score". */
export function formatScore(score: unknown): string {
  if (typeof score !== 'number' || !Number.isFinite(score)) return NO_SCORE_LABEL;
  const t = (Math.round(score * 10) / 10).toFixed(1);
  return t === '-0.0' ? '0.0' : t;
}

/** "1,420.50" with Indian digit grouping, prefixed with the rupee sign. */
export function formatRupees(n: unknown): string {
  return formatPrice(n);   // the app-wide formatter (src/format/money.ts)
}

export function formatPercent(n: unknown): string {
  if (typeof n !== 'number' || !Number.isFinite(n)) return '';
  return `${Math.abs(Math.round(n * 10) / 10).toFixed(1)}%`;
}

export type Direction = 'up' | 'down' | 'flat';
export function directionOf(direction: unknown, change?: unknown): Direction | null {
  if (direction === 'up' || direction === 'down' || direction === 'flat') return direction;
  if (typeof change === 'number' && Number.isFinite(change)) return change > 0 ? 'up' : change < 0 ? 'down' : 'flat';
  return null;
}
/** "up 1.2%", "down 0.4%", "unchanged". The word is always present; the arrow glyph is decoration. */
export function changeWords(direction: unknown, pct: unknown): string | null {
  const d = directionOf(direction, pct);
  if (!d) return null;
  if (d === 'flat') return 'unchanged';
  const p = formatPercent(pct);
  return p ? `${d} ${p}` : d;
}

export const PERIOD_NAMES: Record<string, string> = { short: 'Short', medium: 'Medium', long: 'Long' };
export const periodName = (p: unknown): string => {
  const k = str(p).toLowerCase();
  return PERIOD_NAMES[k] ?? (k ? k.charAt(0).toUpperCase() + k.slice(1) : '');
};

export function influenceText(v: unknown): string {
  return v === 'Large' || v === 'Medium' || v === 'Small' ? `${v} influence` : '';
}

/** Where the bar fill starts and how wide it is, in percent of the track; the centre tick marks zero. */
export function barGeometry(bar: unknown): { left: number; width: number; centre: number } | null {
  if (!isObj(bar) || typeof bar.value !== 'number' || !Number.isFinite(bar.value)) return null;
  const min = typeof bar.min === 'number' ? bar.min : -100;
  const max = typeof bar.max === 'number' && bar.max > min ? bar.max : 100;
  const clamp = (x: number) => Math.min(max, Math.max(min, x));
  const pos = (x: number) => ((clamp(x) - min) / (max - min)) * 100;
  const centre = pos(0);
  const at = pos(bar.value);
  return { left: Math.min(centre, at), width: Math.abs(at - centre), centre };
}

// ---- scores-card move lines (probability-scores.md rule 72, ask-ai-chatbot.md 10r / 10u / 10v) --------------------
/** One move line from the server: always both sides when the row has them, rise first; no side is ever chosen here. */
export interface MoveLine { dir: 'up' | 'down'; level: string | null; move: string; cameTrue: number | null }
const UP = '\u25b2';
const DOWN = '\u25bc';
const num = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? Math.round(v) : null);
function moveLine(raw: unknown, dir: 'up' | 'down'): MoveLine | null {
  if (!isObj(raw) || typeof raw.move_text !== 'string' || !raw.move_text.trim()) return null;
  const level = typeof raw.level_text === 'string' && raw.level_text.trim() ? raw.level_text.trim() : null;
  return { dir, level, move: raw.move_text.trim(), cameTrue: num(raw.came_true) };
}

/** A scores-card grid tile's two lines (`tile.up`, `tile.dn`), or null for an older one-side tile (drawn as before). */
export function cardMoveLines(tile: unknown): { up: MoveLine | null; dn: MoveLine | null } | null {
  if (!isObj(tile)) return null;
  const up = moveLine(tile.up, 'up');
  const dn = moveLine(tile.dn, 'down');
  return up || dn ? { up, dn } : null;
}

/** A ranked-list row's lines from `moves` (rise first), or [] for an older row that only has `move`. */
export function rankedMoveLines(row: unknown): MoveLine[] {
  if (!isObj(row) || !isObj(row.moves)) return [];
  return [moveLine(row.moves.up, 'up'), moveLine(row.moves.dn, 'down')].filter((l): l is MoveLine => l !== null);
}

/** "▲ +4.2% (58)": the ranked list's short form, percentages only (10u). */
export const rankedMoveText = (l: MoveLine): string =>
  `${l.dir === 'up' ? UP : DOWN} ${l.move}${l.cameTrue != null ? ` (${l.cameTrue})` : ''}`;

/** The grid's row label: "▲ Rose to" / "▼ Fell to" (10v); "Rose" / "Fell" when the row has no price levels. */
export const moveRowLabel = (dir: 'up' | 'down', withLevels: boolean): string =>
  `${dir === 'up' ? UP : DOWN} ${dir === 'up' ? 'Rose' : 'Fell'}${withLevels ? ' to' : ''}`;

/** Compare grid: columns only when the stocks fit at the current text size, otherwise stacked cards. */
export function compareUsesColumns(availableWidth: number, fontScale: number, stocks: number): boolean {
  if (stocks < 2 || stocks > 4) return false;
  if (fontScale > 1.3) return false;
  const LABEL_COL = 96;
  const MIN_COL = 76;
  return (availableWidth - LABEL_COL) / stocks >= MIN_COL;
}

/** Score strip: three pills in a row unless the text is large. */
export const stripWraps = (fontScale: number) => fontScale > 1.3;

// ---- text parts -------------------------------------------------------------------------------
const ADVICE_TAIL = /(?:^|\n+|\s)(This is analysis[^\n]*?not (?:trade )?advice\.?)\s*$/i;
/** The stream carries the not-advice line at the end of the summary part; show it as its own quiet line. */
export function splitAdvice(summary: string): { summary: string; advice: string } {
  const m = ADVICE_TAIL.exec(summary);
  if (!m) return { summary, advice: '' };
  return { summary: summary.slice(0, m.index).trim(), advice: m[1].trim() };
}

const LIST_ITEM = /^\s*(?:[-*\u2022]|\d+[.)])\s/;
export const hasListItem = (t: string) => t.split('\n').some((l) => LIST_ITEM.test(l));
/** The meaning part ends with the limits line: its last paragraph, when that paragraph is not a list item. */
export function splitLimits(meaning: string): { meaning: string; limits: string } {
  const text = meaning.trim();
  if (!text) return { meaning: '', limits: '' };
  // No list item anywhere: the part holds only the limits sentence(s), so there is nothing to explain.
  if (!text.split('\n').some((l) => LIST_ITEM.test(l))) return { meaning: '', limits: text };
  const parts = text.split(/\n{2,}/);
  if (parts.length < 2) return { meaning: text, limits: '' };
  const lastPara = parts[parts.length - 1];
  if (LIST_ITEM.test(lastPara)) return { meaning: meaning.trim(), limits: '' };
  return { meaning: parts.slice(0, -1).join('\n\n'), limits: lastPara.trim() };
}

// ---- accessibility ----------------------------------------------------------------------------
/** One label for the whole block: the server's `a11y`, else the title, as-of date and the plain text row by row. */
export function blockA11yLabel(b: Block): string {
  const asOf = formatAsOf(b.as_of);
  if (b.status === 'missing') return `${b.title || 'This block'}. Not available.`;
  const server = b.a11y.trim();
  const sw = statusWord(b.status);
  const head = sw ? `${sw}. ` : '';
  if (server) return head + server;
  const rows = b.text.split('\n').map((l) => l.trim()).filter(Boolean).join('. ');
  return `${head}${[b.title, asOf ? `As of ${asOf}` : '', rows].filter(Boolean).join('. ')}.`;
}

export type ChipState = 'enabled' | 'busy' | 'older';
export function chipState(o: { isLatest: boolean; busy: boolean; hasServerId: boolean }): ChipState {
  if (!o.isLatest) return 'older';
  if (o.busy || !o.hasServerId) return 'busy';
  return 'enabled';
}
export function chipA11yLabel(chip: Chip, state: ChipState): string {
  if (state === 'busy') return `${chip.label}. Wait until the answer is finished.`;
  if (state === 'older') return `${chip.label}. You can only use the buttons under the newest answer.`;
  return chip.label;
}

/** The `chips` event list: bad entries dropped, de-duplicated by id and label, at most 4. */
export function normalizeChips(raw: unknown): Chip[] {
  if (!Array.isArray(raw)) return [];
  const ids = new Set<string>();
  const labels = new Set<string>();
  const out: Chip[] = [];
  for (const r of raw) {
    if (!isObj(r)) continue;
    const id = str(r.id).trim();
    const label = str(r.label).trim();
    if (!id || !label || ids.has(id) || labels.has(label.toLowerCase())) continue;
    ids.add(id);
    labels.add(label.toLowerCase());
    out.push({ id, label, kind: str(r.kind) || 'next' });
    if (out.length >= MAX_CHIPS) break;
  }
  return out;
}

// ---- history ----------------------------------------------------------------------------------
export interface ParsedAnswer {
  summary: string; advice: string; meaning: string; limits: string;
  blocks: Block[]; chips: Chip[]; dataAsOf: string | null; deep: boolean;
}

/**
 * A stored v3 payload -> what the screen renders; null for anything else (no payload, an older answer, a
 * malformed payload), in which case the caller renders `content` as markdown.
 */
export function parseAnswerPayload(payload: unknown): ParsedAnswer | null {
  if (!isObj(payload) || payload.v !== 3) return null;
  const prose = isObj(payload.prose) ? payload.prose : {};
  const blocks = normalizeBlocks(payload.blocks);
  const summary = str(prose.summary).trim();
  if (!summary && blocks.length === 0) return null;
  return {
    summary, advice: str(prose.advice).trim(), meaning: str(prose.meaning).trim(), limits: str(prose.limits).trim(),
    blocks, chips: normalizeChips(payload.chips),
    dataAsOf: typeof payload.data_as_of === 'string' ? payload.data_as_of : null,
    deep: payload.depth === 'deep',
  };
}

/** The line a screen reader hears when a finished answer arrives: the summary, then "details below". */
export function announcementFor(m: { summary?: string; blocks?: Block[]; content: string }, max = 300): string {
  const clean = (s: string) => s.replace(/[*_`#|]/g, '').replace(/\[([^\]]+)\]\([^)]*\)/g, '$1').replace(/\s+/g, ' ').trim();
  if (m.summary !== undefined || (m.blocks && m.blocks.length)) {
    const head = clean(m.summary ?? '').slice(0, max);
    return `${head}${m.blocks && m.blocks.length ? ' Numbers are below.' : ''}`.trim();
  }
  return clean(m.content).slice(0, max);
}

// ---- the message as the screen draws it ---------------------------------------------------------
interface AnswerFields { summary?: string; meaning?: string; advice?: string; limits?: string; blocks?: Block[] }
/** True when the server sent v3 parts or blocks; otherwise the message is drawn from `content` as before. */
export const isStructured = (m: AnswerFields): boolean =>
  m.summary !== undefined || m.meaning !== undefined || !!(m.blocks && m.blocks.length);

/**
 * summary, not-advice line, meaning and limits line of a message. History carries them separately; a live
 * stream carries the advice line at the end of the summary part and the limits line at the end of the
 * meaning part, so they are split off once the stream is final (while streaming, the raw text is shown).
 */
export function answerParts(m: AnswerFields, final: boolean) {
  let summary = m.summary ?? '';
  let advice = m.advice ?? '';
  if (m.advice === undefined && final) ({ summary, advice } = splitAdvice(summary));
  let meaning = m.meaning ?? '';
  let limits = m.limits ?? '';
  // A part with no list item is only the limits line, also while streaming (so it never flashes under the heading).
  if (m.limits === undefined && (final || (meaning && !hasListItem(meaning)))) ({ meaning, limits } = splitLimits(meaning));
  meaning = meaning.trim();
  // History too: a meaning part that holds only the limits sentence is the limits line, not a list of meanings.
  if (meaning && !hasListItem(meaning)) { limits = [meaning, limits].filter(Boolean).join(' '); meaning = ''; }
  return { summary: summary.trim(), advice, meaning, limits };
}

/** Only https links open (spec/agent.md 15.3); anything else is not a link at all. */
export function safeHttpsUrl(url: unknown): string | null {
  if (typeof url !== 'string') return null;
  const u = url.trim();
  return /^https:\/\/[^\s/]+/i.test(u) ? u : null;
}

/** "gain" or "loss" in words with the amount and percent (a trade card's headline). */
export function gainWords(gainAbs: unknown, gainPct: unknown, direction?: unknown): { word: 'gain' | 'loss' | 'no change'; text: string } {
  const basis = typeof gainPct === 'number' ? gainPct : typeof gainAbs === 'number' ? gainAbs : null;
  const word: 'gain' | 'loss' | 'no change' = direction === 'down' || direction === 'loss' ? 'loss' : direction === 'up' || direction === 'gain' ? 'gain'
    : direction === 'flat' ? 'no change' : basis === null ? 'no change' : basis > 0 ? 'gain' : basis < 0 ? 'loss' : 'no change';
  if (word === 'no change') return { word, text: 'no change' };
  const parts = [typeof gainAbs === 'number' ? formatRupees(Math.abs(gainAbs)) : '', typeof gainPct === 'number' ? `(${formatPercent(gainPct)})` : ''].filter(Boolean);
  return { word, text: [word, ...parts].join(' ') };
}

/** Tone word and which semantic colour it uses; the word always shows. */
export function toneView(tone: unknown, toneLabel?: unknown): { word: string; kind: 'positive' | 'negative' | 'neutral' } {
  const t = typeof tone === 'string' ? tone.toLowerCase() : '';
  const kind = t === 'positive' ? 'positive' : t === 'negative' ? 'negative' : 'neutral';
  const word = typeof toneLabel === 'string' && toneLabel.trim() ? toneLabel.trim() : ['positive', 'negative', 'neutral'].includes(t) ? t : 'unknown';
  return { word, kind };
}
