import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import type { AuthClient, AuthenticatedUser } from "./types.js";
import { safeAuthenticationMessage } from "./types.js";

export type AuthenticationStatus = "loading" | "unauthenticated" | "challenge" | "authenticated";

export interface AuthenticationContextValue {
  status: AuthenticationStatus;
  user: AuthenticatedUser | null;
  challenge: string | null;
  error: string;
  signIn(username: string, password: string): Promise<void>;
  confirmSignIn(response: string): Promise<void>;
  signOut(): Promise<void>;
  dismissError(): void;
}

const AuthenticationContext = createContext<AuthenticationContextValue | null>(null);

export function AuthProvider({ client, children }: { client: AuthClient; children: ReactNode }) {
  const [status, setStatus] = useState<AuthenticationStatus>("loading");
  const [user, setUser] = useState<AuthenticatedUser | null>(null);
  const [challenge, setChallenge] = useState<string | null>(null);
  const [error, setError] = useState("");

  const clearSession = useCallback((message = "") => {
    setUser(null);
    setChallenge(null);
    setError(message);
    setStatus("unauthenticated");
  }, []);

  useEffect(() => {
    let active = true;
    const unsubscribe = client.onUnauthorized?.(() => {
      if (active) clearSession("Your session expired. Sign in again to continue.");
    });
    void client.restoreSession().then((restored) => {
      if (!active) return;
      setUser(restored);
      setStatus(restored ? "authenticated" : "unauthenticated");
    }).catch(() => {
      if (active) clearSession("Your session could not be restored. Sign in again to continue.");
    });
    return () => { active = false; unsubscribe?.(); };
  }, [client, clearSession]);

  const signIn = useCallback(async (username: string, password: string) => {
    setError("");
    try {
      const result = await client.signIn(username, password);
      setUser(result.user);
      setChallenge(result.nextStep);
      setStatus(result.user ? "authenticated" : "challenge");
    } catch {
      setError(safeAuthenticationMessage());
      setStatus("unauthenticated");
    }
  }, [client]);

  const confirmSignIn = useCallback(async (response: string) => {
    setError("");
    try {
      const result = await client.confirmSignIn(response);
      setUser(result.user);
      setChallenge(result.nextStep);
      setStatus(result.user ? "authenticated" : "challenge");
    } catch {
      setError(safeAuthenticationMessage());
      setStatus("challenge");
    }
  }, [client]);

  const signOut = useCallback(async () => {
    clearSession();
    try {
      await client.signOut();
    } catch {
      setError("Sign-out could not be confirmed. Refresh the page before continuing.");
    }
  }, [client, clearSession]);

  const value = useMemo<AuthenticationContextValue>(() => ({
    status, user, challenge, error, signIn, confirmSignIn, signOut,
    dismissError: () => setError(""),
  }), [status, user, challenge, error, signIn, confirmSignIn, signOut]);

  return <AuthenticationContext.Provider value={value}>{children}</AuthenticationContext.Provider>;
}

export function useAuthentication(): AuthenticationContextValue {
  const value = useContext(AuthenticationContext);
  if (!value) throw new Error("Authentication provider is required for the cloud workspace.");
  return value;
}
