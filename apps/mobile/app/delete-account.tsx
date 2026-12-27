// "Delete my account" (spec/ui.md "Screen: More" -> More fixes; spec/capabilities/account-deletion.md rule 9).
// Step 1 says what goes; step 2 needs DELETE typed exactly. On success the existing sign-out path runs (every saved copy
// wiped) and the login screen shows "Your account is deleted."
import { useMemo, useState } from 'react';
import { ActivityIndicator, KeyboardAvoidingView, Platform, Pressable, ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useRouter } from 'expo-router';
import { useAuth } from '@finwerse/shared';
import { apiClient, clearEtags } from '../src/api/client';
import { clearAllCache } from '../src/cache/cache';
import { ACCOUNT_DELETED_NOTICE, DELETE_ACCOUNT_BODY, canConfirmDelete, deleteErrorMessage } from '../src/account/deleteAccount';
import { useAccountNotice } from '../src/store/accountNotice';
import { IconSymbol } from '../components/ui/IconSymbol';
import { useThemeTokens } from '../src/store/themeStore';
import type { ThemeTokens } from '../src/theme/tokens';

export default function DeleteAccountScreen() {
  const router = useRouter();
  const tokens = useThemeTokens();
  const styles = useMemo(() => createStyles(tokens), [tokens]);
  const { signOut } = useAuth();
  const setNotice = useAccountNotice((s) => s.setNotice);
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ready = canConfirmDelete(text);

  const onDelete = async () => {
    if (!ready || busy) return;
    setBusy(true);
    setError(null);
    try {
      await apiClient.delete('/account', { data: DELETE_ACCOUNT_BODY, timeout: 60_000 });
    } catch (e) {
      setError(deleteErrorMessage(e));
      setBusy(false);
      return;
    }
    // The existing sign-out path (More -> Sign Out): wipe saved copies, then sign out. AuthGate moves to the login screen.
    setNotice(ACCOUNT_DELETED_NOTICE);
    clearEtags();
    await clearAllCache();
    try {
      await signOut();
    } catch {
      // The login is gone on the server already; the local session is cleared by Supabase on its next check.
      // Never leave the spinner up with no way out (QA 2026-12-27): go to the login screen.
      setBusy(false);
      router.replace('/(auth)/login');
    }
  };

  return (
    <SafeAreaView style={styles.container} edges={['top', 'bottom']}>
      <View style={styles.header}>
        <Pressable
          onPress={() => router.back()}
          disabled={busy}
          style={styles.back}
          hitSlop={8}
          accessibilityRole="button"
          accessibilityLabel="Back"
        >
          <IconSymbol name="chevron.left" size={20} color={tokens.textPrimary} />
        </Pressable>
      </View>
      <KeyboardAvoidingView style={{ flex: 1 }} behavior={Platform.OS === 'ios' ? 'padding' : undefined}>
        <ScrollView contentContainerStyle={styles.body} keyboardShouldPersistTaps="handled">
          <Text style={styles.title} accessibilityRole="header" maxFontSizeMultiplier={1.6}>Delete your account?</Text>
          <Text style={styles.text} maxFontSizeMultiplier={1.6}>
            Your portfolio, alerts, chats and login are deleted. This cannot be undone.
          </Text>

          <Text style={styles.label} nativeID="deleteConfirmLabel" maxFontSizeMultiplier={1.6}>Type DELETE to confirm</Text>
          <TextInput
            value={text}
            onChangeText={(v) => { setText(v); if (error) setError(null); }}
            editable={!busy}
            autoCapitalize="characters"
            autoCorrect={false}
            autoComplete="off"
            spellCheck={false}
            style={styles.input}
            placeholder="DELETE"
            placeholderTextColor={tokens.textTertiary}
            accessibilityLabel="Type DELETE to confirm"
            maxFontSizeMultiplier={1.6}
            returnKeyType="done"
          />

          {error ? (
            <View style={styles.errorBox} accessibilityLiveRegion="polite" accessibilityRole="alert">
              <Text style={styles.errorText} maxFontSizeMultiplier={1.6}>{error}</Text>
            </View>
          ) : null}

          <Pressable
            onPress={() => void onDelete()}
            disabled={!ready || busy}
            style={[styles.dangerButton, (!ready || busy) && styles.disabled]}
            accessibilityRole="button"
            accessibilityLabel={error ? 'Try again: delete my account' : 'Delete my account'}
            accessibilityState={{ disabled: !ready || busy, busy }}
          >
            {busy ? (
              <ActivityIndicator color={tokens.onAccent} />
            ) : (
              <Text style={styles.dangerText} maxFontSizeMultiplier={1.4}>{error ? 'Try again' : 'Delete my account'}</Text>
            )}
          </Pressable>

          <Pressable
            onPress={() => router.back()}
            disabled={busy}
            style={[styles.cancelButton, busy && styles.disabled]}
            accessibilityRole="button"
            accessibilityLabel="Cancel"
            accessibilityState={{ disabled: busy }}
          >
            <Text style={styles.cancelText} maxFontSizeMultiplier={1.4}>Cancel</Text>
          </Pressable>
        </ScrollView>
      </KeyboardAvoidingView>
    </SafeAreaView>
  );
}

function createStyles(t: ThemeTokens) {
  return StyleSheet.create({
    container: { flex: 1, backgroundColor: t.canvas },
    header: { flexDirection: 'row', alignItems: 'center', paddingHorizontal: 16, paddingVertical: 12 },
    back: { width: 44, height: 44, borderRadius: 22, alignItems: 'center', justifyContent: 'center', backgroundColor: t.elevatedSurface },
    body: { paddingHorizontal: 20, paddingBottom: 40, gap: 16 },
    title: { color: t.textPrimary, fontSize: 26, fontWeight: '700' },
    text: { color: t.textSecondary, fontSize: 16, lineHeight: 23 },
    label: { color: t.textPrimary, fontSize: 15, fontWeight: '600', marginTop: 8 },
    input: {
      minHeight: 48,
      borderRadius: 12,
      borderWidth: 1,
      borderColor: t.dividerStrong,
      backgroundColor: t.elevatedSurface,
      color: t.textPrimary,
      fontSize: 17,
      paddingHorizontal: 16,
      letterSpacing: 1,
    },
    errorBox: { backgroundColor: t.elevatedSurface, borderRadius: 12, borderWidth: 1, borderColor: t.negative, padding: 12 },
    errorText: { color: t.negative, fontSize: 15, lineHeight: 21 },
    dangerButton: { minHeight: 48, borderRadius: 12, backgroundColor: t.negative, alignItems: 'center', justifyContent: 'center', marginTop: 8 },
    dangerText: { color: t.onAccent, fontSize: 16, fontWeight: '700' },
    cancelButton: { minHeight: 48, borderRadius: 12, backgroundColor: t.secondarySurface, alignItems: 'center', justifyContent: 'center' },
    cancelText: { color: t.textPrimary, fontSize: 16, fontWeight: '600' },
    disabled: { opacity: 0.5 },
  });
}
