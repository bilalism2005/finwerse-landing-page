import { useEffect, useMemo, useRef, useState } from 'react';
import {
  ActivityIndicator, FlatList, KeyboardAvoidingView, Platform, Pressable, Text, TextInput, View,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useChatV2Store } from '../../store/chatV2Store';
import { latestAssistantId } from '../../chat/store';
import { useResolvedMode, useThemeTokens } from '../../store/themeStore';
import { IconSymbol } from '../../../components/ui/IconSymbol';
import { createChatStyles } from './chatStyles';
import { isNearBottom, previousStart, shouldStick } from '../../chat/scroll';
import { MessageItem } from './MessageItem';
import { StatusIndicator } from './StatusIndicator';
import { useAnnounceReplies } from './useScreenReader';
import { NoticeScreen } from './NoticeScreen';
import { ThreadsModal } from './ThreadsModal';
import { useReduceMotion } from './useReduceMotion';
import {
  COMPOSER_PLACEHOLDER, COUNTER_THRESHOLD, EMPTY_HELP, EMPTY_TITLE, FOOTER_DISCLAIMER, HEADER_SUBTITLE,
  HEADER_TITLE, MAX_MESSAGE_CHARS, SUGGESTIONS,
} from '../../chat/copy';
import { useAskPrefill } from '../../chat/useAskPrefill';

