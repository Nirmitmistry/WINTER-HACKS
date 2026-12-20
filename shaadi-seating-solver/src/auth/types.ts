import type { AccessTokenProvider } from "../api/cloud-api.js";

export interface AuthenticatedUser {
  username: string;
}

export interface SignInResult {
  user: AuthenticatedUser | null;
  nextStep: string | null;
}

export interface AuthClient extends AccessTokenProvider {
  refreshAccessToken(): Promise<string | null>;
  restoreSession(): Promise<AuthenticatedUser | null>;
  signIn(username: string, password: string): Promise<SignInResult>;
  confirmSignIn(response: string): Promise<SignInResult>;
  signOut(): Promise<void>;
  handleUnauthorized(): void;
  onUnauthorized?(handler: () => void): () => void;
}

export function safeAuthenticationMessage(): string {
  return "Authentication could not be completed. Check your sign-in details or try again.";
}
