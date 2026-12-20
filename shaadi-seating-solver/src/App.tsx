import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { ArrowRight, Check, CircleHelp, DoorOpen, Heart, LoaderCircle, Search, Sparkles, Users, Wind, Armchair, Snowflake, Plus, Trash2, Download, Printer, Pencil, X, RefreshCw } from "lucide-react";
import type { Delta, Guest, Household, Need, RepairResult, Rule, SolverProblem, SolverSolution, Tier } from "./api/types.js";
import { ApiError, apiErrorMessage, type StoredEvent, type StoredEventSummary, type StoredPlan, type StoredRepair } from "./api/client.js";
import type { SeatingApi, SolverVariant } from "./api/domain.js";
import wedding from "../fixtures/wedding_400.json";
import tiny from "../fixtures/tiny_feasible.json";
import { localApi, type LocalAppApi } from "./api/local-api.js";
import { CloudWorkspace } from "./CloudWorkspace.js";

type Page = "overview" | "guests" | "rules" | "hall" | "plan" | "repairs";
type FixtureChoice = "wedding" | "tiny";
type SaveState = "loading" | "saved" | "dirty" | "saving" | "error" | "conflict";

const FIXTURES: Record<FixtureChoice, { label: string; problem: SolverProblem }> = {
  wedding: { label: "Winter wedding · 400 guests", problem: wedding as SolverProblem },
  tiny: { label: "Intimate gathering · sample", problem: tiny as SolverProblem },
};
function acceptedPlanForProblem(plans: StoredPlan[], problem: SolverProblem): StoredPlan | undefined {
  const currentProblem = JSON.stringify(problem);
  return plans.find((plan) => plan.accepted && JSON.stringify(plan.problem) === currentProblem);
}

function fixtureForProblem(problem: SolverProblem): FixtureChoice | "custom" {
  for (const choice of Object.keys(FIXTURES) as FixtureChoice[]) {
    if (JSON.stringify(FIXTURES[choice].problem) === JSON.stringify(problem)) return choice;
  }
  return "custom";
}

function fixtureSelectionForProblem(problem: SolverProblem): FixtureChoice {
  const choice = fixtureForProblem(problem);
  return choice === "custom" ? "wedding" : choice;
}
const NAV: Array<{ id: Page; label: string }> = [
  { id: "overview", label: "Overview" },
  { id: "guests", label: "Guest list" },
  { id: "rules", label: "Seating rules" },
  { id: "hall", label: "The hall" },
  { id: "plan", label: "Seating plan" },
  { id: "repairs", label: "Repair history" },
];

function hasLocalWorkflow(api: SeatingApi): api is LocalAppApi {
  if (!("legacy" in api) || typeof api.legacy !== "object" || api.legacy === null) return false;
  const operations = api.legacy as Record<string, unknown>;
  return ["listEvents", "loadEvent", "updateEvent", "solveSeating", "repairSeating", "savePlan", "saveRepair"]
    .every((operation) => typeof operations[operation] === "function");
}

export default function App({ api = localApi }: { api?: SeatingApi } = {}) {
  if (api.capabilities.asynchronousJobs) return <CloudWorkspace api={api} />;
  if (hasLocalWorkflow(api)) return <LocalWorkspace api={api} />;
  return <main role="alert"><h1>API adapter configuration error</h1><p>The selected adapter cannot serve the local workspace.</p></main>;
}

