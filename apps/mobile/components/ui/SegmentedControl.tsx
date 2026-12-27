// A segmented switch (Short / Medium / Long, All / Held / Sold) whose highlight SLIDES to the chosen option
// (UI pass 2026-12-22: the highlight used to jump). The pill is one absolutely positioned, childless view moved with
// translateX on the UI thread; 220 ms strong ease-in-out (an on-screen move); instant under Reduce Motion.
import { useEffect, useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import type { StyleProp, ViewStyle } from 'react-native';
import Animated, { Easing, ReduceMotion, useAnimatedStyle, useSharedValue, withTiming } from 'react-native-reanimated';
import type { ThemeTokens } from '../../src/theme/tokens';
import { hapticSelection } from '../../src/haptics';

export const EASE_IN_OUT = Easing.bezier(0.77, 0, 0.175, 1);
const PAD = 4;

export interface SegmentOption<V extends string> {
  value: V;
  label: string;
  /** Optional second line (e.g. "7-30 days", spec/ui.md 2026-12-27). Both lines cap text scaling at 1.3 then. */
  sublabel?: string;
  /** Spoken label when it differs from `label` (e.g. "Short, 7 to 30 days"). */
  accessibilityLabel?: string;
}

export function SegmentedControl<V extends string>({
  options, value, onChange, tokens, style, compact,
}: {
  options: SegmentOption<V>[];
  value: V;
  onChange: (v: V) => void;
  tokens: ThemeTokens;
  style?: StyleProp<ViewStyle>;
  /** Shorter segments (e.g. a filter row) instead of the 44pt-plus timeframe control. */
  compact?: boolean;
}) {
  const [width, setWidth] = useState(0);
  const index = Math.max(0, options.findIndex((o) => o.value === value));
  const segW = width > 0 ? (width - PAD * 2) / options.length : 0;
  const x = useSharedValue(0);
  const ready = useSharedValue(0);
  // Owner 2026-12-24: the chosen tab showed white for a moment while the screen opened. The selected segment keeps its own
  // colour until the sliding pill has been placed, so there is never a frame with no highlight.
  const [placed, setPlaced] = useState(false);

  useEffect(() => {
    if (!segW) return;
    if (!ready.get()) { x.set(index * segW); ready.set(1); setPlaced(true); return; }       // first layout: place it, no animation
    x.set(withTiming(index * segW, { duration: 220, easing: EASE_IN_OUT, reduceMotion: ReduceMotion.System }));
  }, [index, segW, x, ready]);

  const pill = useAnimatedStyle(() => ({ transform: [{ translateX: x.get() }], opacity: ready.get() }));

  return (
    <View
      style={[styles.track, { backgroundColor: tokens.elevatedSurface }, style]}
      onLayout={(e) => setWidth(e.nativeEvent.layout.width)}
      accessibilityRole="tablist"
    >
      {segW > 0 ? (
        <Animated.View
          pointerEvents="none"
          style={[styles.pill, { width: segW, backgroundColor: tokens.accent, top: PAD, bottom: PAD, left: PAD }, pill]}
        />
      ) : null}
      {options.map((o, i) => {
        const selected = i === index;
        return (
          <Pressable
            key={o.value}
            onPress={() => { if (!selected) { hapticSelection(); onChange(o.value); } }}
            accessibilityRole="tab"
            accessibilityState={{ selected }}
            accessibilityLabel={o.accessibilityLabel ?? o.label}
            style={({ pressed }) => [styles.segment, compact && styles.compact, o.sublabel && styles.twoLine, pressed && !selected && styles.pressed,
              // until the pill is placed: colour the selected segment itself
              !placed && selected && { backgroundColor: tokens.accent }]}
          >
            <Text
              style={[styles.text, { color: selected ? tokens.onAccent : tokens.textSecondary }]}
              maxFontSizeMultiplier={o.sublabel ? 1.3 : 1.6}
              numberOfLines={1}
            >
              {o.label}
            </Text>
            {o.sublabel ? (
              <Text
                style={[styles.sub, { color: selected ? tokens.onAccent : tokens.textSecondary }]}
                maxFontSizeMultiplier={1.3}
                numberOfLines={1}
              >
                {o.sublabel}
              </Text>
            ) : null}
          </Pressable>
        );
      })}
    </View>
  );
}

const styles = StyleSheet.create({
  track: { flexDirection: 'row', borderRadius: 12, padding: PAD },
  pill: { position: 'absolute', borderRadius: 10 },
  segment: { flex: 1, minHeight: 44, paddingVertical: 14, alignItems: 'center', justifyContent: 'center', borderRadius: 10 },
  compact: { minHeight: 40, paddingVertical: 10 },
  twoLine: { paddingVertical: 8 },
  pressed: { opacity: 0.6 },
  text: { fontSize: 13, fontWeight: '600' },
  sub: { fontSize: 12, fontWeight: '400', marginTop: 2 },
});
