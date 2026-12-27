import { PressableScale } from '../../components/ui/PressableScale';
import {
  View,
  Text,
  TextInput,
  StyleSheet,
  ActivityIndicator,
  KeyboardAvoidingView,
  Platform,
  ScrollView,
} from 'react-native';
import { useEffect, useState, useMemo } from 'react';
import { GoogleSignin, isSuccessResponse, isErrorWithCode, statusCodes } from '@react-native-google-signin/google-signin';
import { useAuth } from '@finwerse/shared';
import { useResolvedMode, useThemeTokens } from '../../src/store/themeStore';
import { useAccountNotice } from '../../src/store/accountNotice';
import type { ThemeTokens } from '../../src/theme/tokens';
import { withAlphaFraction as withAlpha } from '../../src/theme/color';

// Google's real brand blue for the "G" glyph — exempt from the theme-token system,
// same as sector-identity colors elsewhere (spec/ui.md Login §8).
const COLOR_GOOGLE_BLUE = '#4285F4';

// Configure Google Sign-In with your Web Client ID
GoogleSignin.configure({
  webClientId: '1088172410518-k9rrcaml6k3qfdoebtac96ljtn4cdrsh.apps.googleusercontent.com',
  scopes: ['profile', 'email'],
});

export default function LoginScreen() {
  const tokens = useThemeTokens();
  const mode = useResolvedMode();
  const styles = useMemo(() => createStyles(tokens, mode), [tokens, mode]);

  const [tab, setTab] = useState<'signin' | 'signup'>('signin');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [googleLoading, setGoogleLoading] = useState(false);

  const { signIn, signUp, signInWithGoogleNative } = useAuth();
  // "Your account is deleted." after More -> Delete my account (spec/ui.md "More fixes"); shown once, then cleared.
  const accountNotice = useAccountNotice((s) => s.notice);
  const setAccountNotice = useAccountNotice((s) => s.setNotice);
  const [shownNotice] = useState(accountNotice);
  useEffect(() => { if (accountNotice) setAccountNotice(null); }, [accountNotice, setAccountNotice]);

  const handleSubmit = async () => {
    if (!email || !password) {
      setError('Email and password are required.');
      return;
    }
    setError(null);
    setLoading(true);
    const fn = tab === 'signin' ? signIn : signUp;
    const { error } = await fn(email, password);
    setLoading(false);
    if (error) setError(error);
    // On success, AuthGate in _layout.tsx automatically redirects to /(tabs)/
  };

  const handleGoogle = async () => {
    setError(null);
    setGoogleLoading(true);
    try {
      await GoogleSignin.hasPlayServices();
      const response = await GoogleSignin.signIn();

      if (isSuccessResponse(response)) {
        if (!response.data.idToken) {
          throw new Error('No ID token present!');
        }
        const { error } = await signInWithGoogleNative(response.data.idToken);
        if (error) {
          setError(error);
        }
      } else {
        setError('Sign in was cancelled');
      }
    } catch (error: any) {
      if (isErrorWithCode(error)) {
        switch (error.code) {
          case statusCodes.IN_PROGRESS:
            break;
          case statusCodes.PLAY_SERVICES_NOT_AVAILABLE:
            setError('Android play services not available or outdated.');
            break;
          default:
            setError(error.message ?? 'Some other error happened');
        }
      } else {
        setError(error?.message ?? 'Google sign-in failed.');
      }
    } finally {
      setGoogleLoading(false);
    }
  };

  return (
    <KeyboardAvoidingView
      style={styles.container}
      behavior={Platform.OS === 'ios' ? 'padding' : undefined}
    >
      <ScrollView
        contentContainerStyle={styles.scroll}
        keyboardShouldPersistTaps="handled"
      >
        {/* Wordmark */}
        <Text style={styles.logo}>Finwerse</Text>

        <View style={styles.card}>
          {/* Tab toggle */}
          <View style={styles.tabRow}>
            <PressableScale pressedStyle={{ opacity: 0.85 }}
              style={[styles.tab, tab === 'signin' && styles.tabActive]}
              onPress={() => { setTab('signin'); setError(null); }}
            >
              <Text style={[styles.tabText, tab === 'signin' && styles.tabTextActive]}>
                Sign In
              </Text>
            </PressableScale>
            <PressableScale pressedStyle={{ opacity: 0.85 }}
              style={[styles.tab, tab === 'signup' && styles.tabActive]}
              onPress={() => { setTab('signup'); setError(null); }}
            >
              <Text style={[styles.tabText, tab === 'signup' && styles.tabTextActive]}>
                Sign Up
              </Text>
            </PressableScale>
          </View>

          {/* Email */}
          <TextInput
            style={styles.input}
            placeholder="Email"
            placeholderTextColor={tokens.textTertiary}
            keyboardType="email-address"
            autoCapitalize="none"
            autoCorrect={false}
            textContentType="emailAddress"
            autoComplete="email"
            value={email}
            onChangeText={setEmail}
          />

          {/* Password */}
          <TextInput
            style={styles.input}
            placeholder="Password"
            placeholderTextColor={tokens.textTertiary}
            secureTextEntry
            autoCapitalize="none"
            textContentType={tab === 'signin' ? 'password' : 'newPassword'}
            autoComplete={tab === 'signin' ? 'password' : 'new-password'}
            value={password}
            onChangeText={setPassword}
          />

          {/* Error — inline, tokenized callout. No retry action: this is a form-validation/
              auth error the user resolves by editing fields and resubmitting, not a fetch
              failure (spec/ui.md Login §5). */}
          {shownNotice ? (
            <Text style={styles.noticeText} accessibilityLiveRegion="polite" maxFontSizeMultiplier={1.6}>{shownNotice}</Text>
          ) : null}

          {error ? (
            <View style={styles.errorBox}>
              <Text style={styles.errorText}>{error}</Text>
            </View>
          ) : null}

          {/* Submit */}
          <PressableScale pressedStyle={{ opacity: 0.85 }}
            style={[styles.btn, loading && styles.btnDisabled]}
            onPress={handleSubmit}
            disabled={loading}
          >
            {loading
              ? <ActivityIndicator color={tokens.onAccent} />
              : <Text style={styles.btnText}>
                  {tab === 'signin' ? 'Sign In' : 'Create Account'}
                </Text>
            }
          </PressableScale>

          {/* Divider */}
          <View style={styles.dividerRow}>
            <View style={styles.divider} />
            <Text style={styles.dividerText}>or</Text>
            <View style={styles.divider} />
          </View>

          {/* Google */}
          <PressableScale pressedStyle={{ opacity: 0.85 }}
            style={[styles.googleBtn, googleLoading && styles.btnDisabled]}
            onPress={handleGoogle}
            disabled={googleLoading}
          >
            {googleLoading ? (
              <ActivityIndicator color={tokens.textPrimary} />
            ) : (
              <>
                {/* Google G icon — real brand blue, exempt from the single-accent-color rule */}
                <Text style={styles.googleIcon}>G</Text>
                <Text style={styles.googleText}>Continue with Google</Text>
              </>
            )}
          </PressableScale>
        </View>
      </ScrollView>
    </KeyboardAvoidingView>
  );
}

