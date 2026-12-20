import { Text, View, ScrollView } from 'react-native';
import * as WebBrowser from 'expo-web-browser';
import { linkDomain, parseMarkdown } from '../../chat/markdown';
import type { Inline } from '../../chat/markdown';
import type { ChatStyles } from './chatStyles';

function Spans({ items, styles }: { items: Inline[]; styles: ChatStyles }) {
  return (
    <>
      {items.map((it, i) => {
        switch (it.t) {
          case 'bold': return <Text key={i} style={styles.bold}>{it.text}</Text>;
          case 'italic': return <Text key={i} style={styles.italic}>{it.text}</Text>;
          case 'code': return <Text key={i} style={styles.code}>{it.text}</Text>;
          case 'link':
            return (
              <Text
                key={i}
                style={styles.link}
                accessibilityRole="link"
                accessibilityLabel={`${it.text}, link to ${linkDomain(it.url)}`}
                onPress={() => { void WebBrowser.openBrowserAsync(it.url); }}
              >
                {it.text} ({linkDomain(it.url)})
              </Text>
            );
          default: return <Text key={i}>{it.text}</Text>;
        }
      })}
    </>
  );
}

const HEADING_SIZE = [20, 18, 17, 16, 16, 16];

export function Markdown({ text, styles }: { text: string; styles: ChatStyles }) {
  const blocks = parseMarkdown(text);
  return (
    <View>
      {blocks.map((b, i) => {
        if (b.t === 'h') {
          return (
            <Text key={i} accessibilityRole="header" style={[styles.botText, styles.h, { fontSize: HEADING_SIZE[b.level - 1] ?? 16 }]}>
              <Spans items={b.inline} styles={styles} />
            </Text>
          );
        }
        if (b.t === 'li') {
          return (
            <View key={i} style={styles.liRow}>
              <Text style={styles.liMarker}>{b.marker}</Text>
              <Text style={[styles.botText, { flex: 1 }]}><Spans items={b.inline} styles={styles} /></Text>
            </View>
          );
        }
        if (b.t === 'table') {
          return (
            <ScrollView key={i} horizontal style={{ marginVertical: 6 }} showsHorizontalScrollIndicator>
              <View>
                <View style={{ flexDirection: 'row' }}>
                  {b.header.map((c, j) => (
                    <View key={j} style={[styles.tableCell, styles.tableHead]}>
                      <Text style={[styles.botText, styles.bold, { fontSize: 14 }]}><Spans items={c} styles={styles} /></Text>
                    </View>
                  ))}
                </View>
                {b.rows.map((r, ri) => (
                  <View key={ri} style={{ flexDirection: 'row' }}>
                    {r.map((c, j) => (
                      <View key={j} style={styles.tableCell}>
                        <Text style={[styles.botText, { fontSize: 14 }]}><Spans items={c} styles={styles} /></Text>
                      </View>
                    ))}
                  </View>
                ))}
              </View>
            </ScrollView>
          );
        }
        return (
          <Text key={i} style={[styles.botText, { marginBottom: 8 }]}>
            <Spans items={b.inline} styles={styles} />
          </Text>
        );
      })}
    </View>
  );
}
