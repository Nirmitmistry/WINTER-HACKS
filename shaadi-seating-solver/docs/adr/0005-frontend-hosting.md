# ADR 0005: Frontend hosting and delivery

- **Status:** Superseded by the Phase 17.6.3 Free Plan decision. S3 + CloudFront is the hosting candidate, subject to account/Region/feature and cost verification; Amplify Hosting is not in the reviewed public Free Plan service list.
- **Date:** 2026-12-18

## Context

The existing UI is a React/TypeScript single-page application built with Vite.
It currently talks to a local Python adapter and has no production authentication
or API configuration. The project already uses Amplify and its architecture docs
name Amplify Hosting.

## Decision

Use S3 + CloudFront for the static SPA only if the exact features are eligible
under the verified Free Plan in the selected project Region and the estimated
usage remains within available eligible credits. The user-authorized maximum
out-of-pocket spend is ₹0. Route API calls to the authenticated API Gateway HTTP
API; do not put solver or database credentials in frontend build artifacts. Use
one reviewed short-lived deployment identity and avoid long-lived access keys.

## Alternatives

- Amplify Hosting: not in the reviewed public Free Plan supported-service list;
  do not select unless updated official/account evidence shows eligible access.
- Amplify-managed backend: not part of the selected architecture. The Python
  ARM64 solver and Step Functions require a separate reviewed deployment design.
- GitHub Actions long-lived access keys: rejected; use short-lived OIDC role
  credentials instead.

## Consequences

- Configure SPA fallback/rewrite, security headers, API base URL and cache
  invalidation for the chosen S3/CloudFront distribution.
- Treat preview deployments and pull-request code as untrusted; do not expose
  production data or privileged deployment roles to fork builds.
- Choose one owner for frontend deployment to avoid duplicate builds/releases.
- Custom domain, security features, traffic and hosting-region cost remain to be verified. Initial target market is India and proposed backend Region is `ap-south-1`. S3 and CloudFront are listed in the reviewed Free Plan service set, but account-specific feature access and usage cost are unverified. Available credits may be used only for eligible project usage; out-of-pocket spend is ₹0.

## Remaining implementation decisions

- Choose one reviewed pipeline for publishing static artifacts to S3 and
  invalidating CloudFront, with no paid-only identity or hosting feature.
- Define which branches/environments can access synthetic versus real wedding data.
- Review custom domain, security-header and abuse-protection requirements and added costs.

See [Amplify continuous deployment](https://docs.aws.amazon.com/amplify/latest/userguide/continuous-deployment.html)
and [GitHub Actions OIDC with AWS](https://docs.aws.amazon.com/id_id/amplify/latest/userguide/build-with-amplifygen3-github-actions.html).