function LocalWorkspace({ api }: { api: LocalAppApi }) {
  const [page, setPage] = useState<Page>("overview");
  const [fixture, setFixture] = useState<FixtureChoice>("wedding");
  const [workingProblem, setWorkingProblem] = useState<SolverProblem>(() => structuredClone(FIXTURES.wedding.problem));
  const [variant, setVariant] = useState<SolverVariant>("balanced");
  const [solution, setSolution] = useState<Awaited<ReturnType<LocalAppApi["legacy"]["solveSeating"]>> | null>(null);
  const [selectedHousehold, setSelectedHousehold] = useState<string>("");
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [repairBusy, setRepairBusy] = useState(false);
  const [repairError, setRepairError] = useState("");
  const [repairResult, setRepairResult] = useState<RepairResult | null>(null);
  const [events, setEvents] = useState<StoredEventSummary[]>([]);
  const [activeEvent, setActiveEvent] = useState<StoredEvent | null>(null);
  const [eventLoaded, setEventLoaded] = useState(false);
  const [saveState, setSaveState] = useState<SaveState>("loading");
  const [saveError, setSaveError] = useState("");
  const [localRevision, setLocalRevision] = useState(0);
  const [savedRevision, setSavedRevision] = useState(0);
  const [saveRetry, setSaveRetry] = useState(0);
  const localRevisionRef = useRef(0);
  const activeEventRef = useRef<StoredEvent | null>(null);
  const eventLoadToken = useRef(0);
  const [eventLoading, setEventLoading] = useState(false);
  const [eventError, setEventError] = useState("");
  const [repairHistory, setRepairHistory] = useState<StoredRepair[]>([]);
  const [activeRepairId, setActiveRepairId] = useState("");
  const [acceptanceNeedsReconciliation, setAcceptanceNeedsReconciliation] = useState(false);
  const [isCreatingEvent, setIsCreatingEvent] = useState(false);
  const [newEventName, setNewEventName] = useState("");
  const [newEventDate, setNewEventDate] = useState("2027-02-14");
  const [plans, setPlans] = useState<StoredPlan[]>([]);
  const [activePlanId, setActivePlanId] = useState("");

  useEffect(() => { activeEventRef.current = activeEvent; }, [activeEvent]);

  const problem = workingProblem;
  const households = problem.households;
  const guests = problem.guests;
  const tables = problem.tables;
  const visibleHouseholds = useMemo(() => {
    const normalized = query.trim().toLocaleLowerCase();
    if (!normalized) return households;
    return households.filter((household) => household.name.toLocaleLowerCase().includes(normalized) || household.id.toLocaleLowerCase().includes(normalized) || household.guestIds.some((id) => guests.find((guest) => guest.id === id)?.name.toLocaleLowerCase().includes(normalized)));
  }, [households, guests, query]);
  const chosenHousehold = households.find((household) => household.id === selectedHousehold);
  const chosenExplanation = selectedHousehold ? solution?.explanations?.[selectedHousehold] : undefined;
  const activeProposal = repairHistory.find(
    (repair) => repair.repairId === activeRepairId && repair.decision === "PENDING",
  ) ?? null;

  useEffect(() => {
    let cancelled = false;
    async function restoreWorkspace() {
      try {
        const savedEvents = await api.legacy.listEvents();
        let event: StoredEvent;
        if (savedEvents.length) {
          event = await api.legacy.loadEvent(savedEvents[0].id);
        } else {
          event = await api.legacy.createEvent("Priya & Arjun · Winter reception", "2027-02-14", structuredClone(FIXTURES.wedding.problem));
        }
        const [savedPlans, savedRepairs, currentEvents] = await Promise.all([
          api.legacy.listPlans(event.id), api.legacy.listRepairs(event.id), api.legacy.listEvents(),
        ]);
        if (cancelled) return;
        setEvents(currentEvents);
        setActiveEvent(event);
        setWorkingProblem(event.problem);
        setPlans(savedPlans);
        setRepairHistory(savedRepairs);
        const pendingRepair = savedRepairs.find((item) => item.decision === "PENDING");
        setRepairResult(pendingRepair?.result ?? null);
        setActiveRepairId(pendingRepair?.repairId ?? "");
        const accepted = acceptedPlanForProblem(savedPlans, event.problem);
        if (accepted) { setSolution(accepted.solution); setActivePlanId(accepted.id); }
        else { setSolution(null); setActivePlanId(""); }
        setFixture(fixtureSelectionForProblem(event.problem));
        setLocalRevision(0); localRevisionRef.current = 0; setSavedRevision(0);
        setSaveError(""); setSaveState("saved");
      } catch (cause) {
        if (!cancelled) {
          setSaveError(apiErrorMessage(cause, "Local persistence is unavailable."));
          setSaveState("error");
        }
      } finally {
        if (!cancelled) setEventLoaded(true);
      }
    }
    void restoreWorkspace();
    return () => { cancelled = true; };
  }, [api]);

  useEffect(() => {
    if (!eventLoaded || !activeEvent || localRevision <= savedRevision || eventLoading) return;
    setSaveState("dirty");
    const timeout = window.setTimeout(() => {
      const targetEvent = activeEvent;
      const savingRevision = localRevision;
      const snapshot = structuredClone(workingProblem);
      setSaveState("saving");
      void api.legacy.updateEvent(targetEvent, snapshot).then((saved) => {
        if (activeEventRef.current?.id !== targetEvent.id) return;
        setActiveEvent((current) => current?.id === targetEvent.id
          ? { ...current, revision: saved.revision, updatedAt: saved.updatedAt }
          : current);
        setSavedRevision(savingRevision);
        setSaveError("");
        setSaveState(localRevisionRef.current === savingRevision ? "saved" : "dirty");
      }).catch((cause: unknown) => {
        if (activeEventRef.current?.id !== targetEvent.id) return;
        setSaveError(apiErrorMessage(cause, "Changes could not be saved."));
        setSaveState(cause instanceof ApiError && cause.kind === "conflict" ? "conflict" : "error");
      });
    }, 450);
    return () => window.clearTimeout(timeout);
  }, [eventLoaded, activeEvent, localRevision, savedRevision, saveRetry, eventLoading, workingProblem, api]);

  useEffect(() => {
    if (!eventLoaded || localRevision <= savedRevision) return;
    const warnBeforeExit = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warnBeforeExit);
    return () => window.removeEventListener("beforeunload", warnBeforeExit);
  }, [eventLoaded, localRevision, savedRevision]);

  function updateProblem(updated: SolverProblem) {
    if (eventLoading || acceptanceNeedsReconciliation) return;
    setWorkingProblem(updated);
    markProblemDirty();
    setSolution(null);
    setRepairResult(null);
    setActiveRepairId("");
  }

  function markProblemDirty() {
    setLocalRevision((current) => { const next = current + 1; localRevisionRef.current = next; return next; });
  }

  async function switchEvent(eventId: string) {
    if (eventLoading || acceptanceNeedsReconciliation || saveState !== "saved" || busy || repairBusy || !eventId || eventId === activeEvent?.id) return;
    const requestToken = ++eventLoadToken.current;
    setEventLoading(true);
    setEventError("");
    try {
      const [event, savedPlans, savedRepairs] = await Promise.all([
        api.legacy.loadEvent(eventId), api.legacy.listPlans(eventId), api.legacy.listRepairs(eventId),
      ]);
      if (requestToken !== eventLoadToken.current) return;
      setActiveEvent(event); setWorkingProblem(event.problem); setSolution(null); setRepairResult(null); setActivePlanId("");
      setPlans(savedPlans); setRepairHistory(savedRepairs);
      const pendingRepair = savedRepairs.find((item) => item.decision === "PENDING");
      setRepairResult(pendingRepair?.result ?? null);
      setActiveRepairId(pendingRepair?.repairId ?? "");
      const accepted = acceptedPlanForProblem(savedPlans, event.problem);
      if (accepted) { setSolution(accepted.solution); setActivePlanId(accepted.id); }
      else { setSolution(null); setActivePlanId(""); }
      setFixture(fixtureSelectionForProblem(event.problem));
      setLocalRevision(0); localRevisionRef.current = 0; setSavedRevision(0);
      setSaveState("saved"); setSaveError(""); setEventError("");
    } catch (cause) {
      if (requestToken === eventLoadToken.current) setEventError(apiErrorMessage(cause, "Event could not be opened."));
    } finally {
      if (requestToken === eventLoadToken.current) setEventLoading(false);
    }
  }

  async function addEvent() {
    if (saveState !== "saved" || eventLoading || acceptanceNeedsReconciliation || busy || repairBusy) return;
    setEventLoading(true); setEventError("");
    try {
      const event = await api.legacy.createEvent(newEventName.trim(), newEventDate || null, structuredClone(FIXTURES[fixture].problem));
      const [currentEvents, savedPlans, savedRepairs] = await Promise.all([
        api.legacy.listEvents(), api.legacy.listPlans(event.id), api.legacy.listRepairs(event.id),
      ]);
      setEvents(currentEvents); setActiveEvent(event); setWorkingProblem(event.problem); setSolution(null);
      setRepairResult(null); setPlans(savedPlans); setRepairHistory(savedRepairs); setActivePlanId("");
      setActiveRepairId("");
      setLocalRevision(0); localRevisionRef.current = 0; setSavedRevision(0); setSaveState("saved");
      setIsCreatingEvent(false); setNewEventName(""); setSaveError("");
    } catch (cause) { setEventError(apiErrorMessage(cause, "Event could not be created; current data remains available.")); }
    finally { setEventLoading(false); }
  }

  async function reloadEventAfterConflict() {
    if (!activeEvent || !window.confirm("Reload the latest saved event and discard this local conflicting draft?")) return;
    const requestToken = ++eventLoadToken.current;
    setEventLoading(true);
    try {
      const [event, savedPlans, savedRepairs] = await Promise.all([
        api.legacy.loadEvent(activeEvent.id), api.legacy.listPlans(activeEvent.id), api.legacy.listRepairs(activeEvent.id),
      ]);
      if (requestToken !== eventLoadToken.current) return;
      setActiveEvent(event); setWorkingProblem(event.problem); setPlans(savedPlans); setRepairHistory(savedRepairs);
      const pendingRepair = savedRepairs.find((item) => item.decision === "PENDING");
      setRepairResult(pendingRepair?.result ?? null);
      setActiveRepairId(pendingRepair?.repairId ?? "");
      const accepted = acceptedPlanForProblem(savedPlans, event.problem);
      setSolution(accepted?.solution ?? null);
      setActivePlanId(accepted?.id ?? "");
      setFixture(fixtureSelectionForProblem(event.problem));
      setLocalRevision(0); localRevisionRef.current = 0; setSavedRevision(0);
      setSaveError(""); setSaveState("saved");
    } catch (cause) {
      setEventError(apiErrorMessage(cause, "The latest saved event could not be reloaded."));
    } finally { setEventLoading(false); }
  }

  async function openPlan(planId: string) {
    const saved = plans.find((plan) => plan.id === planId);
    if (!saved) return;
    setWorkingProblem(saved.problem);
    setSolution(saved.solution);
    setActivePlanId(saved.id);
    setRepairResult(null);
  }

  async function reloadAfterUncertainAcceptance() {
    const eventId = activeEventRef.current?.id;
    if (!eventId) return;
    const requestToken = ++eventLoadToken.current;
    setEventLoading(true);
    setEventError("");
    try {
      const [event, savedPlans, savedRepairs, currentEvents] = await Promise.all([
        api.legacy.loadEvent(eventId), api.legacy.listPlans(eventId), api.legacy.listRepairs(eventId), api.legacy.listEvents(),
      ]);
      if (requestToken !== eventLoadToken.current) return;
      setEvents(currentEvents);
      setActiveEvent(event);
      setWorkingProblem(event.problem);
      setPlans(savedPlans);
      setRepairHistory(savedRepairs);
      const pendingRepair = savedRepairs.find((item) => item.decision === "PENDING");
      setRepairResult(pendingRepair?.result ?? null);
      setActiveRepairId(pendingRepair?.repairId ?? "");
      const accepted = acceptedPlanForProblem(savedPlans, event.problem);
      setSolution(accepted?.solution ?? null);
      setActivePlanId(accepted?.id ?? "");
      setFixture(fixtureSelectionForProblem(event.problem));
      setLocalRevision(0); localRevisionRef.current = 0; setSavedRevision(0);
      setSaveState("saved"); setSaveError(""); setRepairError("");
      setAcceptanceNeedsReconciliation(false);
    } catch (cause) {
      if (requestToken === eventLoadToken.current) {
        setEventError(apiErrorMessage(cause, "The accepted state could not be reloaded."));
      }
    } finally {
      if (requestToken === eventLoadToken.current) setEventLoading(false);
    }
  }

  async function acceptCurrentPlan() {
    if (eventLoading || acceptanceNeedsReconciliation || !activeEvent || !activePlanId || !solution || !["optimal", "feasible"].includes(solution.status)) return;
    try {
      const accepted = await api.legacy.acceptPlan(activeEvent.id, activePlanId, activeEvent.revision);
      setPlans((current) => current.map((plan) => ({ ...plan, accepted: plan.id === accepted.id })));
      setSaveError("");
    } catch (cause) {
      if (cause instanceof ApiError && ["committed", "network", "timeout"].includes(cause.kind)) {
        setAcceptanceNeedsReconciliation(true);
        setSaveError("");
      } else {
        setSaveError(apiErrorMessage(cause, "The plan could not be accepted; it remains available in this session."));
      }
    }
  }

  async function acceptRepairProposal(repair: StoredRepair) {
    if (eventLoading || acceptanceNeedsReconciliation || !activeEvent || saveState !== "saved" || repair.decision !== "PENDING") return;
    if (repair.sourceRevision !== activeEvent.revision) {
      setRepairError("This proposal is stale because the event changed after it was created. Reject it and run a new repair.");
      return;
    }
    if (!window.confirm("Accept this verified repair? It will update the event and accepted seating plan.")) return;
    setRepairBusy(true);
    setRepairError("");
    try {
      const accepted = await api.legacy.acceptRepair(activeEvent.id, repair.repairId, activeEvent.revision);
      setActiveEvent(accepted.event);
      setWorkingProblem(accepted.event.problem);
      setSolution(accepted.plan.solution);
      setActivePlanId(accepted.plan.id);
      setPlans((current) => [accepted.plan, ...current
        .filter((plan) => plan.id !== accepted.plan.id)
        .map((plan) => ({ ...plan, accepted: false }))]
        .sort((left, right) => right.version - left.version));
      setRepairHistory((current) => current.map((item) => item.repairId === accepted.repair.repairId ? accepted.repair : item));
      setRepairResult(null);
      setActiveRepairId("");
      setLocalRevision(0); localRevisionRef.current = 0; setSavedRevision(0);
      setSaveState("saved"); setSaveError("");
    } catch (cause) {
      if (cause instanceof ApiError && ["committed", "network", "timeout"].includes(cause.kind)) {
        setAcceptanceNeedsReconciliation(true);
        setRepairError("");
      } else {
        setRepairError(apiErrorMessage(cause, "The repair could not be accepted."));
      }
    } finally {
      setRepairBusy(false);
    }
  }

  async function rejectRepairProposal(repair: StoredRepair) {
    if (eventLoading || acceptanceNeedsReconciliation || !activeEvent || repair.decision !== "PENDING") return;
    if (!window.confirm("Reject this repair proposal? The event and accepted plan will remain unchanged.")) return;
    setRepairBusy(true);
    setRepairError("");
    try {
      const rejected = await api.legacy.rejectRepair(activeEvent.id, repair.repairId);
      setRepairHistory((current) => current.map((item) => item.repairId === rejected.repairId ? rejected : item));
      if (activeRepairId === rejected.repairId) {
        const nextPending = repairHistory.find((item) => item.repairId !== rejected.repairId && item.decision === "PENDING");
        setActiveRepairId(nextPending?.repairId ?? "");
        setRepairResult(nextPending?.result ?? null);
      }
    } catch (cause) {
      setRepairError(apiErrorMessage(cause, "The repair could not be rejected; the event and accepted plan remain unchanged."));
    } finally {
      setRepairBusy(false);
    }
  }

  async function runSolver() {
    if (eventLoading || acceptanceNeedsReconciliation) return;
    const inputRevision = localRevisionRef.current;
    const inputEventId = activeEvent?.id ?? null;
    const inputProblem = structuredClone(problem);
    setPage("plan");
    setBusy(true);
    setError("");
    setSolution(null);
    setRepairResult(null);
    try {
      const result = await api.legacy.solveSeating(inputProblem, variant);
      if (activeEventRef.current?.id !== inputEventId || localRevisionRef.current !== inputRevision) {
        setError("The event or its edits changed while solving. Review the current data and run the solver again.");
        return;
      }
      setSolution(result);
      setRepairResult(null);
      if (activeEvent) {
        try {
          const savedPlan = await api.legacy.savePlan(activeEvent.id, inputProblem, result);
          setActivePlanId(savedPlan.id); setPlans(await api.legacy.listPlans(activeEvent.id));
        } catch (cause) { setSaveError(apiErrorMessage(cause, "Plan could not be saved; the result remains available in memory.")); }
      }
    } catch (cause) {
      setError(apiErrorMessage(cause, "The solver could not complete this request."));
    } finally {
      setBusy(false);
    }
  }

  function changeFixture(value: FixtureChoice) {
    if (eventLoading || acceptanceNeedsReconciliation) return;
    if (JSON.stringify(problem) !== JSON.stringify(FIXTURES[value].problem)
      && !window.confirm("Replace this event’s guests, households, tables and rules with the selected demo fixture?")) return;
    setFixture(value);
    setWorkingProblem(structuredClone(FIXTURES[value].problem));
    markProblemDirty();
    setSolution(null);
    setRepairResult(null);
    setActiveRepairId("");
    setError("");
    setSelectedHousehold("");
  }

  const workspaceBusy = eventLoading || acceptanceNeedsReconciliation || saveState !== "saved" || busy || repairBusy;
  const saveLabel: Record<SaveState, string> = {
    loading: "Loading saved data…", saved: "Saved to local database", dirty: "Unsaved changes",
    saving: "Saving changes…", error: "Save failed", conflict: "Save conflict",
  };
  const pageTitle: Record<Page, string> = { overview: "A beautiful day, thoughtfully planned.", guests: "The people who make it yours.", rules: "The promises every seat must keep.", hall: "A room for everyone.", plan: "Every seat, considered.", repairs: "Every change, accounted for." };

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <a className="brand" href="#overview" onClick={() => setPage("overview")} aria-label="Shaadi Seating Studio home">
          <span className="brand-mark"><Heart size={19} fill="currentColor" /></span>
          <span><b>shaadi</b><small>SEATING STUDIO</small></span>
        </a>
        <div className="event-card"><span className="eyebrow">YOUR CELEBRATION</span><strong>{activeEvent?.name ?? "Loading events…"}</strong><span>{activeEvent?.date ?? "Local event workspace"}</span><span className="event-dot"><i /> {saveLabel[saveState]}</span></div>
        <span className="eyebrow nav-label">WORKSPACE</span>
        <nav aria-label="Main navigation">
          {NAV.map((item, index) => <button key={item.id} disabled={eventLoading || acceptanceNeedsReconciliation} className={`nav-item ${page === item.id ? "active" : ""}`} onClick={() => setPage(item.id)}><span className="nav-number">0{index + 1}</span>{item.label}{item.id === "plan" && solution?.status === "optimal" && <Check size={15} className="nav-check" />}</button>)}
        </nav>
        <div className="sidebar-bottom"><div className="planner-avatar">P</div><div><strong>Planner workspace</strong><span>Demo mode</span></div><CircleHelp size={18} /></div>
      </aside>

      <main className="main-area">
        <header className="topbar"><div className="breadcrumbs">Events <span>/</span> {activeEvent?.name ?? "Workspace"} <span>/</span> <b>{NAV.find((item) => item.id === page)?.label}</b></div><div className="topbar-actions"><span className="save-state" role="status">{saveLabel[saveState]}</span>{saveState === "error" && activeEvent && <button className="text-button" onClick={() => setSaveRetry((attempt) => attempt + 1)}>Retry save</button>}{saveState === "conflict" && <button className="text-button" onClick={() => void reloadEventAfterConflict()}>Reload saved version</button>}<button className="avatar-button" aria-label="Planner profile">P</button></div></header>
        <div className="page-wrap" aria-busy={eventLoading}>
          {eventLoading && <div className="workspace-loading" role="status"><LoaderCircle size={18} className="spin" /> Opening event…</div>}
          {acceptanceNeedsReconciliation && <div className="inline-error" role="alert">An acceptance may have committed, but the result was not confirmed. Reload the latest event and repair history before trying another acceptance.<button className="text-button" onClick={() => void reloadAfterUncertainAcceptance()}>Reload accepted state</button></div>}
          <fieldset className="workspace-lock" disabled={eventLoading || acceptanceNeedsReconciliation}>
          <section className="page-heading"><div><span className="eyebrow">THE CELEBRATION · {activeEvent?.date ?? "LOCAL WORKSPACE"}</span><h1>{pageTitle[page]}</h1><p>Make room for the moments and people that matter most.</p></div><div className="workspace-controls"><label>Wedding event<select aria-label="Wedding event" value={activeEvent?.id ?? ""} disabled={workspaceBusy} onChange={(event) => void switchEvent(event.target.value)}>{events.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label><button className="secondary-button" disabled={workspaceBusy} onClick={() => setIsCreatingEvent((current) => !current)}>New event</button><label className="fixture-select">Demo fixture<select value={fixtureForProblem(problem) === "custom" ? "custom" : fixture} disabled={workspaceBusy} onChange={(event) => { if (event.target.value !== "custom") changeFixture(event.target.value as FixtureChoice); }}><option value="custom" disabled>Current event data · custom</option><option value="wedding">{FIXTURES.wedding.label}</option><option value="tiny">{FIXTURES.tiny.label}</option></select></label></div></section>

          {isCreatingEvent && <form className="event-create-form" onSubmit={(event) => { event.preventDefault(); void addEvent(); }}><label>Event name<input required value={newEventName} onChange={(event) => setNewEventName(event.target.value)} /></label><label>Date<input type="date" value={newEventDate} onChange={(event) => setNewEventDate(event.target.value)} /></label><button className="primary-button" type="submit">Create event from selected fixture</button></form>}
          {eventError && <div className="inline-error" role="alert">{eventError}</div>}
          {saveError && <div className="inline-error" role="alert">{saveError} Your current in-memory changes remain available.{saveState === "error" && activeEvent && <button className="text-button" onClick={() => setSaveRetry((attempt) => attempt + 1)}>Retry save</button>}{saveState === "conflict" && <button className="text-button" onClick={() => void reloadEventAfterConflict()}>Reload saved version</button>}</div>}
          {page === "overview" && <Overview problem={problem} onNavigate={setPage} onSolve={runSolver} />}
          {page === "guests" && <GuestOverview problem={problem} households={visibleHouseholds} query={query} onQuery={setQuery} onChange={updateProblem} />}
          {page === "rules" && <RuleManager problem={problem} onChange={updateProblem} />}
          {page === "hall" && <HallOverview tables={tables} households={households} solution={solution} />}
          {page === "plan" && <section className="plan-page"><div className="plan-toolbar"><div><span className="eyebrow">LIVE SOLVER · CP-SAT</span><h2>Find the right seats</h2></div><div className="solve-controls"><label>Optimization profile<select value={variant} onChange={(event) => setVariant(event.target.value as SolverVariant)}><option value="balanced">Balanced</option><option value="warmth_first">Warmth first</option><option value="affinity_first">Affinity first</option></select></label><button className="primary-button" onClick={runSolver} disabled={busy || repairBusy}>{busy ? <LoaderCircle size={17} className="spin" /> : <Sparkles size={17} />}{busy ? "Finding seats…" : solution ? "Run solver again" : "Solve seating"}</button></div></div>
            {plans.length > 0 && <div className="plan-history"><label>Saved seating plans<select aria-label="Saved seating plans" value={activePlanId} onChange={(event) => void openPlan(event.target.value)}><option value="">Choose a saved plan</option>{plans.map((plan) => <option key={plan.id} value={plan.id}>Plan {plan.version} · {plan.status}{plan.accepted ? " · accepted" : ""}</option>)}</select></label>{solution && ["optimal", "feasible"].includes(solution.status) && <button className="secondary-button" disabled={plans.find((plan) => plan.id === activePlanId)?.accepted} onClick={() => void acceptCurrentPlan()}>{plans.find((plan) => plan.id === activePlanId)?.accepted ? "Accepted plan" : "Accept this plan"}</button>}</div>}
            {!solution && !busy && !error && <div className="empty-state"><div className="empty-icon"><Armchair size={26} /></div><h3>Your seating plan starts here</h3><p>Run the solver to place every household while respecting accessibility, capacity and family rules.</p><button className="primary-button" onClick={runSolver}><Sparkles size={17} /> Create seating plan</button></div>}
            {busy && <div className="loading-state"><LoaderCircle className="spin" size={28} /><div><strong>Finding a thoughtful arrangement</strong><span>The solver is checking hard rules and balancing table warmth.</span></div></div>}
            {error && <div className="error-state" role="alert"><strong>We couldn’t reach the seating solver.</strong><span>{error}</span><p>Start the local Python adapter and try again. No seating result has been made up or substituted.</p><button className="secondary-button" onClick={runSolver}>Try again</button></div>}
            {solution && <><div className={`result-banner ${solution.status === "infeasible" || solution.status === "error" ? "result-warning" : ""}`}><span className="result-symbol">{solution.status === "optimal" || solution.status === "feasible" ? <Check size={18} /> : <CircleHelp size={18} />}</span><div><strong>{solution.status === "optimal" ? "A valid seating plan is ready" : solution.status === "feasible" ? "A feasible seating plan is ready" : solution.status === "infeasible" ? "No valid plan was found" : "The solver could not confirm a plan"}</strong><span>{solution.status === "infeasible" ? "Hard seating rules remain in force. Review the planner suggestions below." : solution.status === "error" ? "This is not a proven infeasibility. You can retry or review the input." : `${Object.keys(solution.assignments).length} households placed · independently verified`}</span></div><button className="text-button" onClick={() => setSolution(null)}>Clear result</button></div>
              {(solution.status === "optimal" || solution.status === "feasible") && <div className="plan-actions"><button className="secondary-button" onClick={() => exportPlan(problem, solution)}><Download size={15} /> Export CSV</button><button className="secondary-button" onClick={() => window.print()}><Printer size={15} /> Print plan</button></div>}
              {solution.metrics && <Metrics metrics={solution.metrics} />}
              {(solution.status === "optimal" || solution.status === "feasible") && <div className="result-grid"><div className="table-results"><div className="section-head"><div><span className="eyebrow">THE HALL</span><h3>Household placements</h3></div><span className="subtle">Choose a household to see why</span></div><HallMap tables={tables} households={households} solution={solution} selected={selectedHousehold} onSelect={setSelectedHousehold} /></div><aside className="explain-card"><span className="eyebrow">A CLOSER LOOK</span><label className="explain-select">Household<select aria-label="Choose household to explain" value={selectedHousehold} onChange={(event) => setSelectedHousehold(event.target.value)}><option value="">Choose a household</option>{households.filter((household) => solution.assignments[household.id]).map((household) => <option key={household.id} value={household.id}>{household.name}</option>)}</select></label>{chosenHousehold && chosenExplanation ? <><h3>{chosenHousehold.name}</h3><p>Placed at <b>{chosenExplanation.table}</b> · warmth rank {chosenExplanation.warmthRank}</p><div className="explain-list"><span>Why not a warmer table?</span>{chosenExplanation.whyNotBetter.length ? chosenExplanation.whyNotBetter.map((entry) => <div key={`${entry.table}-${entry.blockedBy}`}><b>{entry.table}</b><span>{entry.blockedBy}</span></div>) : <p>No warmer eligible table with room was available.</p>}</div></> : <p className="helper-copy">Choose a household placement to see its table and the constraints that shaped it.</p>}</aside></div>}
              {(solution.status === "infeasible" || solution.status === "error") && solution.diagnostics && <div className="diagnosis-card"><span className="eyebrow">PLANNER GUIDANCE</span><h3>What to review</h3>{solution.diagnostics.reasons.map((reason) => <p key={reason}>{reason}</p>)}{solution.diagnostics.suggestions.map((suggestion) => <div key={suggestion} className="suggestion"><ArrowRight size={16} />{suggestion}</div>)}</div>}
              {(solution.status === "optimal" || solution.status === "feasible") && <RepairPanel problem={problem} solution={solution} busy={repairBusy || acceptanceNeedsReconciliation} error={repairError} result={repairResult} proposal={activeProposal} canAccept={saveState === "saved" && !eventLoading && !acceptanceNeedsReconciliation} currentRevision={activeEvent?.revision ?? 0} onAccept={() => activeProposal && void acceptRepairProposal(activeProposal)} onReject={() => activeProposal && void rejectRepairProposal(activeProposal)} onSubmit={async (delta) => {
                if (eventLoading || acceptanceNeedsReconciliation) return;
                const repairEvent = activeEvent;
                const basePlan = plans.find((plan) => plan.id === activePlanId && plan.accepted);
                if (!repairEvent || !basePlan) {
                  setRepairError("Accept the current seating plan before creating a repair proposal.");
                  return;
                }
                const previousPlanId = basePlan.id;
                setRepairBusy(true); setRepairError("");
                try {
                  const result = await api.legacy.repairSeating(problem, solution, delta);
                  if (repairEvent) {
                    const savedRepair = await api.legacy.saveRepair(
                      repairEvent.id, delta, result, previousPlanId, repairEvent.revision,
                    );
                    setRepairHistory((current) => [savedRepair, ...current.filter((item) => item.repairId !== savedRepair.repairId)]);
                    setActiveRepairId(savedRepair.decision === "PENDING" ? savedRepair.repairId : "");
                  } else {
                    setActiveRepairId("");
                  }
                  setRepairResult(result);
                } catch (cause) {
                  setRepairError(apiErrorMessage(cause, "Repair request failed."));
                } finally { setRepairBusy(false); }
              }} />}
            </>}
          </section>}
          {page === "repairs" && <RepairHistory repairs={repairHistory} currentRevision={activeEvent?.revision ?? 0} canAccept={saveState === "saved" && !eventLoading && !acceptanceNeedsReconciliation} busy={repairBusy || acceptanceNeedsReconciliation} onAccept={(repair) => void acceptRepairProposal(repair)} onReject={(repair) => void rejectRepairProposal(repair)} />}
          <footer className="page-footer"><span>Made with care for the people around your table.</span><span>Shaadi Seating Studio · Local demo</span></footer>
          </fieldset>
        </div>
      </main>
    </div>
  );
}

