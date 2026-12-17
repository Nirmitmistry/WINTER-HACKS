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
