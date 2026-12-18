import { spawn } from "node:child_process";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { createServer } from "node:net";
import { randomUUID } from "node:crypto";
import { fileURLToPath } from "node:url";

const root = resolve(fileURLToPath(new URL("..", import.meta.url)));
const python = resolve(root, "solver/.venv/bin/python");
const temporaryDirectory = await mkdtemp(join(tmpdir(), "shaadi-proxy-test-"));
const adapterPort = await availablePort();
const vitePort = await availablePort();
let adapter;
let vite;

async function availablePort() {
  return new Promise((resolvePort, reject) => {
    const server = createServer();
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      if (!address || typeof address === "string") return reject(new Error("Could not allocate test port."));
      server.close(() => resolvePort(address.port));
    });
  });
}

async function waitFor(url) {
  const deadline = Date.now() + 20_000;
  while (Date.now() < deadline) {
    try {
      const response = await fetch(url);
      if (response.ok) return response;
    } catch {
      await new Promise((resolveWait) => setTimeout(resolveWait, 100));
    }
  }
  throw new Error(`Timed out waiting for local test service: ${url}`);
}

async function json(response) {
  const text = await response.text();
  try { return JSON.parse(text); }
  catch { throw new Error(`Expected JSON from ${response.url}; got a non-JSON response.`); }
}

