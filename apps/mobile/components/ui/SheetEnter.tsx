// A bottom sheet's panel inside a transparent <Modal animationType="fade">: the dimmed backdrop fades in while only the
// panel slides up (UI audit 2026-12-22, A2: with animationType="slide" the backdrop slid up together with the sheet).
// iOS sheet curve, under 300 ms; under Reduce Motion the panel just appears with the fading backdrop.
import type { ReactNode } from 'react';
import type { StyleProp, ViewStyle } from 'react-native';
import Animated, { Easing, ReduceMotion, SlideInDown } from 'react-native-reanimated';

export const SHEET_ENTER = SlideInDown.duration(280)
  .easing(Easing.bezier(0.32, 0.72, 0, 1))
  .reduceMotion(ReduceMotion.System);

export function SheetEnter({ style, children, ...rest }: { style?: StyleProp<ViewStyle>; children?: ReactNode; accessibilityViewIsModal?: boolean }) {
  return (
    <Animated.View entering={SHEET_ENTER} style={style} {...rest}>
      {/* Cast: this monorepo has two @types/react copies (see CustomTabBar.tsx); not a real type error. */}
      {children as any}
    </Animated.View>
  );
}
