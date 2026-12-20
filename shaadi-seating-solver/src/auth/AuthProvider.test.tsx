import { afterEach, describe, expect, it, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { AuthProvider, useAuthentication } from "./AuthProvider.js";
import type { AuthClient } from "./types.js";

afterEach(cleanup);

function Probe() {
  const auth = useAuthentication();
  return <section>
    <p data-testid="status">{auth.status}</p>
    <p data-testid="user">{auth.user?.username ?? "none"}</p>
    <p role="alert">{auth.error}</p>
    <button type="button" onClick={() => { void auth.signIn("planner", "password"); }}>Sign in</button>
    <button type="button" onClick={() => { void auth.confirmSignIn("123456"); }}>Confirm challenge</button>
    <button type="button" onClick={() => { void auth.signOut(); }}>Sign out</button>
  </section>;
}

function makeClient(overrides: Partial<AuthClient> = {}): AuthClient {
  return {
    getAccessToken: vi.fn().mockResolvedValue("access-token"),
    refreshAccessToken: vi.fn().mockResolvedValue("access-token"),
    restoreSession: vi.fn().mockResolvedValue(null),
    signIn: vi.fn().mockResolvedValue({ user: { username: "planner" }, nextStep: null }),
    confirmSignIn: vi.fn().mockResolvedValue({ user: { username: "planner" }, nextStep: null }),
    signOut: vi.fn().mockResolvedValue(undefined),
    handleUnauthorized: vi.fn(),
    onUnauthorized: vi.fn(() => () => undefined),
    ...overrides,
  };
}

describe("authentication provider", () => {
  it("restores an existing session and exposes only display identity", async () => {
    const client = makeClient({ restoreSession: vi.fn().mockResolvedValue({ username: "planner@example.test" }) });
    render(<AuthProvider client={client}><Probe /></AuthProvider>);
    expect(await screen.findByTestId("status")).toHaveTextContent("authenticated");
    expect(screen.getByTestId("user")).toHaveTextContent("planner@example.test");
  });

  it("handles successful sign-in and sign-out", async () => {
    const client = makeClient();
    render(<AuthProvider client={client}><Probe /></AuthProvider>);
    await waitFor(() => expect(screen.getByTestId("status")).toHaveTextContent("unauthenticated"));
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => expect(screen.getByTestId("status")).toHaveTextContent("authenticated"));
    fireEvent.click(screen.getByRole("button", { name: "Sign out" }));
    await waitFor(() => expect(screen.getByTestId("status")).toHaveTextContent("unauthenticated"));
    expect(client.signOut).toHaveBeenCalledOnce();
  });

  it("shows a sanitized sign-in error and supports a Cognito challenge", async () => {
    const client = makeClient({
      signIn: vi.fn().mockRejectedValue(new Error("private Cognito response")),
    });
    render(<AuthProvider client={client}><Probe /></AuthProvider>);
    await waitFor(() => expect(screen.getByTestId("status")).toHaveTextContent("unauthenticated"));
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Authentication could not be completed");
    expect(screen.getByRole("alert")).not.toHaveTextContent("private Cognito response");

    client.signIn = vi.fn().mockResolvedValue({ user: null, nextStep: "CONFIRM_SIGN_IN_WITH_SMS_CODE" });
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => expect(screen.getByTestId("status")).toHaveTextContent("challenge"));
    fireEvent.click(screen.getByRole("button", { name: "Confirm challenge" }));
    await waitFor(() => expect(screen.getByTestId("status")).toHaveTextContent("authenticated"));
    expect(client.confirmSignIn).toHaveBeenCalledWith("123456");
  });

  it("clears authenticated state after the cloud adapter reports an unauthorized session", async () => {
    let onUnauthorized: (() => void) | undefined;
    const client = makeClient({
      restoreSession: vi.fn().mockResolvedValue({ username: "planner" }),
      onUnauthorized: vi.fn((handler: () => void) => { onUnauthorized = handler; return () => undefined; }),
    });
    render(<AuthProvider client={client}><Probe /></AuthProvider>);
    await waitFor(() => expect(screen.getByTestId("status")).toHaveTextContent("authenticated"));
    act(() => { onUnauthorized?.(); });
    await waitFor(() => expect(screen.getByTestId("status")).toHaveTextContent("unauthenticated"));
    expect(screen.getByRole("alert")).toHaveTextContent("Your session expired");
  });
});
