"""Deterministic fixture generator for Shaadi Seating Solver."""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOLVER_ROOT = PROJECT_ROOT / "solver"


def _ensure_solver_path() -> None:
    if str(SOLVER_ROOT) not in sys.path:
        sys.path.insert(0, str(SOLVER_ROOT))

_FAMILY_SURNAMES = [
    "Sharma",
    "Verma",
    "Kapoor",
    "Mehta",
    "Patel",
    "Malhotra",
    "Nair",
    "Iyer",
    "Gupta",
    "Bhatia",
    "Khanna",
    "Reddy",
    "Rao",
    "Joshi",
    "Agarwal",
    "Chopra",
    "Sinha",
    "Banerjee",
    "Kulkarni",
    "Desai",
]


def _make_household_sizes(rng: random.Random, count: int, total_guests: int) -> list[int]:
    sizes = [rng.choices([2, 3, 4, 5], weights=[25, 35, 28, 12])[0] for _ in range(count)]
    diff = total_guests - sum(sizes)
    indices = list(range(count))
    while diff != 0:
        rng.shuffle(indices)
        progressed = False
        for idx in indices:
            if diff > 0 and sizes[idx] < 6:
                sizes[idx] += 1
                diff -= 1
                progressed = True
            elif diff < 0 and sizes[idx] > 1:
                sizes[idx] -= 1
                diff += 1
                progressed = True
            if diff == 0:
                break
        if not progressed:
            raise RuntimeError("Could not hit target guest count within household size bounds")
    return sizes


