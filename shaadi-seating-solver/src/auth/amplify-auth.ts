import { Amplify } from "aws-amplify";
import { cognitoUserPoolsTokenProvider } from "aws-amplify/auth/cognito";
import { confirmSignIn, fetchAuthSession, getCurrentUser, signIn, signOut } from "aws-amplify/auth";
import { sharedInMemoryStorage } from "aws-amplify/utils";
import type { CognitoFrontendConfig } from "./config.js";
import type { AuthClient, AuthenticatedUser, SignInResult } from "./types.js";

function accessToken(session: Awaited<ReturnType<typeof fetchAuthSession>>): string | null {
  return session.tokens?.accessToken?.toString() ?? null;
}

function resultFor(isSignedIn: boolean, nextStep: string): SignInResult {
  if (!isSignedIn) return { user: null, nextStep };
  return { user: null, nextStep: null };
}

export function createAmplifyAuthClient(config: CognitoFrontendConfig): AuthClient {
  Amplify.configure({
    Auth: {
      Cognito: {
        userPoolId: config.userPoolId,
        userPoolClientId: config.userPoolClientId,
      },
    },
  });
  // Amplify defaults to localStorage. Keep Cognito tokens in memory so the
  // frontend only persists non-secret job/event recovery references.
  cognitoUserPoolsTokenProvider.setKeyValueStorage(sharedInMemoryStorage);

  let unauthorizedHandler: (() => void) | undefined;
  const currentUser = async (): Promise<AuthenticatedUser | null> => {
    const user = await getCurrentUser();
    return { username: user.username };
  };

  const currentSignInResult = async (result: { isSignedIn: boolean; nextStep: { signInStep: string } }): Promise<SignInResult> => {
    if (!result.isSignedIn) return resultFor(false, result.nextStep.signInStep);
    const user = await currentUser();
    if (!user) throw new Error("Authenticated user unavailable.");
    return { user, nextStep: null };
  };

  return {
    async restoreSession() {
      try {
        const token = accessToken(await fetchAuthSession());
        if (!token) return null;
        return await currentUser();
      } catch {
        throw new Error("Authentication session could not be restored.");
      }
    },
    async getAccessToken() {
      try {
        return accessToken(await fetchAuthSession());
      } catch {
        unauthorizedHandler?.();
        void Promise.resolve(signOut()).catch(() => undefined);
        throw new Error("Authentication session unavailable.");
      }
    },
    async refreshAccessToken() {
      try {
        return accessToken(await fetchAuthSession({ forceRefresh: true }));
      } catch {
        return null;
      }
    },
    async signIn(username, password) {
      const result = await signIn({ username, password });
      return currentSignInResult(result);
    },
    async confirmSignIn(response) {
      const result = await confirmSignIn({ challengeResponse: response });
      return currentSignInResult(result);
    },
    async signOut() {
      await signOut();
    },
    onUnauthorized(handler) {
      unauthorizedHandler = handler;
      return () => {
        if (unauthorizedHandler === handler) unauthorizedHandler = undefined;
      };
    },
    handleUnauthorized() {
      unauthorizedHandler?.();
      void Promise.resolve(signOut()).catch(() => undefined);
    },
  };
}