try {
  adapter = spawn(python, ["scripts/dev_solver_server.py"], {
    cwd: root,
    env: { ...process.env, SHAADI_DB_PATH: join(temporaryDirectory, "events.sqlite3"), SOLVER_PORT: String(adapterPort) },
    stdio: "ignore",
  });
  await waitFor(`http://127.0.0.1:${adapterPort}/events`);
  vite = spawn(process.execPath, ["node_modules/vite/bin/vite.js", "--host", "127.0.0.1", "--port", String(vitePort), "--strictPort"], {
    cwd: root,
    env: { ...process.env, SOLVER_SERVER_URL: `http://127.0.0.1:${adapterPort}` },
    stdio: "ignore",
  });
  const base = `http://127.0.0.1:${vitePort}`;
  await waitFor(`${base}/events`);

  const fixture = JSON.parse(await readFile(join(root, "fixtures/tiny_feasible.json"), "utf8"));
  const eventId = `proxy-test-${randomUUID()}`;
  const createdResponse = await fetch(`${base}/events`, {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ id: eventId, name: "Proxy integration", date: "2027-02-14", problem: fixture }),
  });
  if (createdResponse.status !== 201) throw new Error(`Event create returned ${createdResponse.status}.`);
  const created = (await json(createdResponse)).event;
  if (created.revision !== 1) throw new Error("Created event did not return revision 1.");

  const updatedResponse = await fetch(`${base}/events/${encodeURIComponent(eventId)}`, {
    method: "PUT", headers: { "content-type": "application/json" },
    body: JSON.stringify({ name: "Saved and reopened", date: created.date, problem: fixture, revision: created.revision }),
  });
  if (!updatedResponse.ok) throw new Error(`Event save returned ${updatedResponse.status}.`);
  const updated = (await json(updatedResponse)).event;
  if (updated.revision !== 2 || updated.name !== "Saved and reopened") throw new Error("Event save did not advance its revision.");

  const reopened = (await json(await fetch(`${base}/events/${encodeURIComponent(eventId)}`))).event;
  if (reopened.revision !== 2 || reopened.name !== updated.name) throw new Error("Reopening did not return the saved event.");

  const solveResponse = await fetch(`${base}/api`, {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ operation: "solve", variant: "balanced", problem: fixture }),
  });
  if (!solveResponse.ok) throw new Error(`Tiny fixture solve returned ${solveResponse.status}.`);
  const solution = await json(solveResponse);
  if (!["optimal", "feasible"].includes(solution.status)) throw new Error(`Unexpected solve status ${solution.status}.`);

  const planResponse = await fetch(`${base}/events/${encodeURIComponent(eventId)}/plans`, {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ problem: fixture, solution }),
  });
  if (planResponse.status !== 201) throw new Error(`Plan save returned ${planResponse.status}.`);
  const plan = (await json(planResponse)).plan;
  const history = (await json(await fetch(`${base}/events/${encodeURIComponent(eventId)}/plans`))).plans;
  if (history.length !== 1 || history[0].id !== plan.id) throw new Error("Plan history did not return the saved plan.");

  const acceptedBaseResponse = await fetch(`${base}/events/${encodeURIComponent(eventId)}/plans/${encodeURIComponent(plan.id)}/accept`, {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ revision: reopened.revision }),
  });
  if (!acceptedBaseResponse.ok) throw new Error("Base plan could not be accepted.");
  const acceptedBase = (await json(acceptedBaseResponse)).plan;
  const delta = JSON.parse(await readFile(join(root, "fixtures/late_small_family.json"), "utf8"));
  const sourceEvent = (await json(await fetch(`${base}/events/${encodeURIComponent(eventId)}`))).event;

  async function runRepair() {
    const response = await fetch(`${base}/api`, {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ operation: "repair", problem: fixture, previousSolution: solution, delta }),
    });
    if (!response.ok) throw new Error(`Repair solver returned ${response.status}.`);
    const result = await json(response);
    if (result.status !== "PROPOSED") throw new Error(`Repair was ${result.status}, expected PROPOSED.`);
    return result;
  }

  const rejectedCandidate = await runRepair();
  const rejectedResponse = await fetch(`${base}/events/${encodeURIComponent(eventId)}/repairs`, {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ delta, result: rejectedCandidate, planId: acceptedBase.id, sourceRevision: sourceEvent.revision }),
  });
  if (rejectedResponse.status !== 201) throw new Error("Repair proposal was not persisted.");
  const rejectedRecord = (await json(rejectedResponse)).repair;
  const afterProposal = (await json(await fetch(`${base}/events/${encodeURIComponent(eventId)}`))).event;
  if (afterProposal.revision !== sourceEvent.revision || afterProposal.latestAcceptedPlan.id !== acceptedBase.id) {
    throw new Error("Persisting a proposal changed the event revision or accepted plan.");
  }
  const pendingRecords = (await json(await fetch(`${base}/events/${encodeURIComponent(eventId)}/repairs`))).repairs;
  if (pendingRecords[0].decision !== "PENDING") throw new Error("Pending proposal did not survive reopening.");
  const rejectedAction = await fetch(`${base}/events/${encodeURIComponent(eventId)}/repairs/${encodeURIComponent(rejectedRecord.repairId)}/reject`, {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({}),
  });
  if ((await json(rejectedAction)).repair.decision !== "REJECTED") throw new Error("Repair proposal was not rejected.");
  const afterReject = (await json(await fetch(`${base}/events/${encodeURIComponent(eventId)}`))).event;
  if (afterReject.revision !== sourceEvent.revision || afterReject.latestAcceptedPlan.id !== acceptedBase.id) {
    throw new Error("Rejecting a proposal changed the event revision or accepted plan.");
  }

  const acceptedCandidate = await runRepair();
  const acceptedProposalResponse = await fetch(`${base}/events/${encodeURIComponent(eventId)}/repairs`, {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ delta, result: acceptedCandidate, planId: acceptedBase.id, sourceRevision: sourceEvent.revision }),
  });
  const acceptedProposal = (await json(acceptedProposalResponse)).repair;
  const acceptResponse = await fetch(`${base}/events/${encodeURIComponent(eventId)}/repairs/${encodeURIComponent(acceptedProposal.repairId)}/accept`, {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ revision: sourceEvent.revision }),
  });
  if (!acceptResponse.ok) throw new Error(`Repair acceptance returned ${acceptResponse.status}.`);
  const acceptedRepair = await json(acceptResponse);
  if (acceptedRepair.event.revision !== sourceEvent.revision + 1
    || acceptedRepair.event.latestAcceptedPlan.id !== acceptedRepair.plan.id
    || acceptedRepair.repair.decision !== "ACCEPTED"
    || !acceptedRepair.event.problem.households.some((household) => household.id === "H_LATE_SMALL")) {
    throw new Error("Accepted repair did not atomically publish the candidate state.");
  }

  const stalePlanAccept = await fetch(`${base}/events/${encodeURIComponent(eventId)}/plans/${encodeURIComponent(acceptedBase.id)}/accept`, {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ revision: acceptedRepair.event.revision }),
  });
  if (stalePlanAccept.status !== 409) throw new Error(`Stale plan acceptance returned ${stalePlanAccept.status}, expected 409.`);
  const afterStalePlanAccept = (await json(await fetch(`${base}/events/${encodeURIComponent(eventId)}`))).event;
  if (afterStalePlanAccept.latestAcceptedPlan.id !== acceptedRepair.plan.id) {
    throw new Error("A stale plan replaced the accepted repair plan.");
  }

  const staleCandidate = await fetch(`${base}/events/${encodeURIComponent(eventId)}/repairs`, {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ delta, result: acceptedCandidate, planId: acceptedRepair.plan.id, sourceRevision: acceptedRepair.event.revision }),
  });
  const staleProposal = (await json(staleCandidate)).repair;
  const newerEventResponse = await fetch(`${base}/events/${encodeURIComponent(eventId)}`, {
    method: "PUT", headers: { "content-type": "application/json" },
    body: JSON.stringify({ name: "Newer event revision", date: created.date, problem: acceptedRepair.event.problem, revision: acceptedRepair.event.revision }),
  });
  if (!newerEventResponse.ok) throw new Error("Could not prepare stale repair revision test.");
  const newerEvent = (await json(newerEventResponse)).event;
  const staleAccept = await fetch(`${base}/events/${encodeURIComponent(eventId)}/repairs/${encodeURIComponent(staleProposal.repairId)}/accept`, {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ revision: newerEvent.revision }),
  });
  if (staleAccept.status !== 409) throw new Error(`Stale repair accept returned ${staleAccept.status}, expected 409.`);
  const afterStaleAccept = (await json(await fetch(`${base}/events/${encodeURIComponent(eventId)}`))).event;
  if (afterStaleAccept.revision !== newerEvent.revision
    || afterStaleAccept.latestAcceptedPlan.id !== acceptedRepair.plan.id) {
    throw new Error("Stale repair acceptance changed the newer event or accepted plan.");
  }

  const staleResponse = await fetch(`${base}/events/${encodeURIComponent(eventId)}`, {
    method: "PUT", headers: { "content-type": "application/json" },
    body: JSON.stringify({ name: "Stale overwrite", date: created.date, problem: fixture, revision: 1 }),
  });
  if (staleResponse.status !== 409) throw new Error(`Stale save returned ${staleResponse.status}, expected 409.`);

  console.log("Vite proxy integration passed: event create/save/reopen, real solve, plan history, repair proposal/reject/accept, stale plan acceptance, stale repair conflict, stale-write conflict.");
} finally {
  vite?.kill("SIGTERM");
  adapter?.kill("SIGTERM");
  await rm(temporaryDirectory, { recursive: true, force: true });
}
