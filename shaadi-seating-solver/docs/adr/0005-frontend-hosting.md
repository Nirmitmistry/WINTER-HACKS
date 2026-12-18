# ADR 0005: Frontend hosting and delivery

- **Status:** Accepted target design; Amplify Hosting use is subject to free-plan eligibility, allowance and cost review.
- **Date:** 2026-12-18

## Context

The existing UI is a React/TypeScript single-page application built with Vite.
It currently talks to a local Python adapter and has no production authentication
or API configuration. The project already uses Amplify and its architecture docs
name Amplify Hosting.

## Decision

Use Amplify Hosting for the static SPA, subject to eligibility and cost review; branch environments are allowed only if their build and usage remain within approved zero-cost allowances. Route API calls to the authenticated API Gateway
HTTP API; do not put solver or database credentials in frontend build artifacts.
Use GitHub Actions OIDC for backend infrastructure/image deployment. Amplify's
Git integration may build/deploy the frontend directly; avoid having two pipelines
publish the same frontend artifact.

## Alternatives

- S3 + CloudFront: viable and more configurable, but adds direct static hosting
  configuration and invalidation/release steps.
- Amplify Hosting with Amplify-managed backend: viable if Gen 2 deployment model
  and its environment boundaries fit. The Python ARM64 solver and Step Functions
  may require CDK constructs alongside Amplify resources.
- GitHub Actions long-lived access keys: rejected; use short-lived OIDC role
  credentials instead.

## Consequences

- Configure SPA fallback/rewrite, security headers, API base URL and branch
  isolation.
- Treat preview deployments and pull-request code as untrusted; do not expose
  production data or privileged deployment roles to fork builds.
- Choose one owner for frontend deployment to avoid duplicate builds/releases.
- Custom domain, security features, traffic and hosting-region cost remain to be verified. Initial target market is India and proposed backend Region is `ap-south-1`. Amplify Basic is currently listed at $0 with caps, but connected AWS services are billed separately and allowance exhaustion can pause service.

## Remaining implementation decisions

- Choose one deployment pipeline (Amplify Git integration or reviewed CI artifact publishing).
- Define which branches/environments can access synthetic versus real wedding data.
- Review custom domain, security-header and abuse-protection requirements and added costs.

See [Amplify continuous deployment](https://docs.aws.amazon.com/amplify/latest/userguide/continuous-deployment.html)
and [GitHub Actions OIDC with AWS](https://docs.aws.amazon.com/id_id/amplify/latest/userguide/build-with-amplifygen3-github-actions.html).
