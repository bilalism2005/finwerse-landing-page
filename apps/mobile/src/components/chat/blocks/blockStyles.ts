import { StyleSheet } from 'react-native';
import type { ThemeTokens } from '../../../theme/tokens';
import { MIN_TARGET } from '../chatStyles';

// Styles for the answer blocks. Colours only through the theme tokens; no fixed heights on text so
// large font scales wrap instead of clipping; every tappable control is at least 44 pt.
export function createBlockStyles(t: ThemeTokens) {
  return StyleSheet.create({
    card: { backgroundColor: t.elevatedSurface, borderRadius: 14, padding: 14, marginTop: 12 },
    titleRow: { flexDirection: 'row', flexWrap: 'wrap', alignItems: 'baseline', columnGap: 8, rowGap: 2 },
    title: { color: t.textPrimary, fontSize: 16, lineHeight: 22, fontWeight: '700', flexShrink: 1 },
    statusWord: { color: t.warning, fontSize: 13, fontWeight: '700' },
    caption: { color: t.textSecondary, fontSize: 13, lineHeight: 18, marginTop: 4 },
    body: { marginTop: 10 },
    footer: { color: t.textTertiary, fontSize: 13, lineHeight: 18, marginTop: 10 },
    notAvailable: { color: t.textSecondary, fontSize: 15, lineHeight: 21 },
    textLine: { color: t.textPrimary, fontSize: 14, lineHeight: 20, marginBottom: 4 },
    // pills
    pill: { borderRadius: 12, paddingHorizontal: 10, paddingVertical: 8, alignItems: 'center', minWidth: 0 },
    pillSmall: { borderRadius: 10, paddingHorizontal: 8, paddingVertical: 3, alignSelf: 'flex-start' },
    pillSmallText: { fontSize: 13, fontWeight: '700' },
    stripRow: { flexDirection: 'row', gap: 8 },
    stripCol: { flexDirection: 'column', gap: 8 },
    stripPill: { flex: 1 },
    pillPeriod: { color: t.textSecondary, fontSize: 13, fontWeight: '600' },
    pillScore: { color: t.textPrimary, fontSize: 24, lineHeight: 30, fontWeight: '700' },
    pillBand: { fontSize: 13, fontWeight: '700', textAlign: 'center' },
    // rows
    row: { paddingVertical: 8, borderTopWidth: 1, borderTopColor: t.dividerSubtle },
    rowFirst: { borderTopWidth: 0, paddingTop: 0 },
    rowTop: { flexDirection: 'row', flexWrap: 'wrap', alignItems: 'flex-start', justifyContent: 'space-between', columnGap: 10, rowGap: 4 },
    rowMain: { flexDirection: 'row', flexShrink: 1, flexGrow: 1, flexBasis: 120, columnGap: 8 },
    rowRank: { color: t.textTertiary, fontSize: 14, lineHeight: 20, fontWeight: '700', minWidth: 18 },
    rowLabel: { color: t.textPrimary, fontSize: 15, lineHeight: 20, fontWeight: '600', flexShrink: 1 },
    rowSub: { color: t.textSecondary, fontSize: 13, lineHeight: 18, marginTop: 2 },
    rowRight: { alignItems: 'flex-end', flexShrink: 1 },
    rowValue: { color: t.textPrimary, fontSize: 15, lineHeight: 20, fontWeight: '700' },
    rowBand: { fontSize: 13, fontWeight: '700' },
    tag: { color: t.textTertiary, fontSize: 13, lineHeight: 18, marginTop: 2 },
    // bar
    track: { height: 6, borderRadius: 3, backgroundColor: t.secondarySurface, marginTop: 6, overflow: 'hidden' },
    fill: { position: 'absolute', top: 0, bottom: 0 },
    tick: { position: 'absolute', top: 0, bottom: 0, width: 2, backgroundColor: t.textTertiary },
    // price
    price: { color: t.textPrimary, fontSize: 30, lineHeight: 38, fontWeight: '700' },
    change: { fontSize: 15, lineHeight: 21, fontWeight: '700', marginTop: 2 },
    // segmented control
    segRow: { flexDirection: 'row', flexWrap: 'wrap', gap: 8, marginTop: 10 },
    seg: {
      minHeight: MIN_TARGET, minWidth: MIN_TARGET, paddingHorizontal: 14, borderRadius: 12, justifyContent: 'center',
      alignItems: 'center', backgroundColor: t.secondarySurface, borderWidth: 1, borderColor: t.dividerStrong,
    },
    segOn: { borderColor: t.accent, borderWidth: 2 },
    segText: { color: t.textPrimary, fontSize: 14, fontWeight: '600' },
    segTextOn: { fontWeight: '800' },
    // compare
    gridRow: { flexDirection: 'row', borderTopWidth: 1, borderTopColor: t.dividerSubtle, paddingVertical: 8, columnGap: 6 },
    gridLabel: { width: 96, color: t.textSecondary, fontSize: 13, lineHeight: 18 },
    gridCell: { flex: 1, minWidth: 0 },
    gridHead: { color: t.textPrimary, fontSize: 13, fontWeight: '700' },
    gridValue: { color: t.textPrimary, fontSize: 14, lineHeight: 19, fontWeight: '700' },
    // Outlined, not filled: small Negative text must not sit on secondarySurface in the dark theme (contrast audit).
    stackCard: { borderWidth: 1, borderColor: t.dividerStrong, borderRadius: 12, padding: 12, marginTop: 8 },
    // trade
    tlRow: { flexDirection: 'row', columnGap: 10 },
    tlRail: { width: 14, alignItems: 'center' },
    tlDot: { width: 10, height: 10, borderRadius: 5, backgroundColor: t.accent, marginTop: 5 },
    tlLine: { flex: 1, width: 2, backgroundColor: t.dividerStrong, marginVertical: 2 },
    tlText: { flex: 1, paddingBottom: 10 },
    tradeHead: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', columnGap: 8, minHeight: MIN_TARGET },
    pillRow: { flexDirection: 'row', flexWrap: 'wrap', gap: 8, marginTop: 6 },
    // news
    tone: { borderRadius: 10, borderWidth: 1, paddingHorizontal: 8, paddingVertical: 2, alignSelf: 'flex-start' },
    linkBtn: { minHeight: MIN_TARGET, justifyContent: 'center', alignSelf: 'flex-start', paddingRight: 12 },
    linkText: { color: t.accent, fontSize: 14, fontWeight: '700', textDecorationLine: 'underline' },
    // answer layout
    summary: { marginBottom: 2 },
    advice: { color: t.textSecondary, fontSize: 13, lineHeight: 18, marginTop: 4 },
    meaningHead: { color: t.textPrimary, fontSize: 13, fontWeight: '700', marginTop: 14, marginBottom: 4 },
    limits: { color: t.textSecondary, fontSize: 13, lineHeight: 18, marginTop: 4 },
    chipsRow: { flexDirection: 'row', flexWrap: 'wrap', gap: 8, marginTop: 14 },
    chip: {
      minHeight: MIN_TARGET, borderRadius: 22, paddingHorizontal: 16, paddingVertical: 8, justifyContent: 'center',
      backgroundColor: t.secondarySurface, borderWidth: 1, borderColor: t.dividerStrong, maxWidth: '100%',
    },
    chipText: { color: t.textPrimary, fontSize: 14, lineHeight: 19, fontWeight: '600' },
    chipOff: { opacity: 0.5 },
    textToggle: { minHeight: MIN_TARGET, justifyContent: 'center', alignSelf: 'flex-start' },
    textToggleText: { color: t.textSecondary, fontSize: 13, textDecorationLine: 'underline' },
  });
}
export type BlockStyles = ReturnType<typeof createBlockStyles>;
