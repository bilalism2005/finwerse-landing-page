import { Pressable, Text, View } from 'react-native';
import * as WebBrowser from 'expo-web-browser';
import type { Block } from '../../../chat/types';
import { formatAsOf } from '../../../chat/format';
import { linkDomain } from '../../../chat/markdown';
import { safeHttpsUrl, toneView } from '../../../chat/blocks';
import { BlockFrame, Decor } from './common';
import type { BlockCtx } from './common';

/** Headlines are plain text (never markdown or HTML); a link opens in the in-app browser, https only. */
export function NewsList({ block, ctx, focus }: { block: Block; ctx: BlockCtx; focus?: boolean }) {
  const { styles: s, tokens } = ctx;
  const items: any[] = block.data.items;
  return (
    <BlockFrame block={block} ctx={ctx} merge={false} focus={focus}>
      {items.map((it, i) => {
        const tone = toneView(it.tone, it.tone_label);
        const color = tone.kind === 'positive' ? tokens.positive : tone.kind === 'negative' ? tokens.negative : tokens.textSecondary;
        const url = safeHttpsUrl(it.url);
        const meta = [formatAsOf(it.date), typeof it.source === 'string' ? it.source : ''].filter(Boolean).join(' \u00B7 ');
        return (
          <View key={`${i}-${it.headline}`} style={[s.row, i === 0 && s.rowFirst]}>
            <Decor>
              <Text style={s.rowLabel}>{it.headline}</Text>
              {meta ? <Text style={s.rowSub}>{meta}</Text> : null}
              <View style={[s.tone, { borderColor: color, marginTop: 6 }]}>
                <Text style={[s.pillSmallText, { color }]}>{tone.word}</Text>
              </View>
            </Decor>
            {url ? (
              <Pressable
                style={s.linkBtn}
                onPress={() => { void WebBrowser.openBrowserAsync(url); }}
                accessibilityRole="link"
                accessibilityLabel={`Read article from ${linkDomain(url)}: ${it.headline}`}
              >
                <Text style={s.linkText}>Read article ({linkDomain(url)})</Text>
              </Pressable>
            ) : null}
          </View>
        );
      })}
    </BlockFrame>
  );
}
