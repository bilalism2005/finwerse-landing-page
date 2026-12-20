import { Text, View, ScrollView } from 'react-native';
import type { Block } from '../../chat/markdown';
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

const plainText = (items: Inline[]) => items.map((x) => x.text).join('').replace(/\s+/g, ' ').trim();
const WIDE = 4; // more columns than this scroll sideways instead of squeezing into the bubble

function Table({ block, styles }: { block: Extract<Block, { t: 'table' }>; styles: ChatStyles }) {
  const wide = block.header.length > WIDE;
  const heads = block.header.map(plainText);
  const cell = (c: Inline[], j: number, head: boolean) => (
    <View key={j} style={[styles.tableCell, head && styles.tableHead, wide ? { width: 120 } : { flex: 1, minWidth: 0 }]}>
      <Text style={[styles.botText, head && styles.bold, { fontSize: 14 }]}><Spans items={c} styles={styles} /></Text>
    </View>
  );
  const grid = (
    <View style={wide ? undefined : { width: '100%' }}>
      <View style={{ flexDirection: 'row' }} accessible accessibilityLabel={`Columns: ${heads.join(', ')}`}>
        {block.header.map((c, j) => cell(c, j, true))}
      </View>
      {block.rows.map((r, ri) => (
        <View
          key={ri}
          style={{ flexDirection: 'row' }}
          accessible
          accessibilityLabel={`Row ${ri + 1}: ${r.map((c, j) => `${heads[j] || `column ${j + 1}`}: ${plainText(c)}`).join(', ')}`}
        >
          {r.map((c, j) => cell(c, j, false))}
        </View>
      ))}
    </View>
  );
  return (
    <View style={{ marginVertical: 6 }}>
      {wide ? (
        <>
          <ScrollView horizontal showsHorizontalScrollIndicator persistentScrollbar>{grid}</ScrollView>
          <Text style={styles.caption} importantForAccessibility="no">Swipe sideways to see all columns</Text>
        </>
      ) : grid}
    </View>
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
        if (b.t === 'table') return <Table key={i} block={b} styles={styles} />;
        return (
          <Text key={i} style={[styles.botText, { marginBottom: 8 }]}>
            <Spans items={b.inline} styles={styles} />
          </Text>
        );
      })}
    </View>
  );
}
