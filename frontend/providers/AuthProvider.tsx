"use client";

import { createContext, useEffect, useRef, useState, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import { createClient } from "@/libs/supabase/browser";
import { OAUTH_CALLBACK_PATH, OAUTH_NEXT_COOKIE, oauthCallbackUrl, safeLocalPath } from "@/libs/auth/redirect";
import type { AuthUser } from "@/libs/types/auth";

export interface AuthContextValue {
  user: AuthUser | null;
  isLoading: boolean;
  error: string | null;
  signInWithGoogle: (next?: string) => Promise<void>;
  signInWithLegacyFacebook: (next?: string) => Promise<void>;
  signOut: () => Promise<void>;
}

export const AuthContext = createContext<AuthContextValue | null>(null);

export default function AuthProvider({
  children,
  initialUser,
}: {
  children: ReactNode;
  initialUser: AuthUser | null;
}) {
  const [supabase] = useState(createClient);
  const [user, setUser] = useState<AuthUser | null>(initialUser);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const signInPending = useRef(false);
  const router = useRouter();

  useEffect(() => {
    const { data } = supabase.auth.onAuthStateChange((_event, session) => {
      setUser(session?.user ?? null);
    });
    return () => data.subscription.unsubscribe();
  }, [supabase]);

  async function signIn(provider: "google" | "facebook", next?: string) {
    if (signInPending.current) return;
    signInPending.current = true;
    setIsLoading(true);
    setError(null);
    const cookieOptions = `Path=${OAUTH_CALLBACK_PATH}; SameSite=Lax${window.location.protocol === "https:" ? "; Secure" : ""}`;
    document.cookie = `${OAUTH_NEXT_COOKIE}=${encodeURIComponent(safeLocalPath(next))}; Max-Age=600; ${cookieOptions}`;
    try {
      const { error: authError } = await supabase.auth.signInWithOAuth({
        provider,
        options: { redirectTo: oauthCallbackUrl(window.location.origin) },
      });
      if (authError) throw authError;
    } catch {
      document.cookie = `${OAUTH_NEXT_COOKIE}=; Max-Age=0; ${cookieOptions}`;
      setError(`${provider === "google" ? "Google" : "Facebook"} sign-in could not start. Please try again.`);
      setIsLoading(false);
      signInPending.current = false;
    }
  }

  async function signOut() {
    setIsLoading(true);
    setError(null);
    try {
      const { error: authError } = await supabase.auth.signOut();
      if (authError) throw authError;
      setUser(null);
      router.replace("/auth/login");
      router.refresh();
    } catch {
      setError("Could not sign out. Please try again.");
      setIsLoading(false);
    }
  }

  return (
    <AuthContext.Provider
      value={{ user, isLoading, error,
        signInWithGoogle: (next) => signIn("google", next),
        signInWithLegacyFacebook: (next) => signIn("facebook", next), signOut }}
    >
      {children}
    </AuthContext.Provider>
  );
}
