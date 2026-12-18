# ADR 0003: Planner authentication and event authorization

- **Status:** Accepted target design; not implemented.
- **Date:** 2026-12-18

## Context

The local application has no authentication or event ownership. Cloud records will
contain names, age, accessibility needs, household membership, rules and seating
assignments. A valid login token alone must not grant access to every event.

## Decision

Use Amazon Cognito User Pools for authentication and an API Gateway HTTP API JWT
authorizer for token validation. The application API derives the actor from
verified JWT `sub` and performs a server-side single-owner check on every read,
write, job, plan, repair and export. Collaboration, invitations and shared
ownership are deferred; no membership API is exposed in v1.

## Alternatives

- API Gateway REST API Cognito authorizer: viable, but HTTP API JWT authorization
  matches the proposed REST routes and lower-complexity application boundary.
- AppSync auth and per-model rules: useful if subscriptions and GraphQL are selected;
  not needed for the current REST contract.
- Custom password storage or a custom JWT authorizer: rejected; it adds security
  responsibilities without a current requirement.

## Consequences

- Cognito UI/configuration and token handling must be added to the frontend.
- Backend ownership checks remain mandatory; client-side hiding is not authorization.
- Future collaboration requires a separately approved role model, invitation/revocation flows and authorization tests.
- MFA, social identity federation, account recovery, region and residency remain
  product/security decisions.

## Remaining implementation decisions

- Select sign-in methods, MFA policy and account recovery flow.
- Verify Cognito/API availability and account access in proposed `ap-south-1`; India maps to Sydney in the new Free account experience.
- Confirm guest-data residency and compliance requirements.

See [HTTP API JWT authorizers](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-jwt-authorizer.html)
and [Cognito/API Gateway access](https://docs.aws.amazon.com/cognito/latest/developerguide/user-pool-accessing-resources-api-gateway-and-lambda.html).
