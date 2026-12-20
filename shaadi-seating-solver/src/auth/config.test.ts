import { describe, expect, it } from "vitest";
import { readCognitoConfig } from "./config.js";

describe("Cognito frontend configuration", () => {
  it("accepts a complete pool, client, and matching region without exposing values in errors", () => {
    expect(readCognitoConfig({
      VITE_COGNITO_USER_POOL_ID: "ap-south-1_ExamplePool",
      VITE_COGNITO_USER_POOL_CLIENT_ID: "exampleclient123",
      VITE_AWS_REGION: "ap-south-1",
    })).toEqual({
      userPoolId: "ap-south-1_ExamplePool",
      userPoolClientId: "exampleclient123",
      region: "ap-south-1",
    });
  });

  it.each([
    {},
    { VITE_COGNITO_USER_POOL_ID: "ap-south-1_Pool", VITE_AWS_REGION: "ap-south-1" },
    { VITE_COGNITO_USER_POOL_ID: "ap-south-1_Pool", VITE_COGNITO_USER_POOL_CLIENT_ID: "client", VITE_AWS_REGION: "us-east-1" },
    { VITE_COGNITO_USER_POOL_ID: "not-a-pool-id", VITE_COGNITO_USER_POOL_CLIENT_ID: "client", VITE_AWS_REGION: "ap-south-1" },
  ])("fails closed for missing or inconsistent configuration", (environment) => {
    expect(() => readCognitoConfig(environment)).toThrow("valid Cognito User Pool ID");
    expect(() => readCognitoConfig(environment)).toThrowError(/matching AWS region/);
  });
});
