// A small ring gauge (0-100) for the scores card (owner 2026-12-24: "much more visually appealing"). The arc fills to the
// value from the top, clockwise, in 600 ms (instant under Reduce Motion); an optional tick marks the average stock.
// The number in the middle is the same value, so the ring is never the only way the number is shown; with `hideValue` the
// caller must print the number beside the ring (rule 72 "Past accuracy" rings, kept visibly different from the others).
import { useEffect } from 'react';
import { StyleSheet, Text, View } from 'react-native';
import Svg, { Circle, Line } from 'react-native-svg';
import Animated, { Easing, ReduceMotion, useAnimatedProps, useSharedValue, withTiming } from 'react-native-reanimated';

const AnimatedCircle = Animated.createAnimatedComponent(Circle);

export function Ring({
  value, size, stroke, color, track, textColor, tick, tickColor, label, labelColor, suffix, hideValue,
}: {
  value: number; size: number; stroke: number; color: string; track: string; textColor: string;
  tick?: number | null; tickColor?: string; label?: string; labelColor?: string; suffix?: string; hideValue?: boolean;
}) {
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  const v = Math.max(0, Math.min(100, value));
  const p = useSharedValue(0);
  useEffect(() => {
    p.set(withTiming(v / 100, { duration: 600, easing: Easing.out(Easing.cubic), reduceMotion: ReduceMotion.System }));
  }, [v, p]);
  const arc = useAnimatedProps(() => ({ strokeDashoffset: c * (1 - p.get()) }));
  let tickLine = null;
  if (tick != null) {
    const a = (Math.max(0, Math.min(100, tick)) / 100) * 2 * Math.PI - Math.PI / 2;
    const r1 = r - stroke / 2 - 2, r2 = r + stroke / 2 + 2, m = size / 2;
    tickLine = <Line x1={m + r1 * Math.cos(a)} y1={m + r1 * Math.sin(a)} x2={m + r2 * Math.cos(a)} y2={m + r2 * Math.sin(a)}
      stroke={tickColor ?? textColor} strokeWidth={2} strokeLinecap="round" />;
  }
  return (
    <View style={{ width: size, height: size }}>
      <Svg width={size} height={size}>
        <Circle cx={size / 2} cy={size / 2} r={r} stroke={track} strokeWidth={stroke} fill="none" />
        <AnimatedCircle cx={size / 2} cy={size / 2} r={r} stroke={color} strokeWidth={stroke} fill="none" strokeLinecap="round"
          strokeDasharray={`${c} ${c}`} animatedProps={arc} transform={`rotate(-90 ${size / 2} ${size / 2})`} />
        {tickLine}
      </Svg>
      {hideValue ? null : <View style={[StyleSheet.absoluteFill, styles.center]}>
        <Text maxFontSizeMultiplier={1.3} style={[styles.num, { color: textColor, fontSize: Math.round(size * (suffix ? 0.26 : 0.3)) }]}>{Math.round(v)}{suffix ?? ''}</Text>
        {label ? <Text maxFontSizeMultiplier={1.3} style={[styles.label, { color: labelColor ?? textColor }]}>{label}</Text> : null}
      </View>}
    </View>
  );
}

const styles = StyleSheet.create({
  center: { alignItems: 'center', justifyContent: 'center' },
  num: { fontWeight: '800', fontVariant: ['tabular-nums'] },
  label: { fontSize: 10, fontWeight: '600', marginTop: -2 },
});
