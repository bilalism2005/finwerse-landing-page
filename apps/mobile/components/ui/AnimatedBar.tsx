// A score bar that grows or shrinks to its new length (UI pass 2026-12-22: bars used to snap when the timeframe
// changed). The fill spans the track and is scaled from the left edge, a transform only; 250 ms strong ease-out.
import { useEffect } from 'react';
import type { StyleProp, ViewStyle } from 'react-native';
import Animated, { ReduceMotion, useAnimatedStyle, useSharedValue, withTiming } from 'react-native-reanimated';
import { EASE_OUT } from './PressableScale';

export function AnimatedBar({ percent, fillStyle }: { percent: number; fillStyle: StyleProp<ViewStyle> }) {
  const target = Math.max(0, Math.min(100, percent)) / 100;
  const p = useSharedValue(target);
  useEffect(() => {
    p.set(withTiming(target, { duration: 250, easing: EASE_OUT, reduceMotion: ReduceMotion.System }));
  }, [target, p]);
  const style = useAnimatedStyle(() => ({ transform: [{ scaleX: p.get() }] }));
  return <Animated.View style={[fillStyle, { width: '100%', transformOrigin: 'left' }, style]} />;
}
