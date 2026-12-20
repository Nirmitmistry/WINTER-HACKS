import type { Diff, RepairResult, SolverProblem, SolverSolution } from "./types.js";

/** Safe schema errors shared by the local and cloud DTO decoders. */
export class DomainPayloadError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "DomainPayloadError";
  }
}

type JsonObject = Record<string, unknown>;

function object(value: unknown, label: string): JsonObject {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new DomainPayloadError(`The service returned an invalid ${label}.`);
  }
  return value as JsonObject;
}

function finite(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function integer(value: unknown, minimum = 0): value is number {
  return Number.isSafeInteger(value) && (value as number) >= minimum;
}

function string(value: unknown): value is string {
  return typeof value === "string";
}

function stringList(value: unknown): value is string[] {
  return Array.isArray(value) && value.every(string);
}

function stringMap(value: unknown): value is Record<string, string> {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    && Object.values(value).every(string);
}

function nullableObject(value: unknown): value is JsonObject | null {
  return value === null || (typeof value === "object" && value !== null && !Array.isArray(value));
}

function validatePoint(value: unknown, label: string): void {
  const point = object(value, label);
  if (!finite(point.x) || !finite(point.y)) throw new DomainPayloadError(`The service returned an invalid ${label}.`);
}

function validateProblem(value: unknown): SolverProblem {
  const problem = object(value, "event problem");
  const hall = object(problem.hall, "event hall");
  const sources = hall.sources;
  const tables = problem.tables;
  const households = problem.households;
  const guests = problem.guests;
  const rules = problem.rules;
  const objectLists = [sources, tables, households, guests, rules];
  if (!integer(problem.version, 1) || !integer(problem.seed) || objectLists.some((items) => !Array.isArray(items))) {
    throw new DomainPayloadError("The service returned an invalid event problem.");
  }

  for (const valueSource of sources as unknown[]) {
    const source = object(valueSource, "hall source");
    if (!string(source.id) || !["door", "window", "vent", "heater"].includes(String(source.kind))
      || !finite(source.strength) || !finite(source.radius)) {
      throw new DomainPayloadError("The service returned an invalid hall source.");
    }
    validatePoint(source.pos, "hall source position");
  }

  for (const valueTable of tables as unknown[]) {
    const table = object(valueTable, "table");
    if (!string(table.id) || !string(table.label) || !integer(table.capacity, 1)
      || !integer(table.wheelchairBays) || typeof table.accessible !== "boolean"
      || (table.reserved !== undefined && typeof table.reserved !== "boolean")
      || ![table.warmthOverride, table.warmth, table.draught].every((entry) => entry === undefined || finite(entry))) {
      throw new DomainPayloadError("The service returned an invalid table.");
    }
    validatePoint(table.pos, "table position");
  }

  for (const valueHousehold of households as unknown[]) {
    const household = object(valueHousehold, "household");
    if (!string(household.id) || !string(household.name) || !stringList(household.guestIds)
      || !["bride", "groom", "both"].includes(String(household.side))
      || !["critical", "high", "normal"].includes(String(household.tier))
      || !integer(household.size, 1) || !integer(household.seatCost, 1)
      || (household.pinnedTableId !== undefined && !string(household.pinnedTableId))
      || (household.splittable !== undefined && typeof household.splittable !== "boolean")) {
      throw new DomainPayloadError("The service returned an invalid household.");
    }
  }

  const needValues = ["draught_sensitive", "wheelchair", "infant", "child", "vip", "medical"];
  for (const valueGuest of guests as unknown[]) {
    const guest = object(valueGuest, "guest");
    if (!string(guest.id) || !string(guest.name) || !string(guest.householdId)
      || !Array.isArray(guest.needs) || !guest.needs.every((need) => needValues.includes(String(need)))
      || (guest.age !== undefined && !finite(guest.age))) {
      throw new DomainPayloadError("The service returned an invalid guest.");
    }
  }

  for (const valueRule of rules as unknown[]) {
    const rule = object(valueRule, "seating rule");
    if (!string(rule.id)) throw new DomainPayloadError("The service returned an invalid seating rule.");
    if (rule.kind === "separate") {
      if (!string(rule.a) || !string(rule.b) || (rule.minDistance !== undefined && !finite(rule.minDistance))) {
        throw new DomainPayloadError("The service returned an invalid separation rule.");
      }
    } else if (rule.kind === "together") {
      if (!string(rule.a) || !string(rule.b)) throw new DomainPayloadError("The service returned an invalid together rule.");
    } else if (rule.kind === "near") {
      if (!string(rule.a) || !string(rule.b) || !finite(rule.weight)) throw new DomainPayloadError("The service returned an invalid proximity rule.");
    } else if (rule.kind === "avoid_table") {
      if (!string(rule.subject) || !string(rule.tableId)) throw new DomainPayloadError("The service returned an invalid table-avoidance rule.");
    } else {
      throw new DomainPayloadError("The service returned an unsupported seating rule.");
    }
  }

  if (!nullableObject(problem.weights) || problem.weights === null
    || !nullableObject(problem.options) || problem.options === null) {
    throw new DomainPayloadError("The service returned invalid event settings.");
  }
  return problem as unknown as SolverProblem;
}

function validateMetrics(value: unknown): void {
  const metrics = object(value, "solver metrics");
  const fields = ["violations", "avgWarmth", "minWarmthNormal", "minWarmthCritical", "freeSeats", "tablesWithSlack", "solveMs"];
  if (fields.some((field) => !finite(metrics[field]))) throw new DomainPayloadError("The service returned invalid solver metrics.");
}

function validateExplanations(value: unknown): void {
  const explanations = object(value, "solver explanations");
  for (const explanationValue of Object.values(explanations)) {
    const explanation = object(explanationValue, "household explanation");
    if (!string(explanation.table) || !integer(explanation.warmthRank, 1) || !Array.isArray(explanation.whyNotBetter)) {
      throw new DomainPayloadError("The service returned an invalid household explanation.");
    }
    for (const reasonValue of explanation.whyNotBetter) {
      const reason = object(reasonValue, "explanation reason");
      if (!string(reason.table) || !string(reason.blockedBy)) {
        throw new DomainPayloadError("The service returned an invalid explanation reason.");
      }
    }
  }
}

function validateDiagnostics(value: unknown): void {
  const diagnostics = object(value, "solver diagnostics");
  if (!stringList(diagnostics.reasons) || !stringList(diagnostics.suggestions) || !stringList(diagnostics.relaxedGroups)) {
    throw new DomainPayloadError("The service returned invalid solver diagnostics.");
  }
}

function validateSolution(value: unknown): SolverSolution {
  const solution = object(value, "solver result");
  if (!["optimal", "feasible", "infeasible", "error"].includes(String(solution.status))
    || !string(solution.engine) || !integer(solution.seed) || !stringMap(solution.assignments)) {
    throw new DomainPayloadError("The service returned an invalid solver result.");
  }
  if (solution.metrics !== null) validateMetrics(solution.metrics);
  if (solution.explanations !== null) validateExplanations(solution.explanations);
  if (solution.diagnostics !== null) validateDiagnostics(solution.diagnostics);
  return solution as unknown as SolverSolution;
}

export function decodeSolverProblem(value: unknown): SolverProblem {
  return validateProblem(value);
}

export function decodeSolverSolution(value: unknown): SolverSolution {
  return validateSolution(value);
}

export function decodeRepairResult(value: unknown): RepairResult {
  const result = object(value, "repair result");
  if (!["PROPOSED", "INFEASIBLE", "ERROR"].includes(String(result.status))) {
    throw new DomainPayloadError("The service returned an invalid repair result.");
  }
  const problem = validateProblem(result.problem);
  const solution = validateSolution(result.solution);
  const diffValue = object(result.diff, "repair diff");
  if (!Array.isArray(diffValue.moved) || !stringList(diffValue.added) || !stringList(diffValue.removed)
    || !integer(diffValue.moves) || !integer(diffValue.tier)) {
    throw new DomainPayloadError("The service returned an invalid repair diff.");
  }
  const moved = diffValue.moved as unknown[];
  for (const moveValue of moved) {
    const move = object(moveValue, "repair movement");
    if (!string(move.householdId) || !string(move.from) || !string(move.to) || !string(move.reason)) {
      throw new DomainPayloadError("The service returned an invalid repair movement.");
    }
  }
  const metricsDelta = object(diffValue.metricsDelta, "repair metrics delta");
  if (!finite(metricsDelta.avgWarmth) || !finite(metricsDelta.minWarmthNormal)
    || !stringMap(result.previousAssignments) || !stringMap(result.updatedAssignments)
    || !integer(result.guestsAffected) || !stringList(result.deactivatedRuleIds) || !string(result.summary)) {
    throw new DomainPayloadError("The service returned an invalid repair result.");
  }
  const diff: Diff = {
    moved: moved as Diff["moved"],
    added: diffValue.added,
    removed: diffValue.removed,
    metricsDelta: { avgWarmth: metricsDelta.avgWarmth, minWarmthNormal: metricsDelta.minWarmthNormal },
    moves: diffValue.moves,
    tier: diffValue.tier,
  };
  return {
    status: result.status as RepairResult["status"],
    problem,
    solution,
    diff,
    previousAssignments: result.previousAssignments,
    updatedAssignments: result.updatedAssignments,
    guestsAffected: result.guestsAffected,
    deactivatedRuleIds: result.deactivatedRuleIds,
    summary: result.summary,
  };
}
