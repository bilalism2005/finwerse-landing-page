import { KeyboardAvoidingView, Modal, Platform, Pressable, Text, TextInput, View } from 'react-native';
import { SheetEnter } from '../../../components/ui/SheetEnter';
import { useState } from 'react';
import type { ChatStyles } from './chatStyles';
import type { ThemeTokens } from '../../theme/tokens';
import { FEEDBACK_REASONS } from '../../chat/copy';

export function FeedbackSheet({
  visible, styles, tokens, onSubmit, onClose,
}: {
  visible: boolean; styles: ChatStyles; tokens: ThemeTokens;
  onSubmit: (reasonCode?: string, reasonText?: string) => void; onClose: () => void;
}) {
  const [code, setCode] = useState<string | undefined>();
  const [text, setText] = useState('');
  return (
    <Modal visible={visible} transparent animationType="fade" onRequestClose={onClose}>
      {/* The modal covers the whole screen, so no offset is needed to keep the note field above the keyboard. */}
      <KeyboardAvoidingView style={styles.backdrop} behavior={Platform.OS === 'ios' ? 'padding' : 'height'}>
        <SheetEnter style={styles.sheet} accessibilityViewIsModal>
          <Text style={styles.cardTitle} accessibilityRole="header">What went wrong?</Text>
          {FEEDBACK_REASONS.map((r) => (
            <Pressable
              key={r.code}
              onPress={() => setCode(r.code)}
              accessibilityRole="radio"
              accessibilityState={{ selected: code === r.code }}
              style={styles.reasonRow}
            >
              <Text style={[styles.optionLabel, code === r.code && styles.bold]}>
                {code === r.code ? '● ' : '○ '}{r.label}
              </Text>
            </Pressable>
          ))}
          <TextInput
            style={[styles.input, { marginTop: 8 }]}
            value={text}
            onChangeText={setText}
            placeholder="Add a short note (optional)"
            placeholderTextColor={tokens.textSecondary}
            maxLength={500}
            accessibilityLabel="Optional note"
          />
          <View style={styles.buttonRow}>
            <Pressable onPress={() => { setCode(undefined); setText(''); onClose(); }} accessibilityRole="button" style={styles.secondaryBtn}>
              <Text style={styles.secondaryText}>Cancel</Text>
            </Pressable>
            <Pressable
              onPress={() => { onSubmit(code, text.trim() || undefined); setCode(undefined); setText(''); }}
              accessibilityRole="button"
              style={styles.primaryBtn}
            >
              <Text style={styles.primaryText}>Send</Text>
            </Pressable>
          </View>
        </SheetEnter>
      </KeyboardAvoidingView>
    </Modal>
  );
}
