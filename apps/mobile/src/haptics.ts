// Vibration feedback (UI pass 2026-12-22). Loaded defensively: `expo-haptics` is native code, and an app build made
// before it was added does not contain it. There, importing it throws; this helper then does nothing, so the same
// over-the-air update runs on old and new builds alike. One haptic per event, always paired with a visible change;
// never on scroll or per frame. Many users turn haptics off system-wide, which the OS respects.
let H: any = null;
try {
  // eslint-disable-next-line @typescript-eslint/no-var-requires
  H = require('expo-haptics');
} catch {
  H = null;
}

function safe(fn: () => Promise<unknown> | void) {
  try {
    const p = fn();
    if (p && typeof (p as any).catch === 'function') (p as Promise<unknown>).catch(() => {});
  } catch {
    // no haptics on this build or device
  }
}

/** A value ticked to a new option (segmented switch). */
export function hapticSelection() {
  if (H) safe(() => H.selectionAsync());
}

/** Something was saved or committed (a holding recorded or sold, an alert saved). */
export function hapticSuccess() {
  if (H) safe(() => H.notificationAsync(H.NotificationFeedbackType.Success));
}

/** A light confirmation (an item deleted, a sheet closed after saving). */
export function hapticLight() {
  if (H) safe(() => H.impactAsync(H.ImpactFeedbackStyle.Light));
}

/**
 * Wrap store actions so a haptic fires only when the action finished without an error
 * (the stores report failure through their `error` field, or by throwing).
 */
export function withHaptics<S extends { error: unknown }>(
  store: { getState: () => S; setState: (p: Partial<S>) => void },
  actions: Partial<Record<keyof S, () => void>>,
) {
  const state = store.getState() as any;
  const patch: any = {};
  for (const [name, fire] of Object.entries(actions)) {
    const original = state[name];
    if (typeof original !== 'function' || !fire) continue;
    patch[name] = async (...args: unknown[]) => {
      const out = await original(...args);
      if (!store.getState().error) (fire as () => void)();
      return out;
    };
  }
  store.setState(patch);
}
