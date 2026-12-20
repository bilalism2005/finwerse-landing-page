import { useEffect, useState } from 'react';
import { ActivityIndicator, Alert, Pressable, ScrollView, Switch, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useChatV2Store } from '../../store/chatV2Store';
import type { ChatStyles } from './chatStyles';
import type { ThemeTokens } from '../../theme/tokens';
import {
  DELETE_ALL_BODY, DELETE_ALL_TITLE, IMPROVE_TOGGLE_HELP, IMPROVE_TOGGLE_LABEL, NOTICE_ACCEPT_LABEL,
  NOTICE_DRAFT_BANNER, NOTICE_IS_DRAFT, NOTICE_PARAGRAPHS, NOTICE_TITLE,
} from '../../chat/copy';

/**
 * Notice and consent. mode "gate": blocks the chat until accepted. mode "privacy": shows the
 * current state, lets the user change the improvement choice and delete chats (always reachable).
 */
export function NoticeScreen({
  mode, styles, tokens, onClose,
}: { mode: 'gate' | 'privacy'; styles: ChatStyles; tokens: ThemeTokens; onClose?: () => void }) {
  const consent = useChatV2Store((s) => s.consent);
  const error = useChatV2Store((s) => s.error);
  const { acceptNotice, setImprovement, deleteAll, dismissError, loadConsent } = useChatV2Store.getState();
  const [improve, setImprove] = useState(false); // OFF by default, never pre-selected
  const [busy, setBusy] = useState(false);
  // Always show the version the API currently asks for.
  useEffect(() => { void loadConsent(); }, [loadConsent]);
  const version = consent?.current_notice_version;
  const improveOn = mode === 'privacy' ? !!consent?.improvement_consent : improve;

  const onToggle = async (v: boolean) => {
    if (mode === 'gate') { setImprove(v); return; }
    setBusy(true);
    await setImprovement(v);
    setBusy(false);
  };
  const accept = async () => {
    setBusy(true);
    dismissError();
    await acceptNotice(improve);
    setBusy(false);
  };
  const confirmDelete = () =>
    Alert.alert(DELETE_ALL_TITLE, DELETE_ALL_BODY, [
      { text: 'Cancel', style: 'cancel' },
      {
        text: 'Delete all chats', style: 'destructive',
        onPress: async () => {
          const r = await deleteAll();
          if (!r.ok) Alert.alert('Not deleted', r.message ?? 'Please try again.', [
            { text: 'Close', style: 'cancel' }, { text: 'Retry', onPress: confirmDelete },
          ]);
          else Alert.alert('Deleted', 'Your chats have been deleted.');
        },
      },
    ]);

  return (
    <SafeAreaView style={styles.modalWrap} edges={['top', 'bottom']}>
      <View style={styles.modalHead}>
        <Text style={styles.headerTitle} accessibilityRole="header">{mode === 'gate' ? NOTICE_TITLE : 'Privacy'}</Text>
        {mode === 'privacy' && onClose ? (
          <Pressable onPress={onClose} style={styles.headerBtn} accessibilityRole="button" accessibilityLabel="Close privacy">
            <Text style={styles.headerBtnText}>Done</Text>
          </Pressable>
        ) : null}
      </View>
      <ScrollView contentContainerStyle={styles.sectionPad}>
        {NOTICE_IS_DRAFT ? <Text style={styles.draftBanner}>{NOTICE_DRAFT_BANNER}</Text> : null}
        {NOTICE_PARAGRAPHS.map((p, i) => <Text key={i} style={styles.para}>{p}</Text>)}
        {version ? <Text style={styles.help}>Notice version: {version}</Text> : null}

        <View style={styles.switchRow}>
          <Text style={styles.switchLabel}>{IMPROVE_TOGGLE_LABEL}</Text>
          <Switch
            value={improveOn}
            onValueChange={onToggle}
            disabled={busy}
            trackColor={{ true: tokens.accent, false: tokens.dividerStrong }}
            accessibilityLabel={IMPROVE_TOGGLE_LABEL}
          />
        </View>
        <Text style={styles.help}>{IMPROVE_TOGGLE_HELP}</Text>

        {error ? <Text style={[styles.para, { color: tokens.negative }]} accessibilityLiveRegion="polite">{error.message}</Text> : null}

        {mode === 'gate' ? (
          <Pressable
            onPress={accept}
            disabled={busy}
            accessibilityRole="button"
            accessibilityLabel={NOTICE_ACCEPT_LABEL}
            accessibilityState={{ disabled: busy, busy }}
            style={({ pressed }) => [styles.primaryBtn, { flex: 0 }, busy && styles.disabled, pressed && styles.pressed]}
          >
            {busy ? <ActivityIndicator color={tokens.onAccent} /> : <Text style={styles.primaryText}>{NOTICE_ACCEPT_LABEL}</Text>}
          </Pressable>
        ) : null}

        {/* Deleting chats works without accepting the notice. */}
        <Pressable onPress={confirmDelete} accessibilityRole="button" style={[styles.dangerBtn, { marginTop: 16, paddingHorizontal: 0 }]}>
          <Text style={styles.dangerText}>Delete my chats</Text>
        </Pressable>
      </ScrollView>
    </SafeAreaView>
  );
}
