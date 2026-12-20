import { ApplicationApiError } from "../api/domain.js";

export interface CognitoFrontendConfig {
  userPoolId: string;
  userPoolClientId: string;
  region: string;
}

export interface CognitoEnvironment {
  VITE_COGNITO_USER_POOL_ID?: string;
  VITE_COGNITO_USER_POOL_CLIENT_ID?: string;
  VITE_AWS_REGION?: string;
}

const REGION_PATTERN = /^[a-z]{2}(?:-gov)?-[a-z]+-\d+$/;
const POOL_PATTERN = /^([a-z]{2}(?:-gov)?-[a-z]+-\d+)_([A-Za-z0-9]+)$/;
const CLIENT_PATTERN = /^[A-Za-z0-9]+$/;

export function readCognitoConfig(environment: CognitoEnvironment): CognitoFrontendConfig {
  const userPoolId = environment.VITE_COGNITO_USER_POOL_ID?.trim() ?? "";
  const userPoolClientId = environment.VITE_COGNITO_USER_POOL_CLIENT_ID?.trim() ?? "";
  const region = environment.VITE_AWS_REGION?.trim() ?? "";
  const poolMatch = POOL_PATTERN.exec(userPoolId);

  if (!poolMatch || !CLIENT_PATTERN.test(userPoolClientId) || !REGION_PATTERN.test(region)
    || poolMatch[1] !== region) {
    throw new ApplicationApiError(
      "configuration",
      "Cloud mode requires valid Cognito User Pool ID, app client ID, and matching AWS region settings.",
    );
  }

  return { userPoolId, userPoolClientId, region };
}
