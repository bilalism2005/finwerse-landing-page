/**
 * Matcher speed check over a synthetic 2,500-row index (not a device measurement).
 * Run from apps/mobile: node src/search/matcher.bench.ts
 */
import { buildIndex, search, type IndexItem } from './matcher.ts';

let seed = 42;
const rnd = () => ((seed = (seed * 1664525 + 1013904223) >>> 0) / 4294967296);
const syl = ['ra', 'ko', 'mi', 'tan', 'bha', 'sun', 'jin', 'dal', 'ver', 'lux', 'pra', 'nid', 'gan', 'ash', 'kri'];
const word = () => Array.from({ length: 2 + Math.floor(rnd() * 2) }, () => syl[Math.floor(rnd() * syl.length)]).join('');
const items: IndexItem[] = Array.from({ length: 2500 }, (_, i) => {
  const w = [word(), word(), rnd() < 0.5 ? word() : 'industries', 'limited'];
  const sym = (w[0].slice(0, 4) + i.toString(36)).toUpperCase().slice(0, 9);
  return [sym, w.join(' ').toUpperCase(), rnd() < 0.2 ? [word()] : [], 1 + Math.floor(rnd() * 3)];
});
const idx = buildIndex(items);
const queries = ['r', 'ra', 'rak', 'rako', 'rakomi', 'rakomi ind', 'tanbha', 'sunjinn', 'qxzvbn', 'kriash limit', 'gandalver', 'zzzz'];

for (let i = 0; i < 20; i++) for (const q of queries) search(idx, q); // warm-up
for (const q of queries) {
  const N = 50;
  const t0 = performance.now();
  let n = 0;
  for (let i = 0; i < N; i++) n = search(idx, q).length;
  console.log(`${q.padEnd(14)} ${((performance.now() - t0) / N).toFixed(2)} ms/query  (${n} results)`);
}