export function ChatV2Screen() {
  const tokens = useThemeTokens();
  const mode = useResolvedMode();
  const styles = useMemo(() => createChatStyles(tokens), [tokens]);
  const s = useChatV2Store();
  const [text, setText] = useState('');
  useAskPrefill(text, setText);   // one-time `ask` route parameter fills the box, never sends (ask-ai-chatbot.md K2)
  const [threadsOpen, setThreadsOpen] = useState(false);
  const [privacyOpen, setPrivacyOpen] = useState(false);
  const listRef = useRef<FlatList>(null);
  const kavRef = useRef<View>(null);
  const [kbOffset, setKbOffset] = useState(0);
  useAnnounceReplies(s.messages, s.streaming);

  useEffect(() => { void useChatV2Store.getState().init(); }, []);

  // Keep the newest message in view (bug 2026-12-22: the chat opened and answered "scrolled up a bit").
  // Scrolling only on content-size changes missed the list getting SHORTER (keyboard, composer, error bar on
  // Android) and FlatList's first jump landing on estimated row heights. Now: pinned while the reader is at the
  // bottom, re-pinned on a new chat or a sent message, and the jump is repeated once layout has settled.
  const pinned = useRef(true);
  const toEnd = () => {
    listRef.current?.scrollToEnd({ animated: false });
    requestAnimationFrame(() => listRef.current?.scrollToEnd({ animated: false }));
  };
  const stickIfPinned = () => { if (pinned.current) toEnd(); };

  // Jump buttons while scrolling (owner 2026-12-23, "like Claude"): a small ↑ takes the reader to the start of the message above
  // the top of the screen (the most recent message's start first), a small ↓ to the bottom. They show while the reader scrolls,
  // and fade after a short pause once back at the bottom.
  const reduceMotion = useReduceMotion();       // design review 2026-12-23: the jumps do not animate with Reduce Motion on
  const scrollY = useRef(0);
  const starts = useRef<Record<number, number>>({});
  const [nav, setNav] = useState<{ up: boolean; down: boolean }>({ up: false, down: false });
  const hideTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const Cell = useMemo(() => function Cell({ index, style, onLayout, children, ...rest }: any) {
    return (
      <View {...rest} style={style} onLayout={(e) => { starts.current[index] = e.nativeEvent.layout.y; onLayout?.(e); }}>
        {children}
      </View>
    );
  }, []);
  const jumpUp = () => {
    const y = previousStart(Object.values(starts.current), scrollY.current);
    pinned.current = false;
    listRef.current?.scrollToOffset({ offset: Math.max(0, y - 8), animated: !reduceMotion });
  };
  const jumpDown = () => {
    pinned.current = true;
    listRef.current?.scrollToEnd({ animated: !reduceMotion });
  };
  const lastUserId = [...s.messages].reverse().find((m) => m.role === 'user')?.id;
  const seen = useRef<{ thread: string | null; user?: string }>({ thread: null });
  useEffect(() => {
    const threadChanged = seen.current.thread !== s.threadId;
    const newUserMessage = !!lastUserId && seen.current.user !== lastUserId;
    seen.current = { thread: s.threadId, user: lastUserId };
    if (shouldStick({ pinned: pinned.current, threadChanged, newUserMessage })) {
      pinned.current = true;
      toEnd();
      const t = setTimeout(toEnd, 250);            // after the blocks and cards have measured themselves
      return () => clearTimeout(t);
    }
    return undefined;
  }, [s.threadId, lastUserId, s.messages.length]);

  const busy = s.streaming;
  const last = s.messages[s.messages.length - 1];
  // No empty bubble is created before the first token, so the "thinking" row lives here.
  const lastHasBody = !!last && (last.content !== '' || !!(last.blocks && last.blocks.length));
  const showThinking = s.streaming && !(last && last.role === 'assistant' && last.kind === 'text' && last.streaming && lastHasBody);
  const latestAssistant = latestAssistantId(s.messages);
  const canSend = text.trim().length > 0 && !busy;
  const send = (t: string) => {
    if (!t.trim() || busy) return;
    setText('');
    void s.sendMessage(t);
  };

  if (!s.consentLoaded && s.loading) {
    return (
      <SafeAreaView style={styles.flex} edges={['top']}>
        <View style={styles.empty}><ActivityIndicator color={tokens.accent} accessibilityLabel="Loading Ask AI" /></View>
      </SafeAreaView>
    );
  }
  if (s.initFailed && !s.consent) {
    return (
      <SafeAreaView style={styles.flex} edges={['top']}>
        <View style={styles.empty}>
          <Text style={styles.emptyTitle} accessibilityRole="header">Couldn't load Ask AI</Text>
          <Text style={styles.emptyHelp}>{s.error?.message ?? 'Please check your connection and try again.'}</Text>
          <Pressable
            style={[styles.secondaryBtn, { flex: 0 }]}
            accessibilityRole="button"
            accessibilityLabel="Retry"
            onPress={() => void s.reinit()}
          >
            <Text style={styles.secondaryText}>Retry</Text>
          </Pressable>
        </View>
      </SafeAreaView>
    );
  }
  if (s.unavailable && s.messages.length === 0) {
    return (
      <SafeAreaView style={styles.flex} edges={['top']}>
        <View style={styles.empty}>
          <Text style={styles.emptyTitle} accessibilityRole="header">Ask AI isn't available right now</Text>
          <Text style={styles.emptyHelp}>Please try again later. If this keeps happening, update the app.</Text>
          <Pressable
            style={[styles.secondaryBtn, { flex: 0 }]}
            accessibilityRole="button"
            onPress={() => void s.reinit()}
          >
            <Text style={styles.secondaryText}>Try again</Text>
          </Pressable>
        </View>
      </SafeAreaView>
    );
  }
  if (s.noticeRequired) return <NoticeScreen mode="gate" styles={styles} tokens={tokens} />;

  const remaining = MAX_MESSAGE_CHARS - text.length;
  // The offset is where this view starts on screen (measured), not a guessed constant.
  const kbProps = Platform.OS === 'ios'
    ? { behavior: 'padding' as const, keyboardVerticalOffset: kbOffset }
    : { behavior: 'height' as const };

  return (
    <View
      ref={kavRef}
      style={styles.flex}
      onLayout={() => kavRef.current?.measureInWindow((_x, y) => setKbOffset(Math.max(0, Math.round(y))))}
    >
    <KeyboardAvoidingView style={styles.flex} {...kbProps}>
      <SafeAreaView style={styles.flex} edges={['top']}>
        <View style={styles.header}>
          <View style={styles.headerText}>
            <Text style={styles.headerTitle} accessibilityRole="header">{HEADER_TITLE}</Text>
            <Text style={styles.headerSub}>{HEADER_SUBTITLE}</Text>
          </View>
          <Pressable
            onPress={() => setThreadsOpen(true)}
            style={({ pressed }) => [styles.headerBtn, pressed && styles.pressed]}
            accessibilityRole="button"
            accessibilityLabel="Chats"
            accessibilityHint="Opens your chat list, new chat and delete options"
          >
            <IconSymbol name="list.bullet" size={18} color={tokens.textPrimary} />
            <Text style={styles.headerBtnText}>Chats</Text>
          </Pressable>
        </View>

        {s.loading ? (
          <View style={styles.empty}><ActivityIndicator color={tokens.accent} accessibilityLabel="Loading your chat" /></View>
        ) : s.messages.length === 0 ? (
          <View style={styles.empty}>
            <Text style={styles.emptyTitle} accessibilityRole="header">{EMPTY_TITLE}</Text>
            <Text style={styles.emptyHelp}>{EMPTY_HELP}</Text>
            <View style={styles.chipWrap}>
              {SUGGESTIONS.map((q) => (
                <Pressable
                  key={q}
                  onPress={() => send(q)}
                  style={({ pressed }) => [styles.chip, pressed && styles.pressed]}
                  accessibilityRole="button"
                  accessibilityLabel={`Ask: ${q}`}
                >
                  <Text style={styles.chipText}>{q}</Text>
                </Pressable>
              ))}
            </View>
          </View>
        ) : (
          <View style={styles.flex}>
          <FlatList
            ref={listRef}
            CellRendererComponent={Cell}
            data={s.messages}
            keyExtractor={(m) => m.id}
            contentContainerStyle={styles.list}
            keyboardShouldPersistTaps="handled"
            keyboardDismissMode="interactive"
            ListFooterComponent={showThinking ? (
              <View style={styles.row}><StatusIndicator label={s.statusLine} styles={styles} /></View>
            ) : null}
            initialNumToRender={Math.min(s.messages.length, 40)}
            onContentSizeChange={stickIfPinned}
            onLayout={stickIfPinned}
            onScroll={(e) => {
              const { contentOffset, layoutMeasurement, contentSize } = e.nativeEvent;
              pinned.current = isNearBottom(contentOffset.y, layoutMeasurement.height, contentSize.height);
              scrollY.current = contentOffset.y;
              const scrollable = contentSize.height > layoutMeasurement.height + 40;
              setNav({ up: scrollable && contentOffset.y > 24, down: scrollable && !pinned.current });
              if (hideTimer.current) clearTimeout(hideTimer.current);
              hideTimer.current = setTimeout(() => setNav((n) => (pinned.current ? { up: false, down: false } : n)), 2000);
            }}
            scrollEventThrottle={100}
            renderItem={({ item }) => (
              <MessageItem
                msg={item}
                styles={styles}
                tokens={tokens}
                statusLine={s.statusLine}
                onChoose={(id, opt, label) => void s.chooseOption(id, opt, label)}
                onFreeText={(id, t) => void s.answerFreeText(id, t)}
                onDecide={(id, d) => void s.decide(id, d)}
                onRate={s.rate}
                mode={mode}
                isLatest={item.id === latestAssistant}
                busy={busy}
                onChip={(id, chipId) => void s.tapChip(id, chipId)}
              />
            )}
          />
          {nav.up || nav.down ? (
            <View style={styles.jumpBar} pointerEvents="box-none">
              {nav.up ? (
                <Pressable onPress={jumpUp} style={styles.jumpBtn} hitSlop={8} accessibilityRole="button" accessibilityLabel="Go to the start of the previous message">
                  <IconSymbol name="arrow.up" size={18} color={tokens.textSecondary} />
                </Pressable>
              ) : null}
              {nav.down ? (
                <Pressable onPress={jumpDown} style={styles.jumpBtn} hitSlop={8} accessibilityRole="button" accessibilityLabel="Go to the latest message">
                  <IconSymbol name="arrow.down" size={18} color={tokens.textSecondary} />
                </Pressable>
              ) : null}
            </View>
          ) : null}
          </View>
        )}

        {s.error ? (
          <View style={styles.errorBar} accessibilityLiveRegion="assertive">
            <Text style={styles.errorText}>{s.error.message}</Text>
            {s.error.retryable ? (
              <Pressable onPress={() => void s.retry()} style={styles.errorBtn} accessibilityRole="button" accessibilityLabel="Retry">
                <Text style={styles.errorBtnText}>Retry</Text>
              </Pressable>
            ) : null}
            <Pressable onPress={s.dismissError} style={styles.errorBtn} accessibilityRole="button" accessibilityLabel="Dismiss error">
              <IconSymbol name="xmark" size={18} color={tokens.textSecondary} />
            </Pressable>
          </View>
        ) : null}

        {remaining <= COUNTER_THRESHOLD ? (
          <Text style={styles.counter} accessibilityLiveRegion="polite">{remaining} characters left</Text>
        ) : null}
        <View style={styles.composer}>
          <TextInput
            style={styles.composerInput}
            placeholder={COMPOSER_PLACEHOLDER}
            placeholderTextColor={tokens.textSecondary}
            value={text}
            onChangeText={setText}
            multiline
            maxLength={MAX_MESSAGE_CHARS}
            editable={!busy}
            keyboardAppearance={mode === 'light' ? 'light' : 'dark'}
            accessibilityLabel="Message"
          />
          {busy ? (
            <Pressable
              onPress={s.stop}
              style={({ pressed }) => [styles.sendBtn, pressed && styles.pressed]}
              accessibilityRole="button"
              accessibilityLabel="Stop"
            >
              <IconSymbol name="stop.fill" size={20} color={tokens.onAccent} />
            </Pressable>
          ) : (
            <Pressable
              onPress={() => send(text)}
              disabled={!canSend}
              style={({ pressed }) => [styles.sendBtn, !canSend && styles.sendBtnOff, pressed && canSend && styles.pressed]}
              accessibilityRole="button"
              accessibilityLabel="Send message"
              accessibilityState={{ disabled: !canSend }}
            >
              <IconSymbol name="arrow.up" size={20} color={canSend ? tokens.onAccent : tokens.textSecondary} />
            </Pressable>
          )}
        </View>
        <Text style={styles.footer}>{FOOTER_DISCLAIMER}</Text>

        <ThreadsModal
          visible={threadsOpen}
          styles={styles}
          tokens={tokens}
          onClose={() => setThreadsOpen(false)}
          onPrivacy={() => setPrivacyOpen(true)}
        />
        {privacyOpen ? (
          <View style={{ position: 'absolute', top: 0, bottom: 0, left: 0, right: 0, backgroundColor: tokens.canvas }}>
            <NoticeScreen mode="privacy" styles={styles} tokens={tokens} onClose={() => setPrivacyOpen(false)} />
          </View>
        ) : null}
      </SafeAreaView>
    </KeyboardAvoidingView>
    </View>
  );
}
