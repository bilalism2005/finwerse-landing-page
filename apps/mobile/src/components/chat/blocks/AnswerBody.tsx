import { useMemo } from 'react';
import { Text, View, useWindowDimensions } from 'react-native';
import type { UiMessage } from '../../../store/chatV2Store';
import type { ThemeTokens } from '../../../theme/tokens';
import type { ChatStyles } from '../chatStyles';
import { Markdown } from '../Markdown';
import { answerParts, chipState } from '../../../chat/blocks';
import { createBlockStyles } from './blockStyles';
import { BlockView } from './BlockView';
import { ChipsRow } from './ChipsRow';
import type { BlockCtx } from './common';

interface Props {
  msg: UiMessage;
  styles: ChatStyles;
  tokens: ThemeTokens;
  mode: 'dark' | 'light';
  /** This is the newest assistant message: the only one whose chips can be tapped. */
  isLatest: boolean;
  /** A turn is running. */
  busy: boolean;
  onChip: (chipId: string) => void;
}

/** v3 layout: summary, not-advice line, blocks (received order), what these mean, chips. */
export function AnswerBody({ msg, styles, tokens, mode, isLatest, busy, onChip }: Props) {
  const { width, fontScale } = useWindowDimensions();
  const bs = useMemo(() => createBlockStyles(tokens), [tokens]);
  // list padding 16 x 2 + card padding 14 x 2
  const ctx: BlockCtx = { tokens, mode, styles: bs, fontScale, contentWidth: width - 60, answerAsOf: msg.dataAsOf ?? null };
  const final = !msg.streaming;
  const p = answerParts(msg, final);
  const blocks = msg.blocks ?? [];
  const tradeCount = blocks.filter((b) => b.type === 'trade_card').length;
  const focusFirst = !!msg.fresh && final;
  const state = chipState({ isLatest, busy, hasServerId: !!msg.serverId });

  return (
    <View>
      {p.summary ? <Markdown text={p.summary} styles={styles} /> : null}
      {p.advice ? <Text style={bs.advice}>{p.advice}</Text> : null}
      {blocks.map((b, i) => (
        <BlockView key={b.id} block={b} ctx={ctx} focus={focusFirst && i === 0} collapsible={tradeCount > 1} />
      ))}
      {p.meaning ? (
        <>
          <Text style={bs.meaningHead} accessibilityRole="header">What this means</Text>
          <Markdown text={p.meaning} styles={styles} />
        </>
      ) : null}
      {p.limits ? <Text style={bs.limits}>{p.limits}</Text> : null}
      {final && msg.chips && msg.chips.length > 0 ? (
        <ChipsRow chips={msg.chips} state={state} styles={bs} onPress={onChip} />
      ) : null}
    </View>
  );
}
