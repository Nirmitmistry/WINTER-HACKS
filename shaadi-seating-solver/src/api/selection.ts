import { ApplicationApiError, type SeatingApi } from "./domain.js";
import { createCloudApi, type AccessTokenProvider } from "./cloud-api.js";
import { localApi } from "./local-api.js";

export interface ApiEnvironment {
  VITE_API_MODE?: string;
  VITE_CLOUD_API_URL?: string;
  VITE_COGNITO_USER_POOL_ID?: string;
  VITE_COGNITO_USER_POOL_CLIENT_ID?: string;
  VITE_AWS_REGION?: string;
}

export function selectApi(environment: ApiEnvironment, tokenProvider?: AccessTokenProvider): SeatingApi {
  const mode = environment.VITE_API_MODE?.trim() || "local";
  if (mode === "local") return localApi;
  if (mode !== "cloud") {
    throw new ApplicationApiError("configuration", "VITE_API_MODE must be either 'local' or 'cloud'.");
  }
  const apiUrl = environment.VITE_CLOUD_API_URL?.trim();
  if (!apiUrl) {
    throw new ApplicationApiError("configuration", "VITE_CLOUD_API_URL is required when VITE_API_MODE is 'cloud'.");
  }
  if (!tokenProvider) {
    throw new ApplicationApiError("configuration", "Cloud mode requires an authenticated access-token provider.");
  }
  return createCloudApi(apiUrl, tokenProvider);
}
