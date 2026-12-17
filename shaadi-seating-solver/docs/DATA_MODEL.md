# Data Model

Change this document before changing code. Units: metres for geometry, integers for scores.

## 1. Domain types (TypeScript-style)

```ts
type Point = { x: number; y: number };               // hall origin top-left, metres

type SourceKind = 'door' | 'window' | 'vent' | 'heater';
interface HallSource {
  id: string; kind: SourceKind; pos: Point;
  strength: number;                                   // 0..1
  radius: number;                                     // metres of influence
}

interface Table {
  id: string; label: string; pos: Point;
  capacity: number;                                   // default 10
  wheelchairBays: number;                             // default 0, accessible tables 1..2
  accessible: boolean;                                // clear path >= 1.2 m to an aisle
  warmthOverride?: number;                            // 0..100, planner override
  reserved?: boolean;                                 // e.g. head table; excluded from solve
  // computed in normalize:
  warmth?: number;                                    // 0..100
  draught?: number;                                   // 0..1
}

type Need = 'draught_sensitive' | 'wheelchair' | 'infant' | 'child' | 'vip' | 'medical';
interface Guest {
  id: string; name: string; householdId: string;
  age?: number; needs: Need[];
}

type Tier = 'critical' | 'high' | 'normal';           // derived from needs, overridable
interface Household {
  id: string; name: string; guestIds: string[];
  side: 'bride' | 'groom' | 'both';
  tier: Tier;
  pinnedTableId?: string;                             // never moved by repair
  splittable?: boolean;
}

type Rule =
  | { id: string; kind: 'separate'; a: string; b: string; minDistance?: number } // guest IDs
  | { id: string; kind: 'together'; a: string; b: string }                       // hard
  | { id: string; kind: 'near'; a: string; b: string; weight: number }           // soft
  | { id: string; kind: 'avoid_table'; subject: string; tableId: string };
```

Rules reference **guest IDs**; `normalize` maps them to household IDs and rejects a rule whose two guests share a household.

## 2. Solver contract (JSON, stable)

```jsonc
// Problem
{
  "version": 1,
  "seed": 42,
  "hall": { "sources": [ /* HallSource */ ] },
  "tables": [ /* Table */ ],
  "households": [ /* Household with computed size and seatCost */ ],
  "rules": [ /* Rule */ ],
  "weights": { "tier": {"critical": 3, "high": 2, "normal": 1},
               "fairNormal": 50, "fairCritical": 200, "affinity": 10,
               "slack": 5, "move": 100 },
  "options": { "timeLimitSec": 20, "workers": 2, "variants": ["balanced","warmth_first","affinity_first"],
               "draughtThreshold": 0.30, "wheelchairSeatCost": 2 }
}

// Solution
{
  "status": "optimal | feasible | infeasible | error",
  "engine": "cpsat | heuristic",
  "seed": 42,
  "assignments": { "<householdId>": "<tableId>" },
  "metrics": { "violations": 0, "avgWarmth": 61.2, "minWarmthNormal": 38, "minWarmthCritical": 74,
               "freeSeats": 48, "tablesWithSlack": 31, "solveMs": 4120 },
  "explanations": { "<householdId>": { "table": "T07", "warmthRank": 4,
                    "whyNotBetter": [ { "table": "T02", "blockedBy": "capacity" } ] } },
  "diagnostics": null
}

// Delta (late change)
{ "kind": "add_household | resize | cancel | add_rule | remove_table",
  "payload": { /* kind specific */ }, "receivedAt": "ISO-8601" }

// Diff
{ "moved": [ { "householdId": "...", "from": "T07", "to": "T09", "reason": "free capacity for H88" } ],
  "added": ["H88"], "removed": [],
  "metricsDelta": { "avgWarmth": -0.4, "minWarmthNormal": 0 }, "moves": 1, "tier": 1 }
```

`seatCost(household) = sum over guests of (2 if wheelchair else 1)` using `options.wheelchairSeatCost`.

## 3. Derived values (physics)

```
draught(t) = clamp( sum over door/window/vent sources s of  s.strength * max(0, 1 - dist(t, s)/s.radius), 0, 1 )
heat(t)    = clamp( sum over heater sources s of           s.strength * max(0, 1 - dist(t, s)/s.radius), 0, 1 )
warmth(t)  = round( 100 * clamp(0.5 + 0.6*heat(t) - 0.6*draught(t), 0, 1) )     // unless warmthOverride
```

Defaults are tunable in `settings`; the UI heat map is drawn from `warmth`.

## 4. Amplify Data schema sketch

Sketch only. Verify syntax against the current Amplify Gen 2 docs before using.

```ts
// amplify/data/resource.ts
const schema = a.schema({
  Event: a.model({
    name: a.string().required(),
    date: a.date(),
    hall: a.json(),            // sources
    settings: a.json(),        // thresholds, weights
    tables: a.hasMany('HallTable', 'eventId'),
    households: a.hasMany('Household', 'eventId'),
    rules: a.hasMany('Rule', 'eventId'),
    plans: a.hasMany('Plan', 'eventId'),
  }),
  HallTable: a.model({
    eventId: a.id().required(), event: a.belongsTo('Event', 'eventId'),
    label: a.string().required(), x: a.float().required(), y: a.float().required(),
    capacity: a.integer().required(), wheelchairBays: a.integer(), accessible: a.boolean(),
    warmthOverride: a.integer(), reserved: a.boolean(),
  }),
  Household: a.model({
    eventId: a.id().required(), event: a.belongsTo('Event', 'eventId'),
    name: a.string().required(), side: a.string(), tier: a.string(),
    pinnedTableId: a.string(), guests: a.hasMany('Guest', 'householdId'),
  }),
  Guest: a.model({
    householdId: a.id().required(), household: a.belongsTo('Household', 'householdId'),
    name: a.string().required(), age: a.integer(), needs: a.string().array(),
  }),
  Rule: a.model({
    eventId: a.id().required(), event: a.belongsTo('Event', 'eventId'),
    kind: a.string().required(), a: a.string(), b: a.string(), params: a.json(),
  }),
  Plan: a.model({
    eventId: a.id().required(), event: a.belongsTo('Event', 'eventId'),
    version: a.integer(), status: a.string(),   // RUNNING READY INFEASIBLE PROPOSED COMMITTED ERROR
    assignments: a.json(), metrics: a.json(), explanations: a.json(), diff: a.json(),
    executionArn: a.string(),
  }),
}).authorization((allow) => [allow.owner()]);
```

## 5. Invariants

1. Every non-reserved household appears exactly once in `assignments`.
2. `sum(seatCost)` per table never exceeds capacity.
3. A `COMMITTED` plan has `metrics.violations = 0`.
4. IDs are opaque strings; names are display only.
5. Plans are immutable once `COMMITTED`; a change creates version n+1 with a `diff`.
