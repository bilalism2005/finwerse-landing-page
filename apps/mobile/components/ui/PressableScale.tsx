// Press feedback for rows and buttons (UI pass 2026-12-22): shrinks to 0.97 on press-in in 120 ms, back in 160 ms,
// strong ease-out, on the UI thread. Feedback starts on the touch, not on release. Off under Reduce Motion (the
// opacity dip still shows the press).
import type { ReactNode } from 'react';
import { Pressable } from 'react-native';
import type { PressableProps, StyleProp, ViewStyle } from 'react-native';
import Animated, { Easing, ReduceMotion, useAnimatedStyle, useSharedValue, withTiming } from 'react-native-reanimated';

export const EASE_OUT = Easing.bezier(0.23, 1, 0.32, 1);

type Props = Omit<PressableProps, 'style' | 'children'> & {
  style?: StyleProp<ViewStyle>;
  pressedStyle?: StyleProp<ViewStyle>;
  children?: ReactNode;
  scaleTo?: number;
};

export function PressableScale({ style, pressedStyle, children, scaleTo = 0.97, onPressIn, onPressOut, ...rest }: Props) {
  const scale = useSharedValue(1);
  const animated = useAnimatedStyle(() => ({ transform: [{ scale: scale.get() }] }));
  return (
    <Pressable
      {...rest}
      onPressIn={(e) => {
        scale.set(withTiming(scaleTo, { duration: 120, easing: EASE_OUT, reduceMotion: ReduceMotion.System }));
        onPressIn?.(e);
      }}
      onPressOut={(e) => {
        scale.set(withTiming(1, { duration: 160, easing: EASE_OUT, reduceMotion: ReduceMotion.System }));
        onPressOut?.(e);
      }}
    >
      {({ pressed }) => (
        <Animated.View style={[style, pressed && pressedStyle, animated]}>
          {children as any}
        </Animated.View>
      )}
    </Pressable>
  );
}
