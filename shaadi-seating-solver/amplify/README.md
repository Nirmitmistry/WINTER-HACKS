# amplify

Amplify Gen 2 backend (TypeScript and CDK).

```
amplify/
├── backend.ts                      # defineBackend + Step Functions + Python Lambdas (CDK)
├── auth/resource.ts                # Cognito
├── data/resource.ts                # models and custom mutations (requestPlan, requestRepair, verifyPlan)
└── functions/
    ├── start-planning/             # loads data, builds Problem, StartExecution
    ├── save-plan/                  # writes Plan via the Amplify Data client
    └── verify-plan/                # synchronous invoke of the Python verifier
```

## Commands

```bash
npx ampx sandbox                    # personal sandbox; watches and redeploys
npx ampx sandbox delete             # tear it down when done
make build-solver                   # must run before deploy: produces solver/dist
```

## Notes

- Python Lambdas are defined with CDK in `backend.ts` and use `solver/dist` as code.
- Before editing anything here, fetch the current Amplify Gen 2 docs (functions, data, custom resources). See `docs/ARCHITECTURE.md` and `docs/WORKFLOWS.md`.
- Keep IAM least-privilege: `start-planning` may start the two state machines only.
