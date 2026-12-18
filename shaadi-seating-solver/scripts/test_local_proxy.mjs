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

  const staleResponse = await fetch(`${base}/events/${encodeURIComponent(eventId)}`, {
    method: "PUT", headers: { "content-type": "application/json" },
    body: JSON.stringify({ name: "Stale overwrite", date: created.date, problem: fixture, revision: 1 }),
  });
  if (staleResponse.status !== 409) throw new Error(`Stale save returned ${staleResponse.status}, expected 409.`);

  console.log("Vite proxy integration passed: event create/save/reopen, real solve, plan history, stale-write conflict.");
} finally {
  vite?.kill("SIGTERM");
  adapter?.kill("SIGTERM");
  await rm(temporaryDirectory, { recursive: true, force: true });
}
