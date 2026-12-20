import { useEffect, useRef } from 'react';
import { Animated, Text, View } from 'react-native';
import { useReduceMotion } from './useReduceMotion';
import type { ChatStyles } from './chatStyles';
import { STATUS_WAITING } from '../../chat/copy';

/** Three dots (static under Reduce Motion) plus the latest plain-text status label. */
export function StatusIndicator({ label, styles }: { label: string | null; styles: ChatStyles }) {
  const reduce = useReduceMotion();
  const dots = useRef([new Animated.Value(0.4), new Animated.Value(0.4), new Animated.Value(0.4)]).current;

  useEffect(() => {
    if (reduce) { dots.forEach((d) => d.setValue(1)); return; }
    const loops = dots.map((d, i) =>
      Animated.loop(Animated.sequence([
        Animated.delay(i * 120),
        Animated.timing(d, { toValue: 1, duration: 250, useNativeDriver: true }),
        Animated.timing(d, { toValue: 0.4, duration: 250, useNativeDriver: true }),
        Animated.delay(240 - i * 120),
      ])));
    loops.forEach((l) => l.start());
    return () => loops.forEach((l) => l.stop());
  }, [reduce, dots]);

  const text = label || STATUS_WAITING;
  return (
    <View style={styles.statusRow} accessible accessibilityLiveRegion="polite" accessibilityLabel={text}>
      <View style={styles.dotRow}>
        {dots.map((d, i) => <Animated.View key={i} style={[styles.dot, { opacity: d }]} />)}
      </View>
      <Text style={styles.statusText}>{text}</Text>
    </View>
  );
}
