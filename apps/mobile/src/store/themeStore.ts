import { useColorScheme } from 'react-native';
import { create } from 'zustand';
import { persist, createJSONStorage } from 'zustand/middleware';
import AsyncStorage from '@react-native-async-storage/async-storage';
import { darkTheme, lightTheme, ThemeTokens } from '../theme/tokens';
import { resolveMode, type ResolvedMode, type ThemeMode } from '../theme/resolveMode';

export type { ResolvedMode, ThemeMode } from '../theme/resolveMode';

interface ThemeState {
  /** The user's choice. 'system' follows the phone (spec/ui.md "More fixes", 2026-12-27). */
  mode: ThemeMode;
  setMode: (mode: ThemeMode) => void;
}

export const useThemeStore = create<ThemeState>()(
  persist(
    (set) => ({
      // 2026-12-27: a new install follows the phone. A choice already saved on the phone (including the old 'light'
      // default of 2026-12-24) is rehydrated over this and kept as it is.
      mode: 'system',
      setMode: (mode: ThemeMode) => set({ mode }),
    }),
    {
      name: 'finwerse-theme',
      storage: createJSONStorage(() => AsyncStorage),
    }
  )
);

/** The light/dark actually in use: the saved choice, or the phone's setting under 'system' (re-renders when it changes). */
export const useResolvedMode = (): ResolvedMode => {
  const mode = useThemeStore((state) => state.mode);
  const scheme = useColorScheme();
  return resolveMode(mode, scheme);
};

export const useThemeTokens = (): ThemeTokens => {
  return useResolvedMode() === 'light' ? lightTheme : darkTheme;
};
