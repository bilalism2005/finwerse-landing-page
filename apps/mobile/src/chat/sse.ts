// Incremental server-sent-events parser. Feed it decoded text chunks; it returns the complete
// events found so far. Comment lines (": keepalive") are ignored but reported through `sawData`
// so a caller can reset its idle timer on any bytes at all.
import type { ChatEvent } from './types.ts';

export interface RawSse { event: string; data: string }

export class SseParser {
  private buffer = '';
  private event = '';
  private dataLines: string[] = [];

  feed(chunk: string): RawSse[] {
    this.buffer += chunk;
    const out: RawSse[] = [];
    let idx: number;
    // Lines end with \n, \r\n or \r. A lone trailing \r may be half of \r\n, so wait for more.
    while ((idx = this.nextBreak()) !== -1) {
      const line = this.buffer.slice(0, idx);
      const skip = this.buffer.startsWith('\r\n', idx) ? 2 : 1;
      this.buffer = this.buffer.slice(idx + skip);
      this.handleLine(line, out);
    }
    return out;
  }

  private nextBreak(): number {
    for (let i = 0; i < this.buffer.length; i++) {
      const ch = this.buffer[i];
      if (ch === '\n') return i;
      if (ch === '\r') {
        if (i === this.buffer.length - 1) return -1;
        return i;
      }
    }
    return -1;
  }

  private handleLine(line: string, out: RawSse[]) {
    if (line === '') {
      if (this.dataLines.length > 0 || this.event) {
        out.push({ event: this.event || 'message', data: this.dataLines.join('\n') });
      }
      this.event = '';
      this.dataLines = [];
      return;
    }
    if (line.startsWith(':')) return; // comment / keepalive
    const colon = line.indexOf(':');
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? '' : line.slice(colon + 1);
    if (value.startsWith(' ')) value = value.slice(1);
    if (field === 'event') this.event = value;
    else if (field === 'data') this.dataLines.push(value);
  }
}

const KNOWN = new Set(['tool_status', 'token', 'blocks', 'chips', 'choices', 'confirm', 'done', 'error']);

/** Turn a raw SSE record into a typed event; unknown or malformed records return null. */
export function toChatEvent(raw: RawSse): ChatEvent | null {
  if (!KNOWN.has(raw.event)) return null;
  try {
    const payload = JSON.parse(raw.data);
    if (payload === null || typeof payload !== 'object') return null;
    return { ...payload, type: raw.event } as ChatEvent;
  } catch {
    return null;
  }
}