def build_wedding_400(seed: int) -> dict[str, Any]:
    """Build the 400-guest, 118-household, 45-table demo wedding fixture."""
    _ensure_solver_path()
    from seating.io import assess_capacity_and_accessibility, problem_from_dict, problem_to_dict

    rng = random.Random(seed)

    # 36 m x 20 m hall:
    # - Heaters clustered on left-front corner (x=4..11, y=4..8) to create 6 distinctly warm tables
    # - Doors/windows/vents along right/back edges (x=34, y=18) creating cold draught zones
    sources = [
        {
            "id": "SRC_HEAT_1",
            "kind": "heater",
            "pos": {"x": 5.5, "y": 5.5},
            "strength": 0.95,
            "radius": 6.5,
        },
        {
            "id": "SRC_HEAT_2",
            "kind": "heater",
            "pos": {"x": 9.5, "y": 5.5},
            "strength": 0.90,
            "radius": 6.0,
        },
        {
            "id": "SRC_DOOR_1",
            "kind": "door",
            "pos": {"x": 34.0, "y": 10.0},
            "strength": 0.95,
            "radius": 10.0,
        },
        {
            "id": "SRC_WIN_1",
            "kind": "window",
            "pos": {"x": 20.0, "y": 18.5},
            "strength": 0.85,
            "radius": 7.5,
        },
        {
            "id": "SRC_VENT_1",
            "kind": "vent",
            "pos": {"x": 28.0, "y": 2.0},
            "strength": 0.80,
            "radius": 7.0,
        },
    ]

    accessible_indices = {0, 3, 9, 12, 20}
    tables: list[dict[str, Any]] = []
    for idx in range(45):
        row = idx // 9
        col = idx % 9
        x = 4.0 + col * 3.5
        y = 4.0 + row * 3.0
        is_accessible = idx in accessible_indices
        tables.append(
            {
                "id": f"T{idx + 1:02d}",
                "label": f"T{idx + 1:02d}",
                "pos": {"x": x, "y": y},
                "capacity": 10,
                "wheelchairBays": 1 if is_accessible else 0,
                "accessible": is_accessible,
                "reserved": False,
            }
        )

    sizes = _make_household_sizes(rng, count=118, total_guests=400)
    guests: list[dict[str, Any]] = []
    households: list[dict[str, Any]] = []
    guest_seq = 1

    # Tiers: 14 critical, 16 high, 88 normal (total 118)
    wheelchair_households = {0, 14, 30}  # 1 critical + 1 high + 1 normal = 3 wheelchair users

    for h_idx, size in enumerate(sizes):
        h_id = f"H{h_idx + 1:03d}"
        surname = _FAMILY_SURNAMES[h_idx % len(_FAMILY_SURNAMES)]
        if h_idx < 14:
            tier = "critical"
            label_suffix = "Elders" if h_idx < 11 else "Family"
        elif h_idx < 30:
            tier = "high"
            label_suffix = "VIPs"
        else:
            tier = "normal"
            label_suffix = "Family"

        side = rng.choice(["bride", "groom", "both"]) if h_idx >= 30 else (
            "bride" if h_idx % 2 == 0 else "groom"
        )
        guest_ids: list[str] = []
        for member_idx in range(size):
            g_id = f"G{guest_seq:03d}"
            guest_seq += 1
            needs: list[str] = []
            age = rng.randint(18, 62)

            if h_idx < 11 and member_idx == 0:
                needs.append("draught_sensitive")
                age = rng.randint(72, 88)
            elif 11 <= h_idx < 14 and member_idx == 0:
                needs.append("infant" if h_idx % 2 == 1 else "medical")
                age = 1 if "infant" in needs else rng.randint(45, 70)
            elif 14 <= h_idx < 30 and member_idx == 0:
                needs.append("vip")

            if h_idx in wheelchair_households and member_idx == (1 if size > 1 else 0):
                needs.append("wheelchair")

            guests.append(
                {
                    "id": g_id,
                    "name": f"{surname} Guest {guest_seq - 1}",
                    "householdId": h_id,
                    "age": age,
                    "needs": needs,
                }
            )
            guest_ids.append(g_id)

        household_obj: dict[str, Any] = {
            "id": h_id,
            "name": f"{surname} {label_suffix} ({h_idx + 1})",
            "guestIds": guest_ids,
            "side": side,
            "tier": tier,
            "splittable": False,
        }
        if h_idx == 15:
            household_obj["pinnedTableId"] = "T07"
        households.append(household_obj)

    # 1 uncle conflict pair (normal households H031 and H032) + 12 affinity (near) edges
    uncle_a = households[30]["guestIds"][0]
    uncle_b = households[31]["guestIds"][0]
    rules: list[dict[str, Any]] = [
        {
            "id": "R_UNCLES",
            "kind": "separate",
            "a": uncle_a,
            "b": uncle_b,
            "minDistance": 4.0,
        }
    ]

    used_pairs: set[tuple[int, int]] = {(30, 31)}
    affinity_idx = 1
    while affinity_idx <= 12:
        a_idx = rng.randint(32, 117)
        b_idx = rng.randint(32, 117)
        if a_idx == b_idx:
            continue
        pair = (min(a_idx, b_idx), max(a_idx, b_idx))
        if pair in used_pairs:
            continue
        used_pairs.add(pair)
        rules.append(
            {
                "id": f"R_NEAR_{affinity_idx:02d}",
                "kind": "near",
                "a": households[a_idx]["guestIds"][0],
                "b": households[b_idx]["guestIds"][0],
                "weight": rng.randint(6, 10),
            }
        )
        affinity_idx += 1

    raw = {
        "version": 1,
        "seed": seed,
        "hall": {"sources": sources},
        "tables": tables,
        "guests": guests,
        "households": households,
        "rules": rules,
        "weights": {
            "tier": {"critical": 3, "high": 2, "normal": 1},
            "fairNormal": 50,
            "fairCritical": 200,
            "affinity": 10,
            "slack": 5,
            "move": 100,
        },
        "options": {
            "timeLimitSec": 20,
            "workers": 2,
            "variants": ["balanced", "warmth_first", "affinity_first"],
            "draughtThreshold": 0.30,
            "wheelchairSeatCost": 2,
        },
    }
    problem = problem_from_dict(raw)
    warnings = assess_capacity_and_accessibility(problem)
    if warnings:
        raise RuntimeError(f"wedding_400 fixture has warnings: {warnings}")
    return problem_to_dict(problem)


