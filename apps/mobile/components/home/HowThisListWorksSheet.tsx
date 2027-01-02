// "How this list works" (owner 2027-01-02, probability-scores.md rule 73h; spec/ui.md Home, "Help sheet"). A bottom sheet
// built on the app's existing sheet pieces: a transparent Modal with a fading backdrop and the panel sliding up through
// SheetEnter (fade only under Reduce Motion). Closes by "Got it", a backdrop tap or Android back. The text scrolls inside
// the panel when it does not fit (large text); "Got it" always stays visible under it. No request is made.
import { useEffect, useMemo, useRef } from 'react';
import { AccessibilityInfo, findNodeHandle, Modal, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { SheetEnter } from '../ui/SheetEnter';
import type { ThemeTokens } from '../../src/theme/tokens';
import { GUTTER, SPACE } from '../../src/theme/layout';
import { HELP_CLOSE, HELP_TITLE, helpSentences } from '../../src/home/homeCopy';

export function HowThisListWorksSheet({
  visible, rankTotal, tokens, onClose,
}: {
  visible: boolean;
  /** The shown period's `rank_total`; missing or invalid gives the no-number line. */
  rankTotal: number | null | undefined;
  tokens: ThemeTokens;
  onClose: () => void;
}) {
  const styles = useMemo(() => createStyles(tokens), [tokens]);
  const insets = useSafeAreaInsets();
  const titleRef = useRef<Text>(null);
  const sentences = helpSentences(rankTotal);

  // Screen-reader focus moves to the title once the panel is on screen.
  useEffect(() => {
    if (!visible) return;
    const t = setTimeout(() => {
      const node = titleRef.current ? findNodeHandle(titleRef.current) : null;
      if (node) AccessibilityInfo.setAccessibilityFocus(node);
    }, 350);
    return () => clearTimeout(t);
  }, [visible]);

  return (
    <Modal visible={visible} transparent animationType="fade" onRequestClose={onClose} statusBarTranslucent navigationBarTranslucent>
      {/* Drawn under both system bars (edge to edge), so the bottom safe-area inset below is the real one. */}
      <View style={styles.backdrop}>
        {/* The dimmed area above the panel closes the sheet; hidden from screen readers ("Got it" and back do the same). */}
        <Pressable
          style={StyleSheet.absoluteFill}
          onPress={onClose}
          accessible={false}
          importantForAccessibility="no"
        />
        <SheetEnter style={[styles.sheet, { paddingBottom: SPACE.xl + insets.bottom }]} accessibilityViewIsModal>
          <ScrollView style={styles.scroll} contentContainerStyle={styles.scrollContent} bounces={false}>
            <Text ref={titleRef} style={styles.title} accessibilityRole="header">{HELP_TITLE}</Text>
            {sentences.map((s) => (
              <Text key={s} style={styles.paragraph}>{s}</Text>
            ))}
          </ScrollView>
          <Pressable
            onPress={onClose}
            accessibilityRole="button"
            accessibilityLabel={HELP_CLOSE}
            style={({ pressed }) => [styles.button, pressed && styles.buttonPressed]}
          >
            <Text style={styles.buttonText} maxFontSizeMultiplier={1.6}>{HELP_CLOSE}</Text>
          </Pressable>
        </SheetEnter>
      </View>
    </Modal>
  );
}

function createStyles(t: ThemeTokens) {
  return StyleSheet.create({
    backdrop: { flex: 1, backgroundColor: 'rgba(0,0,0,0.5)', justifyContent: 'flex-end' },
    sheet: {
      backgroundColor: t.elevatedSurface,
      borderTopLeftRadius: 24,
      borderTopRightRadius: 24,
      paddingTop: SPACE.xl,
      paddingHorizontal: GUTTER,
      maxHeight: '85%',
    },
    // flexShrink lets the text area give up height so "Got it" is never pushed off the panel.
    scroll: { flexGrow: 0, flexShrink: 1 },
    scrollContent: { gap: SPACE.sm, paddingBottom: SPACE.lg },
    title: { fontSize: 17, lineHeight: 22, fontWeight: '600', color: t.textPrimary, marginBottom: SPACE.xs },
    paragraph: { fontSize: 15, lineHeight: 22, color: t.textPrimary },
    button: {
      minHeight: 44,
      borderRadius: 12,
      backgroundColor: t.accent,
      alignItems: 'center',
      justifyContent: 'center',
      paddingHorizontal: SPACE.lg,
      paddingVertical: 10,
    },
    buttonPressed: { opacity: 0.7 },
    buttonText: { fontSize: 15, fontWeight: '600', color: t.onAccent },
  });
}