type BasicProblem = SolverProblem;
function Overview({ problem, onNavigate, onSolve }: { problem: BasicProblem; onNavigate: (page: Page) => void; onSolve: () => void }) {
  const critical = problem.households.filter((household) => household.tier === "critical").length;
  const chairGuests = problem.guests.filter((guest) => guest.needs.includes("wheelchair")).length;
  return <>
    <section className="welcome-card"><div className="welcome-copy"><span className="eyebrow">A WARM WELCOME</span><h2>Every guest deserves<br />a place to feel at home.</h2><p>Bring the people, the room and the little details together in one thoughtful plan.</p><button className="light-button" onClick={onSolve}>Plan the seating <ArrowRight size={16} /></button></div><div className="welcome-art" aria-hidden="true"><div className="art-sun" /><div className="art-arch"><span>✦</span></div><div className="art-caption">together is<br />a lovely place</div></div></section>
    <div className="stat-grid"><Stat icon={<Users />} label="Guests invited" value={problem.guests.length} note={`${problem.households.length} households`} /><Stat icon={<Armchair />} label="Tables arranged" value={problem.tables.length} note={`${problem.tables.filter((table) => table.accessible).length} accessible`} /><Stat icon={<Heart />} label="Guests needing warmth" value={critical} note={`${chairGuests} wheelchair users`} /><Stat icon={<Wind />} label="Hall conditions" value={problem.hall.sources.length} note="doors, windows & heaters" /></div>
    <div className="overview-grid"><section className="panel"><div className="section-head"><div><span className="eyebrow">YOUR PEOPLE</span><h3>Guest list</h3></div><button className="text-button" onClick={() => onNavigate("guests")}>See everyone <ArrowRight size={14} /></button></div><div className="mini-households">{problem.households.slice(0, 6).map((household) => <div className="mini-household" key={household.id}><span className="initials">{household.name.slice(0, 1)}</span><div><b>{household.name}</b><span>{household.guestIds.length} guests · {household.side}</span></div><span className={`tier-tag tier-${household.tier}`}>{household.tier}</span></div>)}</div></section><section className="panel room-card"><div className="section-head"><div><span className="eyebrow">THE SETTING</span><h3>The reception hall</h3></div><button className="icon-button" onClick={() => onNavigate("hall")} aria-label="View hall"><ArrowRight size={17} /></button></div><HallMini tables={problem.tables} /><div className="room-meta"><span><Snowflake size={15} /> {problem.tables.length} tables</span><span><Armchair size={15} /> {problem.tables.reduce((sum, table) => sum + table.wheelchairBays, 0)} wheelchair bays</span></div></section></div>
  </>;
}