def build_tiny_feasible(seed: int) -> dict[str, Any]:
    """Build a 12-guest, 3-table debugging fixture."""
    _ensure_solver_path()
    from seating.io import problem_from_dict, problem_to_dict

    raw = {
        "version": 1,
        "seed": seed,
        "hall": {
            "sources": [
                {
                    "id": "S_HEAT",
                    "kind": "heater",
                    "pos": {"x": 2.0, "y": 2.0},
                    "strength": 0.9,
                    "radius": 5.0,
                },
                {
                    "id": "S_DOOR",
                    "kind": "door",
                    "pos": {"x": 14.0, "y": 2.0},
                    "strength": 0.9,
                    "radius": 4.0,
                },
            ]
        },
        "tables": [
            {
                "id": "T1",
                "label": "T01",
                "pos": {"x": 2.0, "y": 2.0},
                "capacity": 6,
                "wheelchairBays": 1,
                "accessible": True,
            },
            {
                "id": "T2",
                "label": "T02",
                "pos": {"x": 8.0, "y": 2.0},
                "capacity": 5,
                "wheelchairBays": 0,
                "accessible": False,
            },
            {
                "id": "T3",
                "label": "T03",
                "pos": {"x": 13.0, "y": 2.0},
                "capacity": 6,
                "wheelchairBays": 0,
                "accessible": False,
            },
        ],
        "guests": [
            {
                "id": "G1",
                "name": "Dadi",
                "householdId": "H1",
                "age": 78,
                "needs": ["draught_sensitive", "wheelchair"],
            },
            {"id": "G2", "name": "Dada", "householdId": "H1", "age": 80, "needs": []},
            {"id": "G3", "name": "Raju Uncle", "householdId": "H2", "age": 55, "needs": []},
            {"id": "G4", "name": "Rani Aunt", "householdId": "H2", "age": 52, "needs": []},
            {"id": "G5", "name": "Sonu", "householdId": "H2", "age": 24, "needs": []},
            {"id": "G6", "name": "Suresh Uncle", "householdId": "H3", "age": 59, "needs": []},
            {"id": "G7", "name": "Meena Aunt", "householdId": "H3", "age": 56, "needs": []},
            {"id": "G8", "name": "Priya", "householdId": "H3", "age": 26, "needs": []},
            {"id": "G9", "name": "Karan", "householdId": "H4", "age": 30, "needs": []},
            {"id": "G10", "name": "Neha", "householdId": "H4", "age": 29, "needs": []},
            {"id": "G11", "name": "Aarav", "householdId": "H4", "age": 6, "needs": ["child"]},
            {"id": "G12", "name": "Diya", "householdId": "H4", "age": 4, "needs": ["child"]},
        ],
        "households": [
            {
                "id": "H1",
                "name": "Elders",
                "guestIds": ["G1", "G2"],
                "side": "bride",
                "tier": "critical",
            },
            {
                "id": "H2",
                "name": "Raju Family",
                "guestIds": ["G3", "G4", "G5"],
                "side": "bride",
                "tier": "normal",
            },
            {
                "id": "H3",
                "name": "Suresh Family",
                "guestIds": ["G6", "G7", "G8"],
                "side": "groom",
                "tier": "normal",
            },
            {
                "id": "H4",
                "name": "Karan Family",
                "guestIds": ["G9", "G10", "G11", "G12"],
                "side": "both",
                "tier": "normal",
            },
        ],
        "rules": [
            {"id": "R1", "kind": "separate", "a": "G3", "b": "G6", "minDistance": 4.0},
            {"id": "R2", "kind": "near", "a": "G3", "b": "G9", "weight": 8},
        ],
    }
    return problem_to_dict(problem_from_dict(raw))


def build_all_want_warm(seed: int) -> dict[str, Any]:
    """Build a warmth-contention stress problem with most households critical."""
    _ensure_solver_path()
    from seating.io import problem_from_dict, problem_to_dict

    rng = random.Random(seed + 1)
    sources = [
        {
            "id": "S_HEAT_1",
            "kind": "heater",
            "pos": {"x": 4.0, "y": 4.0},
            "strength": 0.95,
            "radius": 5.5,
        },
        {
            "id": "S_DOOR_1",
            "kind": "door",
            "pos": {"x": 20.0, "y": 12.0},
            "strength": 0.95,
            "radius": 6.0,
        },
    ]
    tables: list[dict[str, Any]] = []
    for idx in range(20):
        row = idx // 5
        col = idx % 5
        tables.append(
            {
                "id": f"T{idx + 1:02d}",
                "label": f"T{idx + 1:02d}",
                "pos": {"x": 3.0 + col * 4.0, "y": 3.0 + row * 3.0},
                "capacity": 10,
                "wheelchairBays": 1 if idx < 2 else 0,
                "accessible": idx < 2,
            }
        )

    sizes = _make_household_sizes(rng, count=42, total_guests=150)
    guests: list[dict[str, Any]] = []
    households: list[dict[str, Any]] = []
    g_seq = 1
    for h_idx, size in enumerate(sizes):
        h_id = f"H{h_idx + 1:03d}"
        is_crit = h_idx < 30
        g_ids: list[str] = []
        for m_idx in range(size):
            g_id = f"G{g_seq:03d}"
            g_seq += 1
            needs = ["draught_sensitive"] if is_crit and m_idx == 0 else []
            guests.append(
                {
                    "id": g_id,
                    "name": f"Stress Guest {g_seq - 1}",
                    "householdId": h_id,
                    "age": 72 if is_crit else 35,
                    "needs": needs,
                }
            )
            g_ids.append(g_id)
        households.append(
            {
                "id": h_id,
                "name": f"Contention Family {h_idx + 1}",
                "guestIds": g_ids,
                "side": "bride" if h_idx % 2 == 0 else "groom",
                "tier": "critical" if is_crit else "normal",
            }
        )

    raw = {
        "version": 1,
        "seed": seed,
        "hall": {"sources": sources},
        "tables": tables,
        "guests": guests,
        "households": households,
        "rules": [],
    }
    return problem_to_dict(problem_from_dict(raw))


