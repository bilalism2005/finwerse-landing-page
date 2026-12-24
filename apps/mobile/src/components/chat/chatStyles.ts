import { StyleSheet } from 'react-native';
import type { ThemeTokens } from '../../theme/tokens';

// Shared styles for the Ask AI v2 components. Colours come only from the theme tokens
// (src/theme/tokens.ts); every tappable control is at least 44 x 44 pt.
export const MIN_TARGET = 44;

export function createChatStyles(t: ThemeTokens) {
  return StyleSheet.create({
    flex: { flex: 1, backgroundColor: t.canvas },
    // header
    header: {
      flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between',
      paddingHorizontal: 20, paddingVertical: 12, borderBottomWidth: 1, borderBottomColor: t.dividerSubtle,
    },
    headerText: { flexShrink: 1, paddingRight: 8 },
    headerTitle: { fontSize: 19, fontWeight: '700', color: t.textPrimary },
    headerSub: { fontSize: 13, color: t.textSecondary, marginTop: 2 },
    headerBtn: {
      minHeight: MIN_TARGET, minWidth: MIN_TARGET, paddingHorizontal: 12, borderRadius: 12,
      backgroundColor: t.secondarySurface, alignItems: 'center', justifyContent: 'center', flexDirection: 'row', gap: 6,
    },
    headerBtnText: { color: t.textPrimary, fontSize: 14, fontWeight: '600' },
    pressed: { opacity: 0.75 },
    // messages
    list: { padding: 16, paddingBottom: 12, flexGrow: 1 },
    // ↑ / ↓ jump buttons while scrolling (owner 2026-12-23): small and quiet; hitSlop on each brings the touch target to 50 points.
    jumpBar: { position: 'absolute', right: 12, bottom: 12, gap: 8, alignItems: 'center' },
    jumpBtn: {
      width: 34, height: 34, borderRadius: 17, alignItems: 'center', justifyContent: 'center',
      backgroundColor: t.elevatedSurface, borderWidth: 1, borderColor: t.dividerStrong, opacity: 0.92,
    },
    row: { marginBottom: 16 },
    userRow: { alignItems: 'flex-end' },
    userBubble: {
      maxWidth: '82%', backgroundColor: t.elevatedSurface, borderRadius: 16, borderBottomRightRadius: 4,
      paddingHorizontal: 16, paddingVertical: 12,
    },
    userText: { color: t.textPrimary, fontSize: 16, lineHeight: 22, fontWeight: '600' },
    botText: { color: t.textPrimary, fontSize: 16, lineHeight: 23 },
    caption: { color: t.textSecondary, fontSize: 13, marginTop: 6 },
    stopped: { color: t.textSecondary, fontSize: 13, fontStyle: 'italic', marginTop: 4 },
    feedbackRow: { flexDirection: 'row', alignItems: 'center', marginTop: 2, marginLeft: -10 },
    iconBtn: { minWidth: MIN_TARGET, minHeight: MIN_TARGET, alignItems: 'center', justifyContent: 'center' },
    thanks: { color: t.textSecondary, fontSize: 13, marginLeft: 4, flexShrink: 1 },
    // status
    statusRow: { flexDirection: 'row', alignItems: 'center', gap: 10, paddingVertical: 6 },
    statusText: { color: t.textSecondary, fontSize: 14, flexShrink: 1 },
    dotRow: { flexDirection: 'row', alignItems: 'center', gap: 6 },
    dot: { width: 6, height: 6, borderRadius: 3, backgroundColor: t.textSecondary },
    // cards
    card: {
      backgroundColor: t.secondarySurface, borderRadius: 16, borderWidth: 1, borderColor: t.dividerStrong,
      padding: 14, marginBottom: 16,
    },
    cardTitle: { color: t.textPrimary, fontSize: 16, lineHeight: 22, fontWeight: '600', marginBottom: 8 },
    optionRow: {
      minHeight: MIN_TARGET, paddingVertical: 10, paddingHorizontal: 4, borderTopWidth: 1,
      borderTopColor: t.dividerSubtle, justifyContent: 'center',
    },
    optionLabel: { color: t.textPrimary, fontSize: 16 },
    optionSub: { color: t.textSecondary, fontSize: 13, marginTop: 2 },
    disabled: { opacity: 0.5 },
    cardNote: { color: t.textSecondary, fontSize: 14, marginTop: 8 },
    fieldRow: { flexDirection: 'row', justifyContent: 'space-between', paddingVertical: 6, gap: 12 },
    fieldLabel: { color: t.textSecondary, fontSize: 14, flexShrink: 1 },
    fieldValue: { color: t.textPrimary, fontSize: 14, fontWeight: '600', flexShrink: 1, textAlign: 'right' },
    buttonRow: { flexDirection: 'row', gap: 10, marginTop: 12 },
    primaryBtn: {
      flex: 1, minHeight: MIN_TARGET, borderRadius: 12, backgroundColor: t.accent,
      alignItems: 'center', justifyContent: 'center', paddingHorizontal: 14,
    },
    primaryText: { color: t.onAccent, fontSize: 16, fontWeight: '700' },
    secondaryBtn: {
      flex: 1, minHeight: MIN_TARGET, borderRadius: 12, backgroundColor: t.elevatedSurface,
      borderWidth: 1, borderColor: t.dividerStrong, alignItems: 'center', justifyContent: 'center', paddingHorizontal: 14,
    },
    secondaryText: { color: t.textPrimary, fontSize: 16, fontWeight: '600' },
    dangerText: { color: t.negative, fontSize: 16, fontWeight: '600' },
    dangerBtnBox: {
      flex: 1, minHeight: MIN_TARGET, borderRadius: 12, backgroundColor: t.elevatedSurface,
      borderWidth: 2, borderColor: t.negative, alignItems: 'center', justifyContent: 'center', paddingHorizontal: 14,
    },
    input: {
      backgroundColor: t.elevatedSurface, borderRadius: 12, paddingHorizontal: 14, paddingVertical: 10,
      minHeight: MIN_TARGET, color: t.textPrimary, fontSize: 16,
    },
    // empty
    empty: { flex: 1, justifyContent: 'center', padding: 24 },
    emptyTitle: { fontSize: 26, fontWeight: '600', color: t.textPrimary, textAlign: 'center', lineHeight: 32 },
    emptyHelp: { fontSize: 15, color: t.textSecondary, textAlign: 'center', marginTop: 8, marginBottom: 24 },
    chipWrap: { gap: 10 },
    chip: {
      minHeight: MIN_TARGET, borderRadius: 12, borderWidth: 1, borderColor: t.dividerStrong,
      backgroundColor: t.secondarySurface, paddingHorizontal: 16, paddingVertical: 10, justifyContent: 'center',
    },
    chipText: { color: t.textPrimary, fontSize: 16 },
    // error bar
    errorBar: {
      marginHorizontal: 16, marginBottom: 8, padding: 12, borderRadius: 12, borderWidth: 1,
      borderColor: t.negative, backgroundColor: t.secondarySurface, flexDirection: 'row', alignItems: 'center', gap: 10,
    },
    errorText: { color: t.textPrimary, fontSize: 14, lineHeight: 20, flex: 1 },
    errorBtn: {
      minHeight: MIN_TARGET, minWidth: MIN_TARGET, paddingHorizontal: 12, alignItems: 'center', justifyContent: 'center',
    },
    errorBtnText: { color: t.accent, fontSize: 15, fontWeight: '700' },
    // composer
    composer: {
      flexDirection: 'row', alignItems: 'flex-end', gap: 10, paddingHorizontal: 16, paddingTop: 10, paddingBottom: 6,
      borderTopWidth: 1, borderTopColor: t.dividerSubtle,
    },
    composerInput: {
      flex: 1, backgroundColor: t.elevatedSurface, borderRadius: 14, paddingHorizontal: 14, paddingTop: 12,
      paddingBottom: 12, color: t.textPrimary, fontSize: 16, minHeight: MIN_TARGET, maxHeight: 150,
    },
    sendBtn: {
      width: MIN_TARGET, height: MIN_TARGET, borderRadius: 14, backgroundColor: t.accent,
      alignItems: 'center', justifyContent: 'center',
    },
    sendBtnOff: { backgroundColor: t.elevatedSurface },
    counter: { color: t.textSecondary, fontSize: 12, textAlign: 'right', paddingHorizontal: 20 },
    footer: { color: t.textSecondary, fontSize: 12, textAlign: 'center', paddingHorizontal: 16, paddingBottom: 8, paddingTop: 2 },
    // markdown
    h: { color: t.textPrimary, fontWeight: '700', marginTop: 6, marginBottom: 4 },
    bold: { fontWeight: '700' },
    italic: { fontStyle: 'italic' },
    code: { fontFamily: 'monospace', backgroundColor: t.secondarySurface },
    link: { color: t.accent, textDecorationLine: 'underline' },
    liRow: { flexDirection: 'row', marginBottom: 4 },
    liMarker: { width: 22, color: t.textPrimary, fontSize: 16, lineHeight: 23 },
    tableCell: { paddingHorizontal: 8, paddingVertical: 6, borderWidth: 1, borderColor: t.dividerSubtle },
    tableHead: { backgroundColor: t.secondarySurface },
    // modal / screens
    modalWrap: { flex: 1, backgroundColor: t.canvas },
    modalHead: {
      flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between',
      paddingHorizontal: 20, paddingVertical: 12, borderBottomWidth: 1, borderBottomColor: t.dividerSubtle,
    },
    sectionPad: { padding: 20 },
    para: { color: t.textPrimary, fontSize: 16, lineHeight: 23, marginBottom: 12 },
    draftBanner: {
      color: t.warning, fontSize: 14, fontWeight: '600', marginBottom: 12, padding: 10, borderRadius: 10,
      borderWidth: 1, borderColor: t.warning,
    },
    switchRow: {
      flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', gap: 12,
      minHeight: MIN_TARGET, marginTop: 8,
    },
    switchLabel: { color: t.textPrimary, fontSize: 16, fontWeight: '600', flex: 1 },
    help: { color: t.textSecondary, fontSize: 14, lineHeight: 20, marginTop: 4, marginBottom: 16 },
    threadRow: {
      minHeight: 56, paddingHorizontal: 20, paddingVertical: 10, borderBottomWidth: 1,
      borderBottomColor: t.dividerSubtle, justifyContent: 'center',
    },
    threadTitle: { color: t.textPrimary, fontSize: 16 },
    threadSub: { color: t.textSecondary, fontSize: 13, marginTop: 2 },
    dangerBtn: {
      minHeight: MIN_TARGET, justifyContent: 'center', paddingHorizontal: 20,
    },
    backdrop: { flex: 1, backgroundColor: 'rgba(0,0,0,0.5)', justifyContent: 'flex-end' },
    sheet: { backgroundColor: t.canvas, borderTopLeftRadius: 18, borderTopRightRadius: 18, padding: 20, paddingBottom: 28 },
    reasonRow: {
      minHeight: MIN_TARGET, paddingVertical: 10, borderTopWidth: 1, borderTopColor: t.dividerSubtle,
      flexDirection: 'row', alignItems: 'center', gap: 10,
    },
  });
}
export type ChatStyles = ReturnType<typeof createChatStyles>;
