// Custom bottom tab bar for the swipeable (tabs) pager (spec/ui.md → "Tab Navigation — Swipe
// Gestures"). `TopTabs` (expo-router/js-top-tabs) renders its tab bar at the *top* of the
// screen by default (`MaterialTopTabBar`) — this component restyles that into the app's
// existing bottom-bar look via the navigator's `tabBar` prop, and replicates the behavior the
// old bottom-tabs `Tabs` gave "for free" (keyboard-hide, safe-area inset) per the
// Behavior-parity requirements in spec/ui.md.
import { useEffect, useState } from 'react';
import { Animated, Keyboard, Pressable, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { SymbolView } from 'expo-symbols';
import { IconSymbol } from '../ui/IconSymbol';
import { useThemeTokens } from '../../src/store/themeStore';
import type { ThemeTokens } from '../../src/theme/tokens';

// Kept in the same order as spec/ui.md's "5-screen swipe set": Home → Portfolio → Health →
// Ask AI → More. Icon choices are unchanged from the previous apps/mobile/app/(tabs)/_layout.tsx.
type TabRouteName = 'index' | 'portfolio' | 'health' | 'chat' | 'more';

const TAB_LABELS: Record<TabRouteName, string> = {
  index: 'Home',
  portfolio: 'Portfolio',
  health: 'Health',
  chat: 'Ask AI',
  more: 'More',
};

const TAB_ICONS: Record<TabRouteName, (color: string) => JSX.Element> = {
  index: (color) => <IconSymbol size={24} name="house.fill" color={color} />,
  portfolio: (color) => (
    <SymbolView
      name={{ ios: 'briefcase.fill', android: 'account_balance_wallet', web: 'account_balance_wallet' }}
      tintColor={color}
      size={24}
    />
  ),
  health: (color) => <IconSymbol size={24} name="heart.fill" color={color} />,
  chat: (color) => <IconSymbol size={24} name="bubble.left.and.bubble.right.fill" color={color} />,
  more: (color) => <IconSymbol size={24} name="ellipsis" color={color} />,
};

// The active tint follows the finger mid-drag (spec/ui.md "Visual / motion requirement") by cross-fading a grey and an
// accent copy of each icon with an opacity interpolated straight from the pager's `position`. Before 2026-12-22 the bar
// called setState on every drag frame to mix the colour, re-rendering the whole bar 60+ times a second (UI audit A1).
function activeAmount(position: any, index: number, isFocused: boolean) {
  if (position && typeof position.interpolate === 'function') {
    return position.interpolate({ inputRange: [index - 1, index, index + 1], outputRange: [0, 1, 0], extrapolate: 'clamp' });
  }
  return isFocused ? 1 : 0;
}

// `MaterialTopTabBarProps` (expo-router/js-top-tabs) types this any-ish on purpose — the real
// shape we get at runtime is `{ state, navigation, descriptors, position, jumpTo, layout, ... }`
// (react-native-tab-view's SceneRendererProps merged in by expo-router's own
// MaterialTopTabView.js). `position` is a classic Animated.Value/AnimatedInterpolation tracking
// the fractional route index during a drag — not a Reanimated shared value — so plain
// `addListener` works here.
export function CustomTabBar({ state, navigation, position }: any) {
  const tokens = useThemeTokens();
  const styles = createStyles(tokens);
  const insets = useSafeAreaInsets();
  const [keyboardVisible, setKeyboardVisible] = useState(false);

  // Parity requirement 1 (spec/ui.md): today's tabBarHideOnKeyboard: true hides the tab bar
  // while the keyboard is open (relevant on Ask AI's composer). material-top-tabs has no
  // built-in equivalent, so replicate it manually.
  useEffect(() => {
    const showSub = Keyboard.addListener('keyboardDidShow', () => setKeyboardVisible(true));
    const hideSub = Keyboard.addListener('keyboardDidHide', () => setKeyboardVisible(false));
    return () => {
      showSub.remove();
      hideSub.remove();
    };
  }, []);

  if (keyboardVisible) {
    return null;
  }

  return (
    <View style={[styles.container, { paddingBottom: Math.max(insets.bottom, 8) }]}>
      {state.routes.map((route: { key: string; name: string }, index: number) => {
        const isFocused = state.index === index;
        const active = activeAmount(position, index, isFocused);
        const renderIcon = TAB_ICONS[route.name as TabRouteName];

        const onPress = () => {
          const event = navigation.emit({ type: 'tabPress', target: route.key, canPreventDefault: true });
          if (!isFocused && !event.defaultPrevented) {
            navigation.navigate(route.name);
          }
        };

        return (
          <Pressable
            key={route.key}
            accessibilityRole="button"
            accessibilityLabel={`${TAB_LABELS[route.name as TabRouteName] ?? route.name} tab`}
            accessibilityState={isFocused ? { selected: true } : {}}
            onPress={onPress}
            style={styles.tab}
          >
            {/* Cast needed: this monorepo hoists a second, older @types/react copy to the root
                node_modules (18.3.31) alongside apps/mobile's own 19.2.18 — react-native's
                bundled Pressable types resolve ReactNode from a different copy than this file's
                ambient JSX namespace, producing a spurious structural mismatch (not a real
                type error) unrelated to this feature. */}
            {renderIcon ? (
              <View>
                {renderIcon(tokens.textTertiary) as any}
                <Animated.View style={[StyleSheet.absoluteFill, styles.iconLayer, { opacity: active }]}>
                  {renderIcon(tokens.accent) as any}
                </Animated.View>
              </View>
            ) : null}
            {/* Visible name under the icon (spec/ui.md "Tab bar labels", 2026-12-27). Two stacked copies cross-fade like
                the icon so a drag never re-renders the bar. Hidden from screen readers: the button's accessibilityLabel
                already says it, so nothing is read twice. */}
            <View
              style={styles.labelWrap}
              importantForAccessibility="no-hide-descendants"
              accessibilityElementsHidden
            >
              <Text style={[styles.label, { color: tokens.textTertiary }]} numberOfLines={1} maxFontSizeMultiplier={1.3}>
                {TAB_LABELS[route.name as TabRouteName] ?? route.name}
              </Text>
              <Animated.Text
                style={[styles.label, styles.labelLayer, { color: tokens.accent, opacity: active }]}
                numberOfLines={1}
                maxFontSizeMultiplier={1.3}
              >
                {TAB_LABELS[route.name as TabRouteName] ?? route.name}
              </Animated.Text>
            </View>
            {/* Selected state was color-only (design audit, 2026-08-27) -- same glyph, no
                shape change, nothing for a color-blind user to key off. Dot fades in sync
                with the same `distance` value already driving the icon tint, so it tracks
                mid-drag instead of snapping. */}
            <Animated.View style={[styles.selectedDot, { opacity: active, backgroundColor: tokens.accent }]} />
          </Pressable>
        );
      })}
    </View>
  );
}

function createStyles(tokens: ThemeTokens) {
  return StyleSheet.create({
    container: {
      flexDirection: 'row',
      backgroundColor: tokens.canvas,
      borderTopWidth: 1,
      borderTopColor: tokens.dividerSubtle,
    },
    tab: {
      flex: 1,
      alignItems: 'center',
      justifyContent: 'center',
      minHeight: 44,
      paddingTop: 6,
      paddingBottom: 4,
    },
    labelWrap: {
      marginTop: 2,
      alignSelf: 'stretch',
      alignItems: 'center',
    },
    label: {
      fontSize: 11,
      fontWeight: '600',
      textAlign: 'center',
    },
    labelLayer: {
      position: 'absolute',
      left: 0,
      right: 0,
      top: 0,
    },
    iconLayer: {
      alignItems: 'center',
      justifyContent: 'center',
    },
    selectedDot: {
      width: 4,
      height: 4,
      borderRadius: 2,
      marginTop: 2,
    },
  });
}
