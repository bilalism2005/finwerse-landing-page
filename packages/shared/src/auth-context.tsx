import React, { createContext, useContext, useEffect, useState } from "react";
import { Session } from "@supabase/supabase-js";
import { getSupabase } from "./supabase";

interface AuthContextType {
  session: Session | null;
  loading: boolean;
  signIn: (email: string, password: string) => Promise<{ error: string | null }>;
  signUp: (email: string, password: string) => Promise<{ error: string | null }>;
  signInWithGoogle: (redirectTo: string) => Promise<{ error: string | null }>;
  signInWithGoogleNative: (idToken: string) => Promise<{ error: string | null }>;
  signOut: () => Promise<void>;
}

const AuthContext = createContext<AuthContextType | null>(null);

const STARTUP_WAIT_MS = 8_000;

/** The session saved on the phone, read straight from the client's storage (no network); null when none or unreadable. */
async function savedSession(supabase: any): Promise<Session | null> {
  try {
    const raw = await supabase.auth.storage.getItem(supabase.auth.storageKey);
    if (!raw) return null;
    const s = typeof raw === "string" ? JSON.parse(raw) : raw;
    return s && s.access_token && s.user ? (s as Session) : null;
  } catch {
    return null;
  }
}

export const AuthProvider = ({ children }: { children: React.ReactNode }) => {
  const [session, setSession] = useState<Session | null>(null);
  const [loading, setLoading] = useState(true);
  const supabase = getSupabase();

  useEffect(() => {
    let settled = false;
    supabase.auth.getSession().then(({ data: { session } }) => {
      settled = true;
      setSession(session);
      setLoading(false);
    }).catch((err) => {
      // A rejected getSession() (e.g. network failure on cold start) previously left
      // `loading: true` forever, hanging AuthGate's splash screen indefinitely.
      settled = true;
      console.warn("getSession failed", err);
      setLoading(false);
    });

    // getSession() waits for a sign-in renewal when the saved token has expired; on a weak mobile connection that
    // kept the opening spinner up for a long time (owner report 2026-12-23). After STARTUP_WAIT_MS the app opens with
    // the session saved on the phone; the renewal finishes in the background and onAuthStateChange applies it.
    const timer = setTimeout(async () => {
      if (settled) return;
      const saved = await savedSession(supabase);
      if (settled) return;
      if (saved) setSession(saved);
      setLoading(false);
    }, STARTUP_WAIT_MS);

    const { data: { subscription } } = supabase.auth.onAuthStateChange((_event, session) => {
      setSession(session);
    });

    return () => { clearTimeout(timer); subscription.unsubscribe(); };
  }, [supabase]);

  const signIn = async (email: string, password: string) => {
    const { error } = await supabase.auth.signInWithPassword({ email, password });
    return { error: error?.message ?? null };
  };

  const signUp = async (email: string, password: string) => {
    const { error } = await supabase.auth.signUp({ email, password });
    return { error: error?.message ?? null };
  };

  const signInWithGoogle = async (redirectTo: string) => {
    const { error } = await supabase.auth.signInWithOAuth({
      provider: "google",
      options: { redirectTo },
    });
    return { error: error?.message ?? null };
  };

  const signInWithGoogleNative = async (idToken: string) => {
    const { error } = await supabase.auth.signInWithIdToken({
      provider: "google",
      token: idToken,
    });
    return { error: error?.message ?? null };
  };

  const signOut = async () => {
    await supabase.auth.signOut();
  };

  return (
    <AuthContext.Provider value={{ session, loading, signIn, signUp, signInWithGoogle, signInWithGoogleNative, signOut }}>
      {children}
    </AuthContext.Provider>
  );
};

export const useAuth = () => {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used within AuthProvider");
  return ctx;
};
