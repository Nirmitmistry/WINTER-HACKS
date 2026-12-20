import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App.js";
import "./styles/tokens.css";
import "./styles/app.css";
import { selectApi } from "./api/selection.js";
import { ApplicationApiError } from "./api/domain.js";
import { readCognitoConfig } from "./auth/config.js";
import { AuthProvider } from "./auth/AuthProvider.js";

const root = ReactDOM.createRoot(document.getElementById("root")!);

function showConfigurationError(cause: unknown): void {
  const message = cause instanceof ApplicationApiError
    ? cause.message
    : "The application could not start. Check the non-secret environment settings.";
  root.render(<main role="alert"><h1>Application configuration error</h1><p>{message}</p></main>);
}

async function start(): Promise<void> {
  const environment = import.meta.env;
  const mode = environment.VITE_API_MODE?.trim() || "local";
  if (mode === "local") {
    root.render(<React.StrictMode><App api={selectApi(environment)} /></React.StrictMode>);
    return;
  }

  try {
    if (mode !== "cloud") {
      throw new ApplicationApiError("configuration", "VITE_API_MODE must be either 'local' or 'cloud'.");
    }
    if (!environment.VITE_CLOUD_API_URL?.trim()) {
      throw new ApplicationApiError("configuration", "VITE_CLOUD_API_URL is required when VITE_API_MODE is 'cloud'.");
    }
    const config = readCognitoConfig(environment);
    const { createAmplifyAuthClient } = await import("./auth/amplify-auth.js");
    const authClient = createAmplifyAuthClient(config);
    const api = selectApi(environment, authClient);
    root.render(<React.StrictMode><AuthProvider client={authClient}><App api={api} /></AuthProvider></React.StrictMode>);
  } catch (cause) {
    showConfigurationError(cause);
  }
}

void start();
