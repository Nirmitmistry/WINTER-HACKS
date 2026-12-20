# src (frontend)

React + TypeScript + Vite app. See `docs/FRONTEND.md` for screens, components and accessibility requirements.

```
src/
├── main.tsx
├── App.tsx
├── routes/               # Event setup, Guests, Rules, Plan, Late RSVP
├── components/           # HallCanvas, TableNode, HeatLayer, ConstraintChecklist, ExplainPopover, DiffView, ...
├── lib/
│   ├── amplify.ts        # configured client
│   ├── geometry.ts       # SVG helpers
│   └── warmthScale.ts    # colour and pattern scale
└── styles/
```

## API boundary

`api/types.ts` contains canonical seating problem and solver models.
`api/domain.ts` defines provider-independent event, plan, repair, job and error
types plus the `SeatingApi` interface. `api/local-api.ts` retains the existing
HTTP/SQLite behavior and exposes its synchronous solver workflow through the
selected local adapter. `api/cloud-api.ts` implements the documented `/v1`
routes using runtime decoders from `api/cloud-contract.ts`; it obtains tokens
through an injected provider. `auth/` contains the Amplify Auth client, config
validation and React session provider. `api/selection.ts` selects one adapter
using `VITE_API_MODE` (`local` by default) and `VITE_CLOUD_API_URL`. Cloud mode
also requires `VITE_COGNITO_USER_POOL_ID`, `VITE_COGNITO_USER_POOL_CLIENT_ID`,
and `VITE_AWS_REGION`. Local mode does not initialize Amplify Auth and requires
no Cognito configuration. The cloud client refreshes its session through
Amplify and retries a request at most once after a 401; repeated authentication
failure returns to sign-in. Cognito tokens use Amplify's in-memory storage, so a
page reload requires signing in again; only the non-secret active job/event IDs
are saved in session storage for job recovery. No password, client secret,
access token, or refresh token belongs in a Vite environment variable. The React
app receives the selected adapter once at startup. Local mode retains the full current
workspace; cloud mode uses the cloud API workspace and never falls back to
local routes after cloud errors.

For local development, leave the mode unset or set `VITE_API_MODE=local`.
Cloud configuration is only a frontend adapter setting and does not mean a
cloud API or AWS deployment exists. No cloud backend is currently deployed.

For an explicitly configured cloud frontend, provide non-secret public settings
in the development environment:

```dotenv
VITE_API_MODE=cloud
VITE_CLOUD_API_URL=https://your-api-host.example/v1
VITE_COGNITO_USER_POOL_ID=your-region_examplePoolId
VITE_COGNITO_USER_POOL_CLIENT_ID=examplePublicClientId
VITE_AWS_REGION=your-region
```

Replace every placeholder with values from an independently configured User
Pool and API. Never put passwords, client secrets, access tokens, or refresh
tokens in `VITE_*` settings. The region must match the region prefix of the User
Pool ID. Local mode does not need any of these Cognito values.

## Run

```bash
npm install
npx ampx sandbox      # in another terminal
npm run dev
```

## Rules

- Strict TypeScript; no `any` without a comment.
- Keyboard operable everywhere; warmth never conveyed by colour alone.
- Types for plans and problems come from `docs/DATA_MODEL.md`; do not redefine them ad hoc.
