// Ask AI list scrolling: keep the newest message in view unless the reader scrolled up on purpose.
// Pure helpers so the rule is tested under plain Node (src/chat/chat.test.ts).

/** Within this many points of the end counts as "at the bottom" (a reader resting near the end stays pinned). */
export const STICK_THRESHOLD = 80;

/** True when the visible window reaches (nearly) the end of the content. */
export function isNearBottom(offsetY: number, viewportHeight: number, contentHeight: number, threshold = STICK_THRESHOLD): boolean {
  if (contentHeight <= viewportHeight) return true;
  return offsetY + viewportHeight >= contentHeight - threshold;
}

/**
 * Should the list jump to the end now?
 * - a chat was opened or switched (`threadChanged`), or the reader sent a new message (`newUserMessage`): always;
 * - otherwise only while the reader was already at the bottom (`pinned`): content grew, or the list got
 *   shorter (keyboard, error bar, composer), which would otherwise hide the newest lines.
 */
export function shouldStick(opts: { pinned: boolean; threadChanged?: boolean; newUserMessage?: boolean }): boolean {
  return !!(opts.threadChanged || opts.newUserMessage || opts.pinned);
}
