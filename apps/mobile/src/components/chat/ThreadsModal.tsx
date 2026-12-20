import { Alert, FlatList, Modal, Pressable, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useChatV2Store } from '../../store/chatV2Store';
import type { ChatStyles } from './chatStyles';
import { IconSymbol } from '../../../components/ui/IconSymbol';
import type { ThemeTokens } from '../../theme/tokens';
import { formatAsOf } from '../../chat/format';
import { DELETE_ALL_BODY, DELETE_ALL_TITLE, DELETE_THIS_BODY, DELETE_THIS_TITLE } from '../../chat/copy';

export function ThreadsModal({
  visible, styles, tokens, onClose, onPrivacy,
}: { visible: boolean; styles: ChatStyles; tokens: ThemeTokens; onClose: () => void; onPrivacy: () => void }) {
  const threads = useChatV2Store((s) => s.threads);
  const threadId = useChatV2Store((s) => s.threadId);
  const { openThread, newChat, deleteAll, deleteCurrent } = useChatV2Store.getState();

  const run = async (fn: () => Promise<{ ok: boolean; message?: string }>, retry: () => void) => {
    const r = await fn();
    if (r.ok) { onClose(); return; }
    Alert.alert('Not deleted', r.message ?? 'Please try again.', [
      { text: 'Close', style: 'cancel' }, { text: 'Retry', onPress: retry },
    ]);
  };
  const delThis = () =>
    Alert.alert(DELETE_THIS_TITLE, DELETE_THIS_BODY, [
      { text: 'Cancel', style: 'cancel' },
      { text: 'Delete this chat', style: 'destructive', onPress: () => run(deleteCurrent, delThis) },
    ]);
  const delAll = () =>
    Alert.alert(DELETE_ALL_TITLE, DELETE_ALL_BODY, [
      { text: 'Cancel', style: 'cancel' },
      { text: 'Delete all chats', style: 'destructive', onPress: () => run(deleteAll, delAll) },
    ]);

  return (
    <Modal visible={visible} animationType="slide" onRequestClose={onClose}>
      <SafeAreaView style={styles.modalWrap} edges={['top', 'bottom']}>
        <View style={styles.modalHead}>
          <Text style={styles.headerTitle} accessibilityRole="header">Chats</Text>
          <Pressable onPress={onClose} style={styles.headerBtn} accessibilityRole="button" accessibilityLabel="Close chats">
            <IconSymbol name="xmark" size={18} color={tokens.textPrimary} />
          </Pressable>
        </View>
        <Pressable
          onPress={() => { newChat(); onClose(); }}
          style={[styles.threadRow, { flexDirection: 'row', alignItems: 'center', gap: 10 }]}
          accessibilityRole="button"
          accessibilityLabel="New chat"
        >
          <IconSymbol name="plus" size={20} color={tokens.accent} />
          <Text style={[styles.threadTitle, { color: tokens.accent, fontWeight: '700' }]}>New chat</Text>
        </Pressable>
        <FlatList
          data={threads}
          keyExtractor={(t) => t.id}
          ListEmptyComponent={<Text style={[styles.para, { padding: 20 }]}>No saved chats yet.</Text>}
          renderItem={({ item }) => (
            <Pressable
              onPress={() => { void openThread(item.id); onClose(); }}
              style={({ pressed }) => [styles.threadRow, pressed && styles.pressed]}
              accessibilityRole="button"
              accessibilityState={{ selected: item.id === threadId }}
              accessibilityLabel={`${item.title || 'Untitled chat'}, last active ${formatAsOf(item.last_active_at) ?? ''}`}
            >
              <Text style={[styles.threadTitle, item.id === threadId && styles.bold]} numberOfLines={2}>
                {item.title || 'Untitled chat'}
              </Text>
              <Text style={styles.threadSub}>Last active {formatAsOf(item.last_active_at) ?? ''}</Text>
            </Pressable>
          )}
        />
        <View style={{ borderTopWidth: 1, borderTopColor: tokens.dividerSubtle }}>
          <Pressable onPress={() => { onClose(); onPrivacy(); }} style={styles.dangerBtn} accessibilityRole="button">
            <Text style={styles.optionLabel}>Privacy</Text>
          </Pressable>
          {threadId ? (
            <Pressable onPress={delThis} style={styles.dangerBtn} accessibilityRole="button">
              <Text style={styles.dangerText}>Delete this chat</Text>
            </Pressable>
          ) : null}
          <Pressable onPress={delAll} style={styles.dangerBtn} accessibilityRole="button">
            <Text style={styles.dangerText}>Delete all chats</Text>
          </Pressable>
        </View>
      </SafeAreaView>
    </Modal>
  );
}