function Stat({ icon, label, value, note }: { icon: React.ReactNode; label: string; value: number; note: string }) { return <div className="stat-card"><span className="stat-icon">{icon}</span><span className="stat-label">{label}</span><strong>{value.toLocaleString()}</strong><span className="stat-note">{note}</span></div>; }

function RepairHistory({ repairs, currentRevision, canAccept, busy, onAccept, onReject }: {
  repairs: StoredRepair[];
  currentRevision: number;
  canAccept: boolean;
  busy: boolean;
  onAccept: (repair: StoredRepair) => void;
  onReject: (repair: StoredRepair) => void;
}) {
  return <section className="panel repair-history-page">
    <div className="section-head"><div><span className="eyebrow">LATE RSVP · CHANGE RECORD</span><h3>{repairs.length} saved repair{repairs.length === 1 ? "" : "s"}</h3></div></div>
    {!repairs.length && <div className="empty-inline">No repair history has been saved for this event.</div>}
    <div className="repair-history-list">{repairs.map((repair) => {
      const moved = repair.result.diff.moved;
      const names = new Map(repair.result.problem.households.map((household) => [household.id, household.name]));
      const stale = repair.decision === "PENDING" && repair.sourceRevision !== currentRevision;
      return <article className="repair-history-item" key={repair.repairId}>
        <header><div><b>{repair.delta.kind.replaceAll("_", " ")}</b><time dateTime={repair.createdAt}>{new Date(repair.createdAt).toLocaleString()}</time></div><span className={`repair-history-status status-${repair.decision.toLowerCase()}`}>{stale ? "STALE" : repair.decision === "NOT_APPLICABLE" ? repair.result.status : repair.decision}</span></header>
        {repair.decision === "PENDING" && <div className="repair-proposal-actions"><span>{stale ? "The event changed since this proposal was created. Run a new repair before accepting it." : `Proposed from event revision ${repair.sourceRevision}. The active event and accepted plan are unchanged.`}</span><button className="primary-button" disabled={busy || !canAccept || stale} onClick={() => onAccept(repair)}>Accept proposal</button><button className="secondary-button" disabled={busy} onClick={() => onReject(repair)}>Reject proposal</button></div>}
        <p>{repair.result.summary}</p>
        <div className="repair-history-refs"><span>Previous plan: <code>{repair.planId ?? "Not recorded"}</code></span><span>Resulting plan: <code>{repair.resultPlanId ?? "No proposed plan"}</code></span></div>
        <div className="repair-history-moves"><b>Moved households ({moved.length})</b>{moved.length ? moved.map((move) => <div key={`${repair.repairId}-${move.householdId}`}><span>{names.get(move.householdId) ?? move.householdId}</span><strong>{move.from} → {move.to}</strong><small>{move.reason}</small></div>) : <span className="muted">No households moved.</span>}</div>
        {repair.result.status === "PROPOSED" && <div className="repair-history-moves"><b>Proposed assignments ({Object.keys(repair.result.updatedAssignments).length})</b>{Object.entries(repair.result.updatedAssignments).map(([householdId, tableId]) => <div key={`${repair.repairId}-${householdId}`}><span>{names.get(householdId) ?? householdId}</span><strong>{tableId}</strong></div>)}</div>}
        {repair.result.solution.explanations && <div className="repair-history-explanations"><b>Solver explanations</b>{Object.entries(repair.result.solution.explanations).slice(0, 6).map(([householdId, explanation]) => <p key={householdId}>{names.get(householdId) ?? householdId}: table {explanation.table}, warmth rank {explanation.warmthRank}{explanation.whyNotBetter.length ? `; blocked alternatives: ${explanation.whyNotBetter.map((item) => `${item.table} (${item.blockedBy})`).join(", ")}` : ". No better eligible table had room."}</p>)}</div>}
      </article>;
    })}</div>
  </section>;
}

