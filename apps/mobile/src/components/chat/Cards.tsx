import { useRef, useState } from 'react';
import { Pressable, Text, TextInput, View } from 'react-native';
import type { UiMessage } from '../../store/chatV2Store';
import type { ChatStyles } from './chatStyles';
import { isDestructiveAction, isExpired } from '../../chat/format';
import { useFocusWhenFresh } from './useScreenReader';
import { CANCEL_LABEL, CARD_EXPIRED, CONFIRM_EXPIRED, CONFIRM_LABEL } from '../../chat/copy';
import type { ThemeTokens } from '../../theme/tokens';

export function ChoicesCard({
  msg, styles, tokens, onChoose, onFreeText,
}: {
  msg: UiMessage; styles: ChatStyles; tokens: ThemeTokens;
  onChoose: (optionId: string, label: string) => void; onFreeText: (text: string) => void;
}) {
  const [typed, setTyped] = useState('');
  const c = msg.choices!;
  const expired = msg.expired || isExpired(c.expires_at);
  const locked = !!msg.resolved || !!msg.note || msg.busy || expired;
  const ref = useRef<View>(null);
  useFocusWhenFresh(ref, msg.fresh, !locked);
  return (
    <View ref={ref} accessible={false} style={styles.card} accessibilityLabel={`Question: ${c.prompt}`}>
      <Text style={styles.cardTitle}>{c.prompt}</Text>
      {c.options.map((o) => (
        <Pressable
          key={o.id}
          disabled={locked}
          onPress={() => onChoose(o.id, o.label)}
          accessibilityRole="button"
          accessibilityLabel={o.sublabel ? `${o.label}, ${o.sublabel}` : o.label}
          accessibilityState={{ disabled: locked, selected: msg.resolved === o.label }}
          style={({ pressed }) => [styles.optionRow, locked && msg.resolved !== o.label && styles.disabled, pressed && styles.pressed]}
        >
          <Text style={[styles.optionLabel, msg.resolved === o.label && styles.bold]}>{o.label}</Text>
          {o.sublabel ? <Text style={styles.optionSub}>{o.sublabel}</Text> : null}
        </Pressable>
      ))}
      {c.allow_free_text && !locked ? (
        <View style={{ marginTop: 8 }}>
          <TextInput
            style={styles.input}
            value={typed}
            onChangeText={setTyped}
            placeholder="Type instead"
            placeholderTextColor={tokens.textSecondary}
            accessibilityLabel="Type your own answer"
            maxLength={2000}
            returnKeyType="send"
            onSubmitEditing={() => typed.trim() && onFreeText(typed)}
          />
        </View>
      ) : null}
      {expired && !msg.resolved ? <Text style={styles.cardNote}>{CARD_EXPIRED}</Text> : null}
      {msg.note ? <Text style={styles.cardNote}>{msg.note}</Text> : null}
      {msg.resolved && !c.options.some((o) => o.label === msg.resolved) ? (
        <Text style={styles.cardNote}>{`You answered: ${msg.resolved}`}</Text>
      ) : null}
    </View>
  );
}

export function ConfirmCard({
  msg, styles, onDecide,
}: { msg: UiMessage; styles: ChatStyles; onDecide: (d: 'confirm' | 'cancel') => void }) {
  const c = msg.confirm!;
  const expired = msg.expired || isExpired(c.expires_at);
  const locked = !!msg.resolved || !!msg.note || msg.busy || expired;
  const destructive = isDestructiveAction(c.action_type);
  const ref = useRef<View>(null);
  useFocusWhenFresh(ref, msg.fresh, !locked);
  return (
    <View ref={ref} accessible={false} style={styles.card} accessibilityLabel={`Please confirm: ${c.summary}`}>
      {/* The summary and fields are shown exactly as received from the server. */}
      <Text style={styles.cardTitle}>{c.summary}</Text>
      {(c.fields ?? []).map((f, i) => (
        <View key={i} style={styles.fieldRow}>
          <Text style={styles.fieldLabel}>{f.label}</Text>
          <Text style={styles.fieldValue}>{f.value}</Text>
        </View>
      ))}
      {msg.resolved ? (
        <Text style={styles.cardNote}>{msg.resolved}</Text>
      ) : msg.note ? (
        <Text style={styles.cardNote}>{msg.note}</Text>
      ) : expired ? (
        <Text style={styles.cardNote}>{CONFIRM_EXPIRED}</Text>
      ) : (
        <View style={styles.buttonRow}>
          <Pressable
            disabled={locked}
            onPress={() => onDecide('cancel')}
            accessibilityRole="button"
            accessibilityLabel={CANCEL_LABEL}
            accessibilityState={{ disabled: locked }}
            style={({ pressed }) => [styles.secondaryBtn, locked && styles.disabled, pressed && styles.pressed]}
          >
            <Text style={styles.secondaryText}>{CANCEL_LABEL}</Text>
          </Pressable>
          <Pressable
            disabled={locked}
            onPress={() => onDecide('confirm')}
            accessibilityRole="button"
            accessibilityLabel={CONFIRM_LABEL}
            accessibilityState={{ disabled: locked }}
            style={({ pressed }) => [
              destructive ? styles.dangerBtnBox : styles.primaryBtn, locked && styles.disabled, pressed && styles.pressed,
            ]}
          >
            <Text style={destructive ? styles.dangerText : styles.primaryText}>{CONFIRM_LABEL}</Text>
          </Pressable>
        </View>
      )}
    </View>
  );
}
