import { Pressable, Text, View } from 'react-native';
import { useState } from 'react';
import type { UiMessage } from '../../store/chatV2Store';
import { Markdown } from './Markdown';
import { StatusIndicator } from './StatusIndicator';
import { ChoicesCard, ConfirmCard } from './Cards';
import { FeedbackSheet } from './FeedbackSheet';
import { IconSymbol } from '../../../components/ui/IconSymbol';
import type { ChatStyles } from './chatStyles';
import type { ThemeTokens } from '../../theme/tokens';
import { formatAsOf } from '../../chat/format';
import { FEEDBACK_FAILED, FEEDBACK_THANKS, STOPPED_NOTE } from '../../chat/copy';

interface Props {
  msg: UiMessage;
  styles: ChatStyles;
  tokens: ThemeTokens;
  statusLine: string | null;
  onChoose: (cardId: string, optionId: string, label: string) => void;
  onFreeText: (cardId: string, text: string) => void;
  onDecide: (cardId: string, d: 'confirm' | 'cancel') => void;
  onRate: (serverId: string, rating: 'up' | 'down', code?: string, text?: string) => Promise<boolean>;
}

export function MessageItem({ msg, styles, tokens, statusLine, onChoose, onFreeText, onDecide, onRate }: Props) {
  const [sheet, setSheet] = useState(false);
  const [toast, setToast] = useState<string | null>(null);

  if (msg.role === 'user') {
    return (
      <View style={[styles.row, styles.userRow]}>
        <View style={styles.userBubble}>
          <Text style={styles.userText} accessibilityLabel={`You said: ${msg.content}`}>{msg.content}</Text>
        </View>
      </View>
    );
  }
  if (msg.kind === 'choices' && msg.choices) {
    return <ChoicesCard msg={msg} styles={styles} tokens={tokens} onChoose={(id, l) => onChoose(msg.id, id, l)} onFreeText={(t) => onFreeText(msg.id, t)} />;
  }
  if (msg.kind === 'confirm' && msg.confirm) {
    return <ConfirmCard msg={msg} styles={styles} onDecide={(d) => onDecide(msg.id, d)} />;
  }

  const waiting = msg.streaming && msg.content === '';
  const asOf = formatAsOf(msg.dataAsOf);
  const canRate = !!msg.serverId && !msg.streaming && msg.content !== '';
  const rate = async (r: 'up' | 'down', code?: string, text?: string) => {
    const ok = await onRate(msg.serverId!, r, code, text);
    setToast(ok ? FEEDBACK_THANKS : FEEDBACK_FAILED);
  };

  return (
    <View style={styles.row}>
      {waiting ? (
        <StatusIndicator label={statusLine} styles={styles} />
      ) : (
        <>
          <Markdown text={msg.content} styles={styles} />
          {msg.streaming && statusLine ? <StatusIndicator label={statusLine} styles={styles} /> : null}
          {msg.stopped ? <Text style={styles.stopped}>{STOPPED_NOTE}</Text> : null}
          {asOf && !msg.streaming ? <Text style={styles.caption}>Data as of {asOf}</Text> : null}
          {msg.dataGaps && msg.dataGaps.length > 0 && !msg.streaming ? (
            <Text style={styles.caption}>Not available: {msg.dataGaps.join(', ')}</Text>
          ) : null}
          {canRate ? (
            <View style={styles.feedbackRow}>
              <Pressable
                style={styles.iconBtn}
                onPress={() => { void rate('up'); }}
                accessibilityRole="button"
                accessibilityLabel="Good answer"
                accessibilityState={{ selected: msg.feedback === 'up' }}
              >
                <IconSymbol name={msg.feedback === 'up' ? 'hand.thumbsup.fill' : 'hand.thumbsup'} size={20} color={msg.feedback === 'up' ? tokens.accent : tokens.textSecondary} />
              </Pressable>
              <Pressable
                style={styles.iconBtn}
                onPress={() => setSheet(true)}
                accessibilityRole="button"
                accessibilityLabel="Bad answer"
                accessibilityState={{ selected: msg.feedback === 'down' }}
              >
                <IconSymbol name={msg.feedback === 'down' ? 'hand.thumbsdown.fill' : 'hand.thumbsdown'} size={20} color={msg.feedback === 'down' ? tokens.accent : tokens.textSecondary} />
              </Pressable>
              {toast ? <Text style={styles.thanks} accessibilityLiveRegion="polite">{toast}</Text> : null}
            </View>
          ) : null}
        </>
      )}
      <FeedbackSheet
        visible={sheet}
        styles={styles}
        tokens={tokens}
        onClose={() => setSheet(false)}
        onSubmit={(code, text) => { setSheet(false); void rate('down', code, text); }}
      />
    </View>
  );
}