def build_tight_capacity(seed: int) -> dict[str, Any]:
    """Build a fixture where total seatCost equals total capacity minus 2."""
    _ensure_solver_path()
    from seating.io import problem_from_dict, problem_to_dict

    rng = random.Random(seed + 2)
    tables = [
        {
            "id": f"T{i + 1:02d}",
            "label": f"T{i + 1:02d}",
            "pos": {"x": 3.0 + (i % 5) * 3.5, "y": 4.0 + (i // 5) * 4.0},
            "capacity": 10,
            "wheelchairBays": 1 if i == 0 else 0,
            "accessible": i == 0,
        }
        for i in range(10)
    ]
    # 100 total seats; 1 wheelchair guest adds +1 extra seatCost, so 97 guests -> 98 seatCost
    sizes = _make_household_sizes(rng, count=28, total_guests=97)
    guests: list[dict[str, Any]] = []
    households: list[dict[str, Any]] = []
    g_seq = 1
    for h_idx, size in enumerate(sizes):
        h_id = f"H{h_idx + 1:03d}"
        g_ids: list[str] = []
        for m_idx in range(size):
            g_id = f"G{g_seq:03d}"
            g_seq += 1
            needs = ["wheelchair"] if h_idx == 0 and m_idx == 0 else []
            guests.append(
                {
                    "id": g_id,
                    "name": f"Tight Guest {g_seq - 1}",
                    "householdId": h_id,
                    "age": 40,
                    "needs": needs,
                }
            )
            g_ids.append(g_id)
        households.append(
            {
                "id": h_id,
                "name": f"Tight Family {h_idx + 1}",
                "guestIds": g_ids,
                "side": "bride" if h_idx % 2 == 0 else "groom",
                "tier": "critical" if h_idx == 0 else "normal",
            }
        )

    raw = {
        "version": 1,
        "seed": seed,
        "hall": {"sources": []},
        "tables": tables,
        "guests": guests,
        "households": households,
        "rules": [],
    }
    return problem_to_dict(problem_from_dict(raw))


def build_uncles_same_household(seed: int) -> dict[str, Any]:
    """Build an intentionally invalid problem where separated uncles share a household."""
    return {
        "version": 1,
        "seed": seed,
        "hall": {"sources": []},
        "tables": [
            {"id": "T01", "label": "T01", "pos": {"x": 2.0, "y": 2.0}, "capacity": 10},
            {"id": "T02", "label": "T02", "pos": {"x": 8.0, "y": 2.0}, "capacity": 10},
        ],
        "guests": [
            {"id": "G001", "name": "Raju Uncle", "householdId": "H001", "age": 56, "needs": []},
            {"id": "G002", "name": "Suresh Uncle", "householdId": "H001", "age": 59, "needs": []},
            {"id": "G003", "name": "Nisha", "householdId": "H002", "age": 31, "needs": []},
        ],
        "households": [
            {
                "id": "H001",
                "name": "Joint Uncle Household",
                "guestIds": ["G001", "G002"],
                "side": "bride",
                "tier": "normal",
            },
            {
                "id": "H002",
                "name": "Nisha Family",
                "guestIds": ["G003"],
                "side": "groom",
                "tier": "normal",
            },
        ],
        "rules": [
            {"id": "R_CONFLICT", "kind": "separate", "a": "G001", "b": "G002", "minDistance": 4.0}
        ],
    }


def build_no_accessible_table(seed: int) -> dict[str, Any]:
    """Build a valid Problem JSON that is infeasible due to missing accessible tables."""
    _ensure_solver_path()
    from seating.io import problem_from_dict, problem_to_dict

    raw = {
        "version": 1,
        "seed": seed,
        "hall": {"sources": []},
        "tables": [
            {
                "id": f"T{i + 1:02d}",
                "label": f"T{i + 1:02d}",
                "pos": {"x": 2.0 + i * 4.0, "y": 3.0},
                "capacity": 10,
                "wheelchairBays": 0,
                "accessible": False,
            }
            for i in range(4)
        ],
        "guests": [
            {
                "id": "G001",
                "name": "Asha Grandmother",
                "householdId": "H001",
                "age": 79,
                "needs": ["wheelchair", "draught_sensitive"],
            },
            {"id": "G002", "name": "Rohan", "householdId": "H001", "age": 48, "needs": []},
            {"id": "G003", "name": "Vikram", "householdId": "H002", "age": 35, "needs": []},
        ],
        "households": [
            {
                "id": "H001",
                "name": "Asha Elders",
                "guestIds": ["G001", "G002"],
                "side": "bride",
                "tier": "critical",
            },
            {
                "id": "H002",
                "name": "Vikram",
                "guestIds": ["G003"],
                "side": "groom",
                "tier": "normal",
            },
        ],
        "rules": [],
    }
    return problem_to_dict(problem_from_dict(raw))


def build_late_deltas() -> dict[str, dict[str, Any]]:
    """Build the four late-RSVP Delta fixtures targeting wedding_400.json."""
    _ensure_solver_path()
    from seating.io import delta_from_dict, delta_to_dict

    small_family = delta_to_dict(
        delta_from_dict(
            {
                "kind": "add_household",
                "payload": {
                    "household": {
                        "id": "H_LATE_SMALL",
                        "name": "Late Joshi Family",
                        "guestIds": ["G_LATE_1", "G_LATE_2", "G_LATE_3"],
                        "side": "bride",
                        "tier": "normal",
                    },
                    "guests": [
                        {
                            "id": "G_LATE_1",
                            "name": "Late Guest 1",
                            "householdId": "H_LATE_SMALL",
                            "age": 38,
                            "needs": [],
                        },
                        {
                            "id": "G_LATE_2",
                            "name": "Late Guest 2",
                            "householdId": "H_LATE_SMALL",
                            "age": 36,
                            "needs": [],
                        },
                        {
                            "id": "G_LATE_3",
                            "name": "Late Guest 3",
                            "householdId": "H_LATE_SMALL",
                            "age": 9,
                            "needs": ["child"],
                        },
                    ],
                },
                "receivedAt": "2026-12-17T18:00:00Z",
            }
        )
    )

    big_guests = [
        {
            "id": f"G_BIG_{i}",
            "name": f"Late Big Guest {i}",
            "householdId": "H_LATE_BIG",
            "age": 30 + i,
            "needs": [],
        }
        for i in range(1, 10)
    ]
    big_family = delta_to_dict(
        delta_from_dict(
            {
                "kind": "add_household",
                "payload": {
                    "household": {
                        "id": "H_LATE_BIG",
                        "name": "Late Verma Extended Family",
                        "guestIds": [g["id"] for g in big_guests],
                        "side": "groom",
                        "tier": "normal",
                    },
                    "guests": big_guests,
                },
                "receivedAt": "2026-12-17T18:30:00Z",
            }
        )
    )

    cancellation = delta_to_dict(
        delta_from_dict(
            {
                "kind": "cancel",
                "payload": {"householdId": "H050", "reason": "Flight cancelled"},
                "receivedAt": "2026-12-17T19:00:00Z",
            }
        )
    )

    lost_table = delta_to_dict(
        delta_from_dict(
            {
                "kind": "remove_table",
                "payload": {"tableId": "T12", "reason": "Heater failed; table out of service"},
                "receivedAt": "2026-12-17T19:30:00Z",
            }
        )
    )

    return {
        "late_small_family.json": small_family,
        "late_big_family.json": big_family,
        "late_cancellation.json": cancellation,
        "late_lost_table.json": lost_table,
    }


def generate_all(output_dir: Path, seed: int) -> list[Path]:
    """Generate all problem and delta fixtures deterministically into output_dir."""
    output_dir.mkdir(parents=True, exist_ok=True)
    artifacts: dict[str, dict[str, Any]] = {
        "tiny_feasible.json": build_tiny_feasible(seed),
        "wedding_400.json": build_wedding_400(seed),
        "all_want_warm.json": build_all_want_warm(seed),
        "tight_capacity.json": build_tight_capacity(seed),
        "uncles_same_household.json": build_uncles_same_household(seed),
        "no_accessible_table.json": build_no_accessible_table(seed),
        **build_late_deltas(),
    }
    written: list[Path] = []
    for filename, payload in artifacts.items():
        path = output_dir / filename
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        written.append(path)
    return written


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate deterministic Shaadi Seating fixtures.")
    parser.add_argument("--seed", type=int, default=42, help="Random seed (default: 42)")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=PROJECT_ROOT / "fixtures",
        help="Destination directory for JSON fixtures",
    )
    args = parser.parse_args()
    written = generate_all(args.output_dir, args.seed)
    print(f"Generated {len(written)} fixture files in {args.output_dir} with seed={args.seed}")


if __name__ == "__main__":
    main()