function GuestOverview({ problem, households, query, onQuery, onChange }: { problem: SolverProblem; households: SolverProblem["households"]; query: string; onQuery: (value: string) => void; onChange: (problem: SolverProblem) => void }) {
  const [guestForm, setGuestForm] = useState(false);
  const [householdForm, setHouseholdForm] = useState(false);
  const [editingHousehold, setEditingHousehold] = useState("");
  const [editingGuest, setEditingGuest] = useState("");
  const [validation, setValidation] = useState("");
  const [guestName, setGuestName] = useState("");
  const [householdName, setHouseholdName] = useState("");
  const [householdId, setHouseholdId] = useState("");
  const [side, setSide] = useState<Household["side"]>("both");
  const [tier, setTier] = useState<Tier>("normal");
  const [needs, setNeeds] = useState<Need[]>([]);
  const [sideFilter, setSideFilter] = useState("all");
  const [tierFilter, setTierFilter] = useState("all");
  const guestsById = new Map(problem.guests.map((guest) => [guest.id, guest]));

  function addGuest(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault(); setValidation("");
    const target = problem.households.find((household) => household.id === householdId);
    if (!guestName.trim() || !target) { setValidation("Enter a guest name and choose a household."); return; }
    const id = nextId("G", problem.guests.map((guest) => guest.id));
    const guest: Guest = { id, name: guestName.trim(), householdId: target.id, needs };
    onChange({ ...problem, guests: [...problem.guests, guest], households: problem.households.map((item) => item.id === target.id ? { ...item, guestIds: [...item.guestIds, id], size: item.size + 1, seatCost: item.seatCost + (needs.includes("wheelchair") ? Number(problem.options.wheelchairSeatCost ?? 2) : 1) } : item) });
    setGuestName(""); setNeeds([]); setGuestForm(false);
  }

  function addHousehold(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault(); setValidation("");
    if (!householdName.trim() || !guestName.trim()) { setValidation("A household needs a name and at least one guest."); return; }
    const hid = nextId("H", problem.households.map((household) => household.id));
    const gid = nextId("G", problem.guests.map((guest) => guest.id));
    const household: SolverProblem["households"][number] = { id: hid, name: householdName.trim(), guestIds: [gid], side, tier, splittable: false, size: 1, seatCost: needs.includes("wheelchair") ? Number(problem.options.wheelchairSeatCost ?? 2) : 1 };
    const guest: Guest = { id: gid, name: guestName.trim(), householdId: hid, needs };
    onChange({ ...problem, households: [...problem.households, household], guests: [...problem.guests, guest] });
    setHouseholdName(""); setGuestName(""); setNeeds([]); setHouseholdForm(false);
  }

  function saveGuest(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const guest = problem.guests.find((item) => item.id === editingGuest);
    const target = problem.households.find((item) => item.id === householdId);
    if (!guest || !target || !guestName.trim()) { setValidation("Complete the guest name and household fields."); return; }
    const oldHousehold = problem.households.find((item) => item.id === guest.householdId);
    const changedHouseholds = problem.households.flatMap((item) => {
      if (item.id === oldHousehold?.id && item.id !== target.id) {
        const guestIds = item.guestIds.filter((id) => id !== guest.id);
        if (!guestIds.length) return [];
        return [{ ...item, guestIds, size: guestIds.length, seatCost: Math.max(guestIds.length, item.seatCost - (guest.needs.includes("wheelchair") ? Number(problem.options.wheelchairSeatCost ?? 2) : 1)) }];
      }
      if (item.id === target.id && item.id !== oldHousehold?.id) return [{ ...item, guestIds: [...item.guestIds, guest.id], size: item.size + 1, seatCost: item.seatCost + (needs.includes("wheelchair") ? Number(problem.options.wheelchairSeatCost ?? 2) : 1) }];
      if (item.id === oldHousehold?.id && item.id === target.id) return [{ ...item, seatCost: Math.max(item.size, item.seatCost - (guest.needs.includes("wheelchair") ? Number(problem.options.wheelchairSeatCost ?? 2) : 1) + (needs.includes("wheelchair") ? Number(problem.options.wheelchairSeatCost ?? 2) : 1)) }];
      return [item];
    });
    onChange({ ...problem, households: changedHouseholds, guests: problem.guests.map((item) => item.id === guest.id ? { ...item, name: guestName.trim(), householdId: target.id, needs } : item) });
    setEditingGuest(""); setValidation("");
  }

  function removeGuest(guest: Guest) {
    const household = problem.households.find((item) => item.id === guest.householdId);
    const remaining = household?.guestIds.filter((id) => id !== guest.id) ?? [];
    onChange({ ...problem, guests: problem.guests.filter((item) => item.id !== guest.id), households: problem.households.flatMap((item) => item.id !== household?.id ? [item] : remaining.length ? [{ ...item, guestIds: remaining, size: remaining.length, seatCost: Math.max(remaining.length, item.seatCost - (guest.needs.includes("wheelchair") ? Number(problem.options.wheelchairSeatCost ?? 2) : 1)) }] : []), rules: problem.rules.filter((rule) => !ruleReferencesGuest(rule, guest.id)) });
  }

  function removeHousehold(household: SolverProblem["households"][number]) {
    const guestIds = new Set(household.guestIds);
    onChange({ ...problem, households: problem.households.filter((item) => item.id !== household.id), guests: problem.guests.filter((guest) => !guestIds.has(guest.id)), rules: problem.rules.filter((rule) => ![...guestIds].some((id) => ruleReferencesGuest(rule, id))) });
  }

  function saveHousehold(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const household = problem.households.find((item) => item.id === editingHousehold);
    if (!household || !householdName.trim()) { setValidation("Household name is required."); return; }
    onChange({ ...problem, households: problem.households.map((item) => item.id === household.id ? { ...item, name: householdName.trim(), side, tier } : item) });
    setEditingHousehold(""); setValidation("");
  }

  const startGuestEdit = (guest: Guest) => { setEditingGuest(guest.id); setGuestName(guest.name); setHouseholdId(guest.householdId); setNeeds([...guest.needs]); setValidation(""); };
  const startHouseholdEdit = (household: Household) => { setEditingHousehold(household.id); setHouseholdName(household.name); setSide(household.side); setTier(household.tier); setValidation(""); };

  const filteredHouseholds = households.filter((household) => (sideFilter === "all" || household.side === sideFilter) && (tierFilter === "all" || household.tier === tierFilter));
  return <section className="panel guest-panel"><div className="section-head"><div><span className="eyebrow">HOUSEHOLDS & RSVP</span><h3>{filteredHouseholds.length} households · {problem.guests.length} guests</h3></div><div className="guest-actions"><label className="search-box"><Search size={16} /><input value={query} onChange={(event) => onQuery(event.target.value)} placeholder="Search guests or households" aria-label="Search guests or households" /></label><select aria-label="Filter by side" value={sideFilter} onChange={(event) => setSideFilter(event.target.value)}><option value="all">All sides</option><option value="bride">Bride</option><option value="groom">Groom</option><option value="both">Both</option></select><select aria-label="Filter by priority" value={tierFilter} onChange={(event) => setTierFilter(event.target.value)}><option value="all">All priorities</option><option value="critical">Critical</option><option value="high">High</option><option value="normal">Normal</option></select><button className="secondary-button" onClick={() => { setGuestForm(!guestForm); setHouseholdForm(false); }}><Plus size={14} /> Add guest</button><button className="primary-button" onClick={() => { setHouseholdForm(!householdForm); setGuestForm(false); }}><Plus size={14} /> New household</button></div></div>
    {(guestForm || householdForm) && <form className="editor-form" onSubmit={householdForm ? addHousehold : addGuest}><div className="form-heading"><strong>{householdForm ? "Create a household" : "Add a guest"}</strong><button type="button" className="icon-button" onClick={() => { setGuestForm(false); setHouseholdForm(false); }} aria-label="Close form"><X size={15} /></button></div>{householdForm && <label>Household name<input required value={householdName} onChange={(event) => setHouseholdName(event.target.value)} /></label>}<label>Guest name<input required value={guestName} onChange={(event) => setGuestName(event.target.value)} /></label>{!householdForm && <label>Household<select required value={householdId} onChange={(event) => setHouseholdId(event.target.value)}><option value="">Choose a household</option>{problem.households.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>}{householdForm && <div className="form-row"><label>Side<select value={side} onChange={(event) => setSide(event.target.value as Household["side"])}><option value="bride">Bride</option><option value="groom">Groom</option><option value="both">Both</option></select></label><label>Priority<select value={tier} onChange={(event) => setTier(event.target.value as Tier)}><option value="critical">Critical</option><option value="high">High</option><option value="normal">Normal</option></select></label></div>}<NeedPicker needs={needs} onChange={setNeeds} /><div className="form-footer">{validation && <span role="alert">{validation}</span>}<button className="primary-button" type="submit">{householdForm ? "Create household" : "Add guest"}</button></div></form>}
    {editingHousehold && <form className="editor-form inline-editor" onSubmit={saveHousehold}><strong>Edit household details</strong><label>Name<input value={householdName} onChange={(event) => setHouseholdName(event.target.value)} /></label><div className="form-row"><label>Side<select value={side} onChange={(event) => setSide(event.target.value as Household["side"])}><option value="bride">Bride</option><option value="groom">Groom</option><option value="both">Both</option></select></label><label>Priority<select value={tier} onChange={(event) => setTier(event.target.value as Tier)}><option value="critical">Critical</option><option value="high">High</option><option value="normal">Normal</option></select></label></div><label>Pinned table (optional)<select value={problem.households.find((item) => item.id === editingHousehold)?.pinnedTableId ?? ""} onChange={(event) => onChange({ ...problem, households: problem.households.map((item) => item.id === editingHousehold ? { ...item, pinnedTableId: event.target.value || undefined } : item) })}><option value="">No pin</option>{problem.tables.map((table) => <option key={table.id} value={table.id}>{table.label}</option>)}</select></label>{validation && <span role="alert">{validation}</span>}<button className="primary-button">Save household</button><button type="button" className="text-button" onClick={() => setEditingHousehold("")}>Cancel</button></form>}
    {editingGuest && <form className="editor-form inline-editor" onSubmit={saveGuest}><strong>Edit guest</strong><label>Name<input value={guestName} onChange={(event) => setGuestName(event.target.value)} /></label><label>Household<select value={householdId} onChange={(event) => setHouseholdId(event.target.value)}>{problem.households.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label><NeedPicker needs={needs} onChange={setNeeds} />{validation && <span role="alert">{validation}</span>}<button className="primary-button">Save guest</button><button type="button" className="text-button" onClick={() => setEditingGuest("")}>Cancel</button></form>}
    <div className="guest-table-wrap"><table className="guest-table"><thead><tr><th>HOUSEHOLD / GUEST</th><th>SIDE</th><th>PRIORITY</th><th>NEEDS</th><th>MANAGE</th></tr></thead><tbody>{filteredHouseholds.map((household) => { const members = household.guestIds.map((id) => guestsById.get(id)).filter((guest): guest is Guest => Boolean(guest)); return <Fragment key={household.id}><tr className="household-row"><td><b>{household.name}</b><small>{household.id} · {members.length} guests · {household.seatCost} weighted seats</small></td><td className="capitalize">{household.side}</td><td><span className={`tier-tag tier-${household.tier}`}>{household.tier}</span></td><td>{household.pinnedTableId ? <span className="need-chip">Pinned · {household.pinnedTableId}</span> : <span className="muted">—</span>}</td><td><button className="text-button" onClick={() => startHouseholdEdit(household)}><Pencil size={12} /> Edit</button><button className="text-button danger-text" onClick={() => removeHousehold(household)}><Trash2 size={12} /> Remove</button></td></tr>{members.map((guest) => <tr key={guest.id} className="guest-row"><td>↳ {guest.name}<small>{guest.id}</small></td><td /><td /><td><div className="need-tags">{guest.needs.length ? guest.needs.map((need) => <span key={need}>{need.replaceAll("_", " ")}</span>) : <span className="muted">—</span>}</div></td><td><button className="text-button" onClick={() => startGuestEdit(guest)}><Pencil size={12} /> Edit</button><button className="text-button danger-text" onClick={() => removeGuest(guest)}><Trash2 size={12} /> Remove</button></td></tr>)}</Fragment>; })}</tbody></table></div>
    {!filteredHouseholds.length && <div className="empty-inline">No households match these filters.</div>}
  </section>;
}

function NeedPicker({ needs, onChange }: { needs: Need[]; onChange: (needs: Need[]) => void }) {
  const choices: Need[] = ["draught_sensitive", "wheelchair", "infant", "child", "vip", "medical"];
  return <fieldset className="need-picker"><legend>Guest needs</legend>{choices.map((need) => <label key={need}><input type="checkbox" checked={needs.includes(need)} onChange={(event) => onChange(event.target.checked ? [...needs, need] : needs.filter((item) => item !== need))} />{need.replaceAll("_", " ")}</label>)}</fieldset>;
}

function RuleManager({ problem, onChange }: { problem: SolverProblem; onChange: (problem: SolverProblem) => void }) {
  const [kind, setKind] = useState<"together" | "separate" | "avoid_table">("separate");
  const [a, setA] = useState(""); const [b, setB] = useState(""); const [tableId, setTableId] = useState(""); const [distance, setDistance] = useState("4"); const [message, setMessage] = useState("");
  function addRule(event: React.FormEvent<HTMLFormElement>) { event.preventDefault(); setMessage(""); if (!a || (kind !== "avoid_table" && (!b || a === b)) || (kind === "avoid_table" && !tableId)) { setMessage("Choose valid, distinct guests and a table where required."); return; }
    const id = nextId("R_UI", problem.rules.map((rule) => rule.id));
    const rule: Rule = kind === "avoid_table" ? { id, kind, subject: a, tableId } : kind === "separate" ? { id, kind, a, b, minDistance: Number(distance) } : { id, kind, a, b };
    onChange({ ...problem, rules: [...problem.rules, rule] }); setA(""); setB(""); setMessage("Rule added. It will be checked as a hard constraint on the next solve.");
  }
  return <div className="rule-layout"><section className="panel"><span className="eyebrow">HARD SEATING RULES</span><h3>Keep important promises</h3><p className="helper-copy">These supported rules are sent unchanged to the solver. They are never relaxed to make a plan appear successful.</p><form className="editor-form rule-form" onSubmit={addRule}><label>Rule type<select value={kind} onChange={(event) => setKind(event.target.value as typeof kind)}><option value="separate">Keep guests separate</option><option value="together">Seat guests together</option><option value="avoid_table">Avoid a table</option></select></label><label>{kind === "avoid_table" ? "Guest" : "First guest"}<select value={a} onChange={(event) => setA(event.target.value)}><option value="">Choose guest</option>{problem.guests.map((guest) => <option key={guest.id} value={guest.id}>{guest.name} · {guest.id}</option>)}</select></label>{kind !== "avoid_table" && <label>Second guest<select value={b} onChange={(event) => setB(event.target.value)}><option value="">Choose guest</option>{problem.guests.map((guest) => <option key={guest.id} value={guest.id}>{guest.name} · {guest.id}</option>)}</select></label>}{kind === "separate" && <label>Minimum distance (metres)<input type="number" min="0" step="0.5" value={distance} onChange={(event) => setDistance(event.target.value)} /></label>}{kind === "avoid_table" && <label>Table to avoid<select value={tableId} onChange={(event) => setTableId(event.target.value)}><option value="">Choose table</option>{problem.tables.map((table) => <option key={table.id} value={table.id}>{table.label}</option>)}</select></label>}{message && <span role="status">{message}</span>}<button className="primary-button"><Plus size={15} /> Add hard rule</button></form></section><section className="panel"><span className="eyebrow">CURRENT RULES</span><h3>{problem.rules.length} rules in this plan</h3><div className="rule-list">{problem.rules.map((rule) => <div key={rule.id}><span className="rule-type">{rule.kind.replace("_", " ")}</span><b>{describeRule(problem, rule)}</b><button className="icon-button" aria-label={`Remove rule ${rule.id}`} onClick={() => onChange({ ...problem, rules: problem.rules.filter((item) => item.id !== rule.id) })}><Trash2 size={14} /></button></div>)}{!problem.rules.length && <p className="muted">No rules have been added.</p>}</div><div className="access-note"><Armchair size={17} /><span><b>Accessible seating</b> is enforced from guest wheelchair needs and each table’s accessible flag and bay count. Mark the need on a guest in Guest list.</span></div></section></div>;
}

function RepairPanel({ problem, solution, busy, error, result, proposal, canAccept, currentRevision, onAccept, onReject, onSubmit }: {
  problem: SolverProblem;
  solution: SolverSolution;
  busy: boolean;
  error: string;
  result: RepairResult | null;
  proposal: StoredRepair | null;
  canAccept: boolean;
  currentRevision: number;
  onAccept: () => void;
  onReject: () => void;
  onSubmit: (delta: Delta) => Promise<void>;
}) {
  const [mode, setMode] = useState<"add_household" | "cancel_guest" | "cancel_household">("add_household");
  const [name, setName] = useState(""); const [guestNames, setGuestNames] = useState(""); const [targetHousehold, setTargetHousehold] = useState("");
  const [side, setSide] = useState<Household["side"]>("both"); const [tier, setTier] = useState<Tier>("normal"); const [needs, setNeeds] = useState<Need[]>([]); const [formError, setFormError] = useState("");
  function submit(event: React.FormEvent<HTMLFormElement>) { event.preventDefault(); setFormError(""); const receivedAt = new Date().toISOString();
    if (mode === "cancel_household") { if (!targetHousehold) { setFormError("Choose a household to cancel."); return; } void onSubmit({ kind: "cancel", payload: { householdId: targetHousehold }, receivedAt }); return; }
    if (mode === "cancel_guest") {
      if (!targetHousehold) { setFormError("Choose a guest to cancel."); return; }
      const guest = problem.guests.find((item) => item.id === targetHousehold);
      const household = problem.households.find((item) => item.id === guest?.householdId);
      if (!guest || !household) { setFormError("That guest is no longer in the current plan."); return; }
      if (household.guestIds.length === 1) void onSubmit({ kind: "cancel", payload: { householdId: household.id }, receivedAt });
      else void onSubmit({ kind: "resize", payload: { householdId: household.id, removeGuestIds: [guest.id] }, receivedAt });
      return;
    }
    const names = guestNames.split(/[,\n]/).map((value) => value.trim()).filter(Boolean);
    if (!name.trim() || !names.length) { setFormError("Enter a household name and at least one guest name."); return; }
    const householdId = nextId("H_LATE", problem.households.map((item) => item.id));
    const usedGuestIds = problem.guests.map((guest) => guest.id);
    const guestIds = names.map(() => { const id = nextId("G_LATE", usedGuestIds); usedGuestIds.push(id); return id; });
    const seatCostPerGuest = needs.includes("wheelchair") ? Number(problem.options.wheelchairSeatCost ?? 2) : 1;
    const household: SolverProblem["households"][number] = { id: householdId, name: name.trim(), guestIds, side, tier, splittable: false, size: guestIds.length, seatCost: guestIds.length * seatCostPerGuest };
    const guests = names.map((guestName, index): Guest => ({ id: guestIds[index], name: guestName, householdId, needs }));
    const delta: Delta = { kind: "add_household", payload: { household, guests }, receivedAt };
    void onSubmit(delta);
  }
  const proposalIsStale = proposal !== null && proposal.sourceRevision !== currentRevision;
  return <section className="repair-card">
    <div className="section-head"><div><span className="eyebrow">LATE RSVP · INCREMENTAL REPAIR</span><h3>Make room for a change</h3></div><RefreshCw size={17} className="muted" /></div>
    <p className="helper-copy">Repair starts from the verified seating result and keeps critical and pinned placements protected.</p>
    <div className="repair-mode">
      <button className={mode === "add_household" ? "selected" : ""} onClick={() => { setMode("add_household"); setTargetHousehold(""); }}>Add late household</button>
      <button className={mode === "cancel_guest" ? "selected" : ""} onClick={() => { setMode("cancel_guest"); setTargetHousehold(""); }}>Remove cancelled guest</button>
      <button className={mode === "cancel_household" ? "selected" : ""} onClick={() => { setMode("cancel_household"); setTargetHousehold(""); }}>Cancel household</button>
    </div>
    <form className="repair-form" onSubmit={submit}>
      {mode === "cancel_household" ? <label>Household to cancel<select value={targetHousehold} onChange={(event) => setTargetHousehold(event.target.value)}><option value="">Choose household</option>{problem.households.map((household) => <option key={household.id} value={household.id}>{household.name} · {household.guestIds.length} guests</option>)}</select></label> : mode === "cancel_guest" ? <label>Guest to remove<select value={targetHousehold} onChange={(event) => setTargetHousehold(event.target.value)}><option value="">Choose guest</option>{problem.guests.map((guest) => <option key={guest.id} value={guest.id}>{guest.name} · {problem.households.find((household) => household.id === guest.householdId)?.name}</option>)}</select></label> : <><label>Household name<input value={name} onChange={(event) => setName(event.target.value)} placeholder="Late RSVP household" /></label><label>Guest names <small>Separate names with commas</small><textarea value={guestNames} onChange={(event) => setGuestNames(event.target.value)} placeholder="Guest one, Guest two" /></label><div className="form-row"><label>Side<select value={side} onChange={(event) => setSide(event.target.value as Household["side"])}><option value="bride">Bride</option><option value="groom">Groom</option><option value="both">Both</option></select></label><label>Priority<select value={tier} onChange={(event) => setTier(event.target.value as Tier)}><option value="critical">Critical</option><option value="high">High</option><option value="normal">Normal</option></select></label></div><NeedPicker needs={needs} onChange={setNeeds} /></>}
      {formError && <span role="alert">{formError}</span>}
      <button className="primary-button" disabled={busy || solution.status === "error" || solution.status === "infeasible"}>{busy ? <LoaderCircle size={15} className="spin" /> : <RefreshCw size={15} />}{busy ? "Repairing plan…" : "Submit repair"}</button>
    </form>
    {error && <div className="inline-error" role="alert">Repair error: {error}</div>}
    {result && <div className={`repair-result ${result.status === "PROPOSED" ? "" : "repair-failed"}`} role="status">
      <b>{result.status === "PROPOSED" ? "Repair proposed" : result.status === "INFEASIBLE" ? "Repair is infeasible" : "Solver could not confirm repair"}</b>
      <p>{result.summary}</p>
      {result.status === "PROPOSED" && <>
        <p>{result.diff.moves} household moves · {result.guestsAffected} guests affected · tier {result.diff.tier}</p>
        {result.diff.moved.map((move) => <div key={move.householdId} className="move-row"><span>{result.problem.households.find((household) => household.id === move.householdId)?.name ?? move.householdId}</span><b>{move.from} → {move.to}</b><small>{move.reason}</small></div>)}
        <div className="repair-history-moves"><b>Proposed assignments ({Object.keys(result.updatedAssignments).length})</b>{Object.entries(result.updatedAssignments).map(([householdId, tableId]) => <div key={householdId}><span>{result.problem.households.find((household) => household.id === householdId)?.name ?? householdId}</span><strong>{tableId}</strong></div>)}</div>
        {result.solution.explanations && <div className="repair-history-explanations"><b>Proposed placement explanations</b>{Object.entries(result.solution.explanations).slice(0, 6).map(([householdId, explanation]) => <p key={householdId}>{result.problem.households.find((household) => household.id === householdId)?.name ?? householdId}: table {explanation.table}, warmth rank {explanation.warmthRank}{explanation.whyNotBetter.length ? `; ${explanation.whyNotBetter.map((entry) => `${entry.table} (${entry.blockedBy})`).join(", ")}` : "; no better eligible table had room."}</p>)}</div>}
        {proposal && <div className="repair-proposal-actions"><span>{proposalIsStale ? "The event changed after this proposal was created. Reject it and run a new repair." : "The active event and accepted plan are unchanged until you accept."}</span><button className="primary-button" disabled={busy || !canAccept || proposalIsStale} onClick={onAccept}>Accept proposal</button><button className="secondary-button" disabled={busy} onClick={onReject}>Reject proposal</button></div>}
      </>}
      {result.status !== "PROPOSED" && <p>{result.solution.status === "error" ? "This is a solver error or timeout, not proven infeasibility." : "No hard constraint was relaxed."}</p>}
    </div>}
  </section>;
}

function describeRule(problem: SolverProblem, rule: Rule): string {
  const guestName = (id: string) => problem.guests.find((guest) => guest.id === id)?.name ?? id;
  if (rule.kind === "avoid_table") return `${guestName(rule.subject)} avoids ${rule.tableId}`;
  const relation = rule.kind === "together" ? "with" : rule.kind === "near" ? "near" : "apart from";
  return `${guestName(rule.a)} ${relation} ${guestName(rule.b)}${rule.kind === "separate" && rule.minDistance ? ` · ${rule.minDistance} m` : ""}`;
}

function ruleReferencesGuest(rule: Rule, guestId: string): boolean {
  return ("a" in rule && rule.a === guestId) || ("b" in rule && rule.b === guestId) || ("subject" in rule && rule.subject === guestId);
}

function nextId(prefix: string, existing: string[]): string {
  const occupied = new Set(existing);
  let index = 1;
  while (occupied.has(`${prefix}_${index}`)) index += 1;
  return `${prefix}_${index}`;
}

function exportPlan(problem: SolverProblem, solution: SolverSolution): void {
  const householdById = new Map(problem.households.map((household) => [household.id, household]));
  const quote = (value: string) => `"${value.replaceAll('"', '""')}"`;
  const lines = [["Household ID", "Household", "Table ID", "Table", "Guest count", "Weighted seats"].join(",")];
  for (const [householdId, tableId] of Object.entries(solution.assignments).sort(([left], [right]) => left.localeCompare(right))) {
    const household = householdById.get(householdId);
    if (!household) continue;
    const table = problem.tables.find((item) => item.id === tableId);
    lines.push([household.id, household.name, tableId, table?.label ?? tableId, String(household.guestIds.length), String(household.seatCost)].map(quote).join(","));
  }
  const blob = new Blob([lines.join("\r\n")], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob); const link = document.createElement("a");
  link.href = url; link.download = "shaadi-seating-plan.csv"; link.click(); URL.revokeObjectURL(url);
}

function HallOverview({ tables, households, solution }: { tables: SolverProblem["tables"]; households: SolverProblem["households"]; solution: Awaited<ReturnType<LocalAppApi["legacy"]["solveSeating"]>> | null }) {
  return <section className="panel hall-panel"><div className="section-head"><div><span className="eyebrow">ROOM LAYOUT</span><h3>{tables.length} tables in the reception hall</h3></div><span className="subtle">Warmth values are computed from the fixture geometry.</span></div><HallMap tables={tables} households={households} solution={solution} selected="" onSelect={() => undefined} /><div className="map-legend"><span><i className="legend-dot warm" />Warmer</span><span><i className="legend-dot mild" />Comfortable</span><span><i className="legend-dot cool" />Cooler</span><span><i className="legend-ring" />Accessible</span></div></section>;
}

function HallMap({ tables, households, solution, selected, onSelect }: { tables: SolverProblem["tables"]; households: SolverProblem["households"]; solution: Awaited<ReturnType<LocalAppApi["legacy"]["solveSeating"]>> | null; selected: string; onSelect: (householdId: string) => void }) {
  const loads = new Map<string, number>();
  const assigned = solution && ["optimal", "feasible"].includes(solution.status) ? solution.assignments : {};
  for (const household of households) { const tableId = assigned[household.id]; if (tableId) loads.set(tableId, (loads.get(tableId) ?? 0) + household.seatCost); }
  const bounds = tables.reduce((box, table) => ({ minX: Math.min(box.minX, table.pos.x), maxX: Math.max(box.maxX, table.pos.x), minY: Math.min(box.minY, table.pos.y), maxY: Math.max(box.maxY, table.pos.y) }), { minX: Infinity, maxX: -Infinity, minY: Infinity, maxY: -Infinity });
  const assignedHousehold = (tableId: string) => households.find((household) => assigned[household.id] === tableId && household.id === selected);
  return <div className="hall-map" role="group" aria-label="Hall table layout">{tables.map((table) => { const x = 9 + ((table.pos.x - bounds.minX) / Math.max(1, bounds.maxX - bounds.minX)) * 82; const y = 11 + ((table.pos.y - bounds.minY) / Math.max(1, bounds.maxY - bounds.minY)) * 76; const used = loads.get(table.id) ?? 0; const household = assignedHousehold(table.id); const warmth = table.warmth ?? 50; const tone = warmth >= 72 ? "warm" : warmth >= 45 ? "mild" : "cool"; return <button key={table.id} className={`map-table ${tone} ${table.accessible ? "accessible" : ""} ${table.reserved ? "reserved" : ""} ${household ? "selected" : ""}`} style={{ left: `${x}%`, top: `${y}%` }} onClick={() => household && onSelect(household.id)} title={`${table.label}: ${used} weighted seats, capacity ${table.capacity}${table.accessible ? ", accessible" : ""}`} aria-label={`${table.label}, ${used} of ${table.capacity} weighted seats, warmth ${warmth}${table.accessible ? ", accessible" : ""}`}><span>{table.label}</span><small>{used}/{table.capacity}</small>{table.accessible && <Armchair size={11} />}{table.reserved && <span className="lock-dot">•</span>}</button>; })}<div className="map-door"><DoorOpen size={14} /> Entrance</div></div>;
}

function HallMini({ tables }: { tables: SolverProblem["tables"] }) { return <div className="hall-mini" aria-hidden="true">{tables.slice(0, 30).map((table) => { const warmth = table.warmth ?? 50; return <span key={table.id} className={warmth >= 72 ? "warm" : warmth >= 45 ? "mild" : "cool"} />; })}</div>; }

function Metrics({ metrics }: { metrics: NonNullable<Awaited<ReturnType<LocalAppApi["legacy"]["solveSeating"]>>["metrics"]> }) { return <div className="metrics-grid"><Metric label="Average warmth" value={`${Math.round(metrics.avgWarmth)}°`} /><Metric label="Coolest regular table" value={`${metrics.minWarmthNormal}°`} /><Metric label="Critical guests" value={`${metrics.minWarmthCritical}°`} /><Metric label="Open seats" value={metrics.freeSeats} /><Metric label="Tables with room" value={metrics.tablesWithSlack} /><Metric label="Solve time" value={`${(metrics.solveMs / 1000).toFixed(1)}s`} /></div>; }
function Metric({ label, value }: { label: string; value: string | number }) { return <div className="metric-card"><span>{label}</span><b>{value}</b></div>; }
