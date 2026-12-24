// "Check connection" (owner report 2026-12-23: on mobile data the app sometimes loaded forever while the server got no request).
// One tap tests each hop from this phone and shows how long it took, so one screenshot says which step fails. Nothing is sent or saved.
import { useMemo, useState } from 'react';
import { ActivityIndicator, Pressable, ScrollView, StyleSheet, Text, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { useRouter } from 'expo-router';
import { fetch as expoFetch } from 'expo/fetch';
import * as Updates from 'expo-updates';
import { getSupabase, sessionQuick } from '@finwerse/shared';
import { apiClient, API_BASE_URL } from '../src/api/client';
import { IconSymbol } from '../components/ui/IconSymbol';
import { useThemeTokens } from '../src/store/themeStore';
import type { ThemeTokens } from '../src/theme/tokens';

const LIMIT_MS = 15_000;
const UPDATE_SERVER = 'https://u.expo.dev';

type Result = { name: string; ok: boolean; ms: number; detail: string };

async function timed(name: string, fn: () => Promise<string>): Promise<Result> {
  const t0 = Date.now();
  try {
    const detail = await Promise.race([
      fn(),
      new Promise<string>((_, rej) => setTimeout(() => rej(new Error(`no answer in ${LIMIT_MS / 1000} s`)), LIMIT_MS)),
    ]);
    return { name, ok: true, ms: Date.now() - t0, detail };
  } catch (e: any) {
    return { name, ok: false, ms: Date.now() - t0, detail: String(e?.message ?? e).slice(0, 80) };
  }
}

async function runChecks(): Promise<Result[]> {
  // One after the other, so each time is the hop's own time.
  const out: Result[] = [];
  out.push(await timed('Our server (direct)', async () => {
    const r = await expoFetch(`${API_BASE_URL}/`, { method: 'GET' });
    return `answered ${r.status}`;
  }));
  out.push(await timed('Our server (as the app asks)', async () => {
    const r = await apiClient.get('/');
    return `answered ${r.status}`;
  }));
  out.push(await timed('Your sign-in', async () => {
    const s = await sessionQuick();
    return s ? 'signed in' : 'no saved sign-in';
  }));
  out.push(await timed('Database', async () => {
    const { error } = await getSupabase().from('stock_scores').select('stock_symbol').limit(1);
    if (error) throw new Error(error.message);
    return 'answered';
  }));
  out.push(await timed('App update server', async () => {
    const r = await expoFetch(UPDATE_SERVER, { method: 'GET' });
    return `answered ${r.status}`;
  }));
  return out;
}

export default function ConnectionScreen() {
  const router = useRouter();
  const tokens = useThemeTokens();
  const styles = useMemo(() => createStyles(tokens), [tokens]);
  const [results, setResults] = useState<Result[] | null>(null);
  const [running, setRunning] = useState(false);
  const [at, setAt] = useState<string | null>(null);
  const updateId = Updates.updateId ? Updates.updateId.slice(0, 8) : 'built-in (no update yet)';
  const updateDate = Updates.createdAt ? Updates.createdAt.toLocaleString('en-IN') : '';

  const run = async () => {
    setRunning(true);
    setResults(null);
    const r = await runChecks();
    setResults(r);
    setAt(new Date().toLocaleTimeString('en-IN'));
    setRunning(false);
  };

  return (
    <SafeAreaView style={styles.container} edges={['top']}>
      <View style={styles.header}>
        <Pressable onPress={() => router.back()} style={styles.back} hitSlop={8} accessibilityRole="button" accessibilityLabel="Back">
          <IconSymbol name="chevron.left" size={20} color={tokens.textPrimary} />
        </Pressable>
        <Text style={styles.title}>Check connection</Text>
      </View>
      <ScrollView contentContainerStyle={styles.body}>
        <Text style={styles.note}>
          Tests each step the app needs, from this phone, and shows how long it took. If something keeps loading, run this and send a
          screenshot.
        </Text>
        <View style={styles.card}>
          <Text style={styles.label}>App update in use</Text>
          <Text style={styles.value}>{updateId}</Text>
          {updateDate ? <Text style={styles.sub}>{updateDate}</Text> : null}
        </View>
        <Pressable onPress={() => void run()} disabled={running} style={[styles.button, running && { opacity: 0.6 }]}
          accessibilityRole="button" accessibilityLabel="Run the connection check">
          {running ? <ActivityIndicator color={tokens.onAccent} /> : <Text style={styles.buttonText}>Run check</Text>}
        </Pressable>
        {running ? <Text style={styles.note}>Checking… each step waits at most {LIMIT_MS / 1000} seconds.</Text> : null}
        {results ? (
          <View style={styles.card}>
            {results.map((r, i) => (
              <View key={r.name} style={[styles.row, i > 0 && styles.rowDivider]} accessible
                accessibilityLabel={`${r.name}: ${r.ok ? 'working' : 'failed'}, ${r.ms} milliseconds, ${r.detail}`}>
                <View style={{ flexShrink: 1 }}>
                  <Text style={styles.value}>{r.name}</Text>
                  <Text style={styles.sub}>{r.detail}</Text>
                </View>
                <View style={{ alignItems: 'flex-end' }}>
                  <Text style={[styles.status, { color: r.ok ? tokens.positive : tokens.negative }]}>{r.ok ? '\u2713 Works' : '\u2715 Failed'}</Text>
                  <Text style={styles.sub}>{(r.ms / 1000).toFixed(1)} s</Text>
                </View>
              </View>
            ))}
            {at ? <Text style={[styles.sub, { marginTop: 8 }]}>Checked at {at}</Text> : null}
          </View>
        ) : null}
      </ScrollView>
    </SafeAreaView>
  );
}

function createStyles(t: ThemeTokens) {
  return StyleSheet.create({
    container: { flex: 1, backgroundColor: t.canvas },
    header: { flexDirection: 'row', alignItems: 'center', gap: 12, paddingHorizontal: 16, paddingVertical: 12 },
    back: { width: 44, height: 44, borderRadius: 22, alignItems: 'center', justifyContent: 'center', backgroundColor: t.elevatedSurface },
    title: { color: t.textPrimary, fontSize: 22, fontWeight: '700' },
    body: { padding: 20, gap: 16 },
    note: { color: t.textSecondary, fontSize: 15, lineHeight: 21 },
    card: { backgroundColor: t.elevatedSurface, borderRadius: 16, padding: 16 },
    label: { color: t.textSecondary, fontSize: 13, fontWeight: '600' },
    value: { color: t.textPrimary, fontSize: 16, fontWeight: '600', marginTop: 2 },
    sub: { color: t.textTertiary, fontSize: 13, marginTop: 2 },
    status: { fontSize: 15, fontWeight: '700' },
    row: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', gap: 12, paddingVertical: 10 },
    rowDivider: { borderTopWidth: 1, borderTopColor: t.dividerSubtle },
    button: { minHeight: 48, borderRadius: 12, backgroundColor: t.accent, alignItems: 'center', justifyContent: 'center' },
    buttonText: { color: t.onAccent, fontSize: 16, fontWeight: '700' },
  });
}