function createStyles(tokens: ThemeTokens, mode: 'dark' | 'light') {
  return StyleSheet.create({
    container: {
      flex: 1,
      backgroundColor: tokens.canvas,
    },
    scroll: {
      flexGrow: 1,
      alignItems: 'center',
      justifyContent: 'center',
      padding: 24,
    },
    // Wordmark — reuses the Screen-title type token (top of the 28-34pt range), centered and
    // standalone since this screen has no adjacent nav chrome (spec/ui.md Login §1). 650 weight
    // rounded to RN's nearest supported fontWeight string ('700'), same workaround used for
    // Stock Detail's ticker (spec/ui.md Stock Detail §1).
    logo: {
      fontSize: 34,
      fontWeight: '700',
      color: tokens.textPrimary,
      letterSpacing: 2,
      marginBottom: 32,
      textAlign: 'center',
    },
    // Card — Elevated surface, hero-surface radius, no border: surface-color contrast over
    // borders, same reasoning as Home's search field (spec/ui.md Login §2).
    card: {
      width: '100%',
      maxWidth: 400,
      backgroundColor: tokens.elevatedSurface,
      borderRadius: 22,
      padding: 24,
      gap: 16,
    },
    // Tab toggle — segmented control nested inside the Elevated card, so its track uses
    // Secondary surface (not Elevated) for contrast against the parent card (spec/ui.md Login §3).
    tabRow: {
      flexDirection: 'row',
      backgroundColor: tokens.secondarySurface,
      borderRadius: 10,
      padding: 4,
      marginBottom: 8,
    },
    tab: {
      flex: 1,
      paddingVertical: 12,
      alignItems: 'center',
      borderRadius: 8,
    },
    tabActive: {
      backgroundColor: tokens.accent,
    },
    tabText: {
      color: tokens.textSecondary,
      fontWeight: '600',
      fontSize: 13,
    },
    tabTextActive: {
      color: tokens.onAccent,
    },
    // Inputs — same nested-surface adaptation as the tab toggle, Home's search-field treatment
    // otherwise (spec/ui.md Login §4).
    input: {
      backgroundColor: tokens.secondarySurface,
      borderRadius: 12,
      paddingHorizontal: 16,
      paddingVertical: 16,
      color: tokens.textPrimary,
      fontSize: 15,
    },
    // Inline error — contained, tokenized callout: low-opacity Negative-tinted fill holding
    // Negative-colored text. No retry action (spec/ui.md Login §5).
    // Light theme: a tint over the tan canvas is only ~3.8:1 under negative text, so use solid
    // elevatedSurface (6.35:1) with the tint moved to a 0x4D border. Dark keeps the tint (5.15:1).
    errorBox: {
      backgroundColor: mode === 'light' ? tokens.elevatedSurface : withAlpha(tokens.negative, 0.12),
      borderRadius: 10,
      paddingVertical: mode === 'light' ? 11 : 12, // 1px lighter in light: the border adds it back
      paddingHorizontal: mode === 'light' ? 11 : 12,
      ...(mode === 'light' ? { borderWidth: 1, borderColor: tokens.negative + '4D' } : null),
    },
    noticeText: {
      color: tokens.textPrimary,
      fontSize: 15,
      textAlign: 'center',
    },
    errorText: {
      color: tokens.negative,
      fontSize: 13,
      textAlign: 'center',
    },
    // Submit — standard primary-CTA treatment (spec/ui.md Login §6).
    btn: {
      backgroundColor: tokens.accent,
      borderRadius: 12,
      paddingVertical: 16,
      alignItems: 'center',
      marginTop: 4,
    },
    btnDisabled: {
      opacity: 0.6,
    },
    btnText: {
      color: tokens.onAccent,
      fontWeight: '700',
      fontSize: 15,
    },
    dividerRow: {
      flexDirection: 'row',
      alignItems: 'center',
      gap: 12,
      marginVertical: 4,
    },
    divider: {
      flex: 1,
      height: 1,
      backgroundColor: tokens.dividerSubtle,
    },
    dividerText: {
      color: tokens.textTertiary,
      fontSize: 12,
    },
    // Google — neutral secondary-action treatment, same nested-surface adaptation as the tab
    // toggle/inputs above (spec/ui.md Login §8).
    googleBtn: {
      flexDirection: 'row',
      alignItems: 'center',
      justifyContent: 'center',
      backgroundColor: tokens.secondarySurface,
      borderRadius: 12,
      paddingVertical: 16,
      gap: 12,
    },
    googleIcon: {
      color: COLOR_GOOGLE_BLUE,
      fontWeight: '800',
      fontSize: 16,
    },
    googleText: {
      color: tokens.textPrimary,
      fontWeight: '600',
      fontSize: 15,
    },
  });
}
