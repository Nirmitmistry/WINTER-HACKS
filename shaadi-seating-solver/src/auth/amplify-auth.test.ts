import { beforeEach, describe, expect, it, vi } from "vitest";

const { configure, fetchAuthSession, getCurrentUser, signIn, confirmSignIn, signOut, setKeyValueStorage, memoryStorage } = vi.hoisted(() => ({
  configure: vi.fn(), fetchAuthSession: vi.fn(), getCurrentUser: vi.fn(),
  signIn: vi.fn(), confirmSignIn: vi.fn(), signOut: vi.fn(),
  setKeyValueStorage: vi.fn(), memoryStorage: {},
}));

vi.mock("aws-amplify", () => ({ Amplify: { configure } }));
vi.mock("aws-amplify/auth", () => ({ fetchAuthSession, getCurrentUser, signIn, confirmSignIn, signOut }));
vi.mock("aws-amplify/auth/cognito", () => ({ cognitoUserPoolsTokenProvider: { setKeyValueStorage } }));
vi.mock("aws-amplify/utils", () => ({ sharedInMemoryStorage: memoryStorage }));

import { createAmplifyAuthClient } from "./amplify-auth.js";

const config = { userPoolId: "ap-south-1_ExamplePool", userPoolClientId: "exampleclient", region: "ap-south-1" };
const session = (value: string | null) => ({
  tokens: value === null ? undefined : { accessToken: { toString: () => value } },
});

beforeEach(() => {
  vi.clearAllMocks();
  fetchAuthSession.mockResolvedValue(session("access-token"));
  getCurrentUser.mockResolvedValue({ username: "planner@example.test" });
});

describe("Amplify Auth client", () => {
  it("configures the supplied pool, restores the user, and obtains an access token via session API", async () => {
    const client = createAmplifyAuthClient(config);
    expect(configure).toHaveBeenCalledWith({ Auth: { Cognito: {
      userPoolId: config.userPoolId, userPoolClientId: config.userPoolClientId,
    } } });
    expect(setKeyValueStorage).toHaveBeenCalledWith(memoryStorage);
    expect(configure.mock.invocationCallOrder[0]).toBeLessThan(setKeyValueStorage.mock.invocationCallOrder[0]!);
    await expect(client.restoreSession()).resolves.toEqual({ username: "planner@example.test" });
    await expect(client.getAccessToken()).resolves.toBe("access-token");
    expect(fetchAuthSession).toHaveBeenCalledWith();
  });

  it("uses Amplify forced session refresh only when the cloud adapter requests a refresh", async () => {
    const client = createAmplifyAuthClient(config);
    await expect(client.refreshAccessToken()).resolves.toBe("access-token");
    expect(fetchAuthSession).toHaveBeenCalledWith({ forceRefresh: true });
  });

  it("reports session restoration failures rather than treating them as signed-out sessions", async () => {
    const client = createAmplifyAuthClient(config);
    getCurrentUser.mockRejectedValueOnce(new Error("private identity detail"));
    await expect(client.restoreSession()).rejects.toThrow("Authentication session could not be restored.");
  });

  it("supports sign-in challenges, successful sign-in, and sign-out", async () => {
    const client = createAmplifyAuthClient(config);
    signIn.mockResolvedValueOnce({ isSignedIn: false, nextStep: { signInStep: "CONFIRM_SIGN_IN_WITH_SMS_CODE" } });
    await expect(client.signIn("planner", "secret")).resolves.toEqual({
      user: null, nextStep: "CONFIRM_SIGN_IN_WITH_SMS_CODE",
    });
    confirmSignIn.mockResolvedValueOnce({ isSignedIn: true, nextStep: { signInStep: "DONE" } });
    await expect(client.confirmSignIn("123456")).resolves.toEqual({
      user: { username: "planner@example.test" }, nextStep: null,
    });
    await client.signOut();
    expect(signIn).toHaveBeenCalledWith({ username: "planner", password: "secret" });
    expect(confirmSignIn).toHaveBeenCalledWith({ challengeResponse: "123456" });
    expect(signOut).toHaveBeenCalledOnce();
  });

  it("returns no token when Amplify has no access token and safely notifies on retrieval failure", async () => {
    const client = createAmplifyAuthClient(config);
    fetchAuthSession.mockResolvedValueOnce(session(null));
    await expect(client.getAccessToken()).resolves.toBeNull();
    const unauthorized = vi.fn();
    client.onUnauthorized?.(unauthorized);
    fetchAuthSession.mockRejectedValueOnce(new Error("private session detail"));
    await expect(client.getAccessToken()).rejects.toThrow("Authentication session unavailable.");
    expect(unauthorized).toHaveBeenCalledOnce();
    expect(signOut).toHaveBeenCalledOnce();
  });
});
