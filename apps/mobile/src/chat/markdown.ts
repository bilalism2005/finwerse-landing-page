// Light markdown parser for assistant messages: bold, italic, inline code, https links, headings,
// bullet and numbered lists, and simple tables. No HTML and no images: anything else stays literal
// text, and the renderer only ever draws <Text> nodes, so raw HTML can never be interpreted.

export type Inline =
  | { t: 'text'; text: string }
  | { t: 'bold'; text: string }
  | { t: 'italic'; text: string }
  | { t: 'code'; text: string }
  | { t: 'link'; text: string; url: string };

export type Block =
  | { t: 'p'; inline: Inline[] }
  | { t: 'h'; level: number; inline: Inline[] }
  | { t: 'li'; marker: string; inline: Inline[] }
  | { t: 'table'; header: Inline[][]; rows: Inline[][][] };

const INLINE_RE = /\*\*([^*]+)\*\*|__([^_]+)__|\*([^*\s][^*]*)\*|`([^`]+)`|\[([^\]]+)\]\(([^\s)]+)\)/g;

const BR_RE = /<br\s*\/?>/gi;

export function parseInline(raw: string): Inline[] {
  const src = raw.replace(BR_RE, '\n'); // the only HTML honoured: a line break
  const out: Inline[] = [];
  let last = 0;
  INLINE_RE.lastIndex = 0;
  let m: RegExpExecArray | null;
  while ((m = INLINE_RE.exec(src)) !== null) {
    if (m.index > last) out.push({ t: 'text', text: src.slice(last, m.index) });
    if (m[1] !== undefined) out.push({ t: 'bold', text: m[1] });
    else if (m[2] !== undefined) out.push({ t: 'bold', text: m[2] });
    else if (m[3] !== undefined) out.push({ t: 'italic', text: m[3] });
    else if (m[4] !== undefined) out.push({ t: 'code', text: m[4] });
    else if (m[5] !== undefined) {
      const url = m[6];
      if (/^https:\/\//i.test(url)) out.push({ t: 'link', text: m[5], url });
      else out.push({ t: 'text', text: m[5] }); // only https links are tappable
    }
    last = m.index + m[0].length;
  }
  if (last < src.length) out.push({ t: 'text', text: src.slice(last) });
  return out;
}

function splitRow(line: string): string[] {
  let s = line.trim();
  if (s.startsWith('|')) s = s.slice(1);
  if (s.endsWith('|')) s = s.slice(0, -1);
  return s.split('|').map((c) => c.trim());
}

const isTableLine = (l: string) => l.trim().startsWith('|') && l.includes('|', l.indexOf('|') + 1);
const startsWithPipe = (l: string) => l.trim().startsWith('|');
const isPipeNoise = (l: string) => /^[\s|:\-]*$/.test(l);
const sepCells = (l: string) => splitRow(l).length;
const isSeparator = (l: string) => /^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$/.test(l);

export function parseMarkdown(src: string): Block[] {
  const lines = src.replace(/\r\n?/g, '\n').split('\n');
  const blocks: Block[] = [];
  let para: string[] = [];
  const flush = () => {
    if (para.length) {
      blocks.push({ t: 'p', inline: parseInline(para.join(' ')) });
      para = [];
    }
  };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (line.trim() === '') { flush(); continue; }
    const h = /^(#{1,6})\s+(.*)$/.exec(line);
    if (h) { flush(); blocks.push({ t: 'h', level: h[1].length, inline: parseInline(h[2].trim()) }); continue; }
    const ul = /^\s*[-*•]\s+(.*)$/.exec(line);
    if (ul) { flush(); blocks.push({ t: 'li', marker: '•', inline: parseInline(ul[1]) }); continue; }
    const ol = /^\s*(\d+)[.)]\s+(.*)$/.exec(line);
    if (ol) { flush(); blocks.push({ t: 'li', marker: `${ol[1]}.`, inline: parseInline(ol[2]) }); continue; }
    if (startsWithPipe(line)) {
      // A table needs a header with text, a separator row with the same column count, and body rows.
      const header = splitRow(line);
      if (isTableLine(line) && i + 1 < lines.length && isSeparator(lines[i + 1])
          && header.some((c) => c !== '') && sepCells(lines[i + 1]) === header.length) {
        flush();
        const cols = header.length;
        const rows: Inline[][][] = [];
        i += 2;
        while (i < lines.length && startsWithPipe(lines[i])) {
          const cells = splitRow(lines[i]);
          if (!isPipeNoise(lines[i]) && cells.some((c) => c !== '')) {
            rows.push(Array.from({ length: cols }, (_, k) => parseInline(cells[k] ?? '')));
          }
          i++;
        }
        i--;
        blocks.push({ t: 'table', header: header.map(parseInline), rows });
        continue;
      }
      // Malformed or partial table: plain text, one line per row, no pipes.
      flush();
      if (!isPipeNoise(line)) {
        const text = header.filter((c) => c !== '').join(' · ');
        if (text) blocks.push({ t: 'p', inline: parseInline(text) });
      }
      continue;
    }
    para.push(line.trim());
  }
  flush();
  return blocks;
}

/** "https://www.example.com/a?b" -> "example.com" (shown next to a link label so the target is visible). */
export function linkDomain(url: string): string {
  const m = /^https:\/\/([^\/?#:]+)/i.exec(url);
  return m ? m[1].replace(/^www\./i, '') : url;
}
