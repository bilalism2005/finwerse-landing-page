// A time limit for one promise (no React Native imports, so it is testable with node --test).
export class FetchTimeout extends Error {
  constructor() { super('The request took too long'); this.name = 'FetchTimeout'; }
}

/** `p`, or a FetchTimeout rejection after `ms`. */
export function limited<T>(p: Promise<T>, ms: number): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => reject(new FetchTimeout()), ms);
    p.then((v) => { clearTimeout(timer); resolve(v); }, (e) => { clearTimeout(timer); reject(e); });
  });
}
