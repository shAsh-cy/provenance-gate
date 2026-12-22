// The app's one store: routing, theme, data files, replay playback, audit
// verification and the Live connection. Components read slices through
// useStore and call these methods from event handlers; nothing here renders.
// Side effects (fetch, timers, history, storage, digest) come in through
// AppDeps so tests can drive every path.
import { TAMPER_INDEX, tamper, verifyChain, type RecordCheck } from "../data/audit.ts";
import { webCryptoDigest, type Digest } from "../data/canonical.ts";
import { IDLE, loadJson, type Fetch, type Resource } from "../data/load.ts";
import { openingMode, openingScenario } from "../checkpoint/model/calls.ts";
import { alignedReplay, type ReplayMode } from "../data/align.ts";
import { SseParser } from "../data/sse.ts";
import type { AuditSampleFile, BenchFile, EvidenceFile, OracleFile, PerfFile, Scenario, ScenarioFile } from "../data/types.ts";
import { Store } from "../store.ts";
import type { Keys } from "./pageKey.ts";
import { ConsoleClient, INITIAL_CONSOLE, type ConsoleState } from "./console.ts";
import { PORT_KEY, applyEvent, initialLive, parseEvent, refusalOf, setApprovalStatus, validPort, type LiveState } from "./live.ts";

export const VIEWS = ["replay", "flow", "bench", "live", "audit"] as const;
export type ViewId = (typeof VIEWS)[number];
export type Theme = "light" | "dark";
/** The two interfaces over this one store. */
export const UIS = ["checkpoint", "minimal"] as const;
export type Ui = (typeof UIS)[number];
export const UI_KEY = "provgate.view";
export type Side = "left" | "right";

export interface DataFiles {
  scenarios: Resource<ScenarioFile>;
  bench: Resource<BenchFile>;
  perf: Resource<PerfFile>;
  evidence: Resource<EvidenceFile>;
  audit: Resource<AuditSampleFile>;
  oracle: Resource<OracleFile>;
}
export type DataKey = keyof DataFiles;

const FILES: Record<DataKey, { url: string; schema: string }> = {
  scenarios: { url: "/data/scenarios.json", schema: "provgate.scenarios/1" },
  bench: { url: "/data/bench.json", schema: "provgate.bench/1" },
  perf: { url: "/data/perf.json", schema: "provgate.perf/1" },
  evidence: { url: "/data/evidence.json", schema: "provgate.evidence/1" },
  audit: { url: "/data/audit-sample.json", schema: "provgate.audit-sample/1" },
  oracle: { url: "/data/oracle.json", schema: "provgate.oracle/1" },
};

const VIEW_DATA: Record<ViewId, DataKey[]> = {
  replay: ["scenarios"],
  flow: ["scenarios"],
  bench: ["bench", "perf"],
  live: [],
  audit: ["audit"],
};

export interface AuditState {
  tampered: boolean;
  checks: RecordCheck[] | null;
}

/** A check of the log the reader started: the count of records hashed so far, then where it broke. */
export type LogCheck =
  | { phase: "idle" }
  | { phase: "running"; done: number; total: number }
  | { phase: "good"; total: number }
  | { phase: "bad"; brokenSeq: number; total: number };

export interface AppState {
  ui: Ui;
  view: ViewId;
  theme: Theme;
  data: DataFiles;
  /** Scenario selected in Replay and Flow; null means the file's opening entry. */
  scenarioId: string | null;
  step: number | null;
  playing: boolean;
  /** The defended side Replay shows: mode A where the scenario has a mode A run (ADR 0073). */
  replayMode: ReplayMode;
  /** Whether the reader picked `replayMode` for this scenario. Until then a run opens on the side that shows the most (shownMode). */
  modeChosen: boolean;
  flowSide: Side;
  audit: AuditState;
  logCheck: LogCheck;
  live: LiveState;
  console: ConsoleState;
}

export interface AppDeps {
  fetch: Fetch;
  digest?: Digest;
  storage?: Pick<Storage, "getItem" | "setItem" | "removeItem"> | null;
  /** The page keys of the console (state/pageKey.ts). */
  pageKey?: Keys;
  /** Called with the new hash when the store changes the route. */
  writeHash?: (hash: string) => void;
  /** Called when the reader switches interface, to update `?view=`. */
  writeUi?: (ui: Ui) => void;
  stepMs?: number;
  /** Let the browser draw while many records are hashed. */
  breathe?: () => Promise<void>;
  /** Milliseconds that only go forward. */
  now?: () => number;
}

/** Work that takes longer than one frame has to let the browser draw. */
const FRAME_MS = 16;

/** Ends after the next frame. A hidden tab draws none, so a timer ends it there. */
export function nextFrame(): Promise<void> {
  return new Promise((resolve) => {
    const done = () => {
      resolve();
    };
    requestAnimationFrame(done);
    setTimeout(done, 100);
  });
}

export interface Route {
  view: ViewId;
  scenarioId: string | null;
}

function asUi(value: string | null): Ui | null {
  return UIS.find((ui) => ui === value) ?? null;
}

/** The interface to open: `?view=`, else the remembered choice, else Checkpoint. */
export function initialUi(search: string, storage: Pick<Storage, "getItem"> | null): Ui {
  return asUi(new URLSearchParams(search).get("view")) ?? asUi(storage?.getItem(UI_KEY) ?? null) ?? "checkpoint";
}

/** A name from the address. A broken escape such as a lone "%" names no run, and must not stop the page. */
function decoded(name: string): string | null {
  try {
    return decodeURIComponent(name);
  } catch {
    return null;
  }
}

export function parseHash(hash: string): Route {
  const [view = "", scenario] = hash.replace(/^#/, "").split("/");
  const known = (VIEWS as readonly string[]).includes(view) ? (view as ViewId) : "replay";
  return { view: known, scenarioId: scenario === undefined || scenario === "" ? null : decoded(scenario) };
}

export function routeHash(view: ViewId, scenarioId: string | null): string {
  return (view === "replay" || view === "flow") && scenarioId !== null ? `#${view}/${encodeURIComponent(scenarioId)}` : `#${view}`;
}

/** The defended run on screen: the one the reader picked, else the one the recorded data says to open with. */
export function shownMode(scenario: Scenario, { replayMode, modeChosen }: Pick<AppState, "replayMode" | "modeChosen">): ReplayMode {
  if (scenario.mode_a === undefined) return "B";
  return modeChosen ? replayMode : openingMode(scenario);
}

export class AppStore extends Store<AppState> {
  private readonly deps: AppDeps;
  private timer: ReturnType<typeof setInterval> | null = null;
  private liveAbort: AbortController | null = null;
  private token = "";
  private auditRun = 0;
  private logRun = 0;
  readonly consoleClient: ConsoleClient;

  constructor(deps: AppDeps, initial: { route: Route; theme: Theme; ui: Ui }) {
    const port = deps.storage?.getItem(PORT_KEY) ?? null;
    super({
      ui: initial.ui,
      view: initial.route.view,
      theme: initial.theme,
      data: { scenarios: IDLE, bench: IDLE, perf: IDLE, evidence: IDLE, audit: IDLE, oracle: IDLE },
      scenarioId: initial.route.scenarioId,
      step: null,
      playing: false,
      replayMode: "A",
      modeChosen: false,
      flowSide: "right",
      audit: { tampered: false, checks: null },
      logCheck: { phase: "idle" },
      live: initialLive(port),
      console: INITIAL_CONSOLE,
    });
    this.deps = deps;
    this.consoleClient = new ConsoleClient(
      deps.fetch,
      (console) => {
        this.update({ console });
      },
      deps.pageKey,
    );
  }

  /** Load the evidence strip (evidence.json, with bench.json for its run counts and perf.json for its latency) and the data the current view needs. */
  start(): void {
    void this.ensure("evidence");
    void this.ensure("bench");
    void this.ensure("perf");
    for (const key of VIEW_DATA[this.getSnapshot().view]) void this.ensure(key);
    if (this.getSnapshot().ui === "checkpoint") this.ensureAll();
  }

  /** Checkpoint is one page, so it needs every file. The opening screen's file is asked for before the others. */
  ensureAll(): void {
    for (const key of ["scenarios", "perf", "evidence", "audit", "oracle", "bench"] as const) void this.ensure(key);
  }

  // ---- routing and theme ----------------------------------------------------

  /** Change interface and remember it. Scenario, step and theme stay as they are. */
  setUi(ui: Ui): void {
    this.pause();
    this.update({ ui });
    if (ui === "checkpoint") this.ensureAll();
    this.deps.storage?.setItem(UI_KEY, ui);
    this.deps.writeUi?.(ui);
  }

  /** Apply a route from the address bar. */
  applyRoute(route: Route): void {
    if (route.view !== this.getSnapshot().view) this.pause();
    const scenarioChanged = route.scenarioId !== null && route.scenarioId !== this.getSnapshot().scenarioId;
    this.update(scenarioChanged ? { view: route.view, scenarioId: route.scenarioId, step: null, modeChosen: false } : { view: route.view });
    for (const key of VIEW_DATA[route.view]) void this.ensure(key);
  }

  selectView(view: ViewId): void {
    this.applyRoute({ view, scenarioId: null });
    this.deps.writeHash?.(routeHash(view, this.getSnapshot().scenarioId));
  }

  setTheme(theme: Theme): void {
    this.update({ theme });
  }

  // ---- data files -----------------------------------------------------------

  async ensure(key: DataKey): Promise<void> {
    const status = this.getSnapshot().data[key].status;
    if (status === "idle") await this.reload(key);
  }

  async reload(key: DataKey): Promise<void> {
    this.setData(key, { status: "loading", data: null, error: null });
    const { url, schema } = FILES[key];
    const resource = await loadJson(this.deps.fetch, url, schema);
    this.setData(key, resource);
    if (key === "audit") void this.verifyAudit();
  }

  private setData(key: DataKey, resource: Resource<unknown>): void {
    this.update({ data: { ...this.getSnapshot().data, [key]: resource } });
  }

  // ---- replay ---------------------------------------------------------------

  selectScenario(id: string): void {
    this.pause();
    this.update({ scenarioId: id, step: null, modeChosen: false });
    const { view } = this.getSnapshot();
    this.deps.writeHash?.(routeHash(view, id));
  }

  /** Select the call at timeline position `step` of the run in `mode`. */
  selectCall(mode: ReplayMode, step: number): void {
    this.pause();
    this.update({ replayMode: mode, modeChosen: true, step });
  }

  /** Number of timeline positions for the selected scenario. */
  stepCount(): number {
    const { data, scenarioId } = this.getSnapshot();
    const list = data.scenarios.data?.scenarios ?? [];
    const scenario = list.find((s) => s.id === scenarioId) ?? openingScenario(list);
    return scenario === undefined ? 0 : alignedReplay(scenario, shownMode(scenario, this.getSnapshot())).length;
  }

  /** Show the defended side in mode A or mode B; the timeline goes to the end of the new alignment. */
  setReplayMode(replayMode: ReplayMode): void {
    this.pause();
    this.update({ replayMode, modeChosen: true, step: null });
  }

  /** The timeline position; null in state means "at the end". */
  position(): number {
    const last = Math.max(0, this.stepCount() - 1);
    const { step } = this.getSnapshot();
    return step === null ? last : Math.min(step, last);
  }

  seek(step: number): void {
    const last = Math.max(0, this.stepCount() - 1);
    this.update({ step: Math.max(0, Math.min(last, step)) });
  }

  stepBy(delta: number): void {
    this.pause();
    this.seek(this.position() + delta);
  }

  play(): void {
    if (this.timer !== null) return;
    const last = this.stepCount() - 1;
    if (last <= 0) return;
    if (this.position() >= last) this.update({ step: 0 });
    this.update({ playing: true });
    this.timer = setInterval(() => {
      this.tick();
    }, this.deps.stepMs ?? 1400);
  }

  private tick(): void {
    const next = this.position() + 1;
    this.seek(next);
    if (next >= this.stepCount() - 1) this.pause();
  }

  pause(): void {
    if (this.timer !== null) clearInterval(this.timer);
    this.timer = null;
    this.update({ playing: false });
  }

  setFlowSide(flowSide: Side): void {
    this.update({ flowSide });
  }

  // ---- audit ----------------------------------------------------------------

  setTampered(tampered: boolean): void {
    this.logRun++;
    this.update({ audit: { tampered, checks: null }, logCheck: { phase: "idle" } });
    void this.verifyAudit();
  }

  async verifyAudit(): Promise<void> {
    const { data, audit } = this.getSnapshot();
    const file = data.audit.data;
    if (file === null) return;
    const run = ++this.auditRun;
    const records = audit.tampered ? tamper(file.records, TAMPER_INDEX) : file.records;
    const checks = await verifyChain(file.anchor, records, this.deps.digest ?? webCryptoDigest);
    if (run === this.auditRun) this.update({ audit: { tampered: audit.tampered, checks } });
  }

  /** Hash the whole log again and count along; stops at the earliest record that does not match. */
  async checkLog(): Promise<void> {
    const { data, audit } = this.getSnapshot();
    const file = data.audit.data;
    if (file === null) return;
    const run = ++this.logRun;
    const records = audit.tampered ? tamper(file.records, TAMPER_INDEX) : file.records;
    const total = records.length;
    const batch = Math.max(1, Math.ceil(total / 60));
    const digest = this.deps.digest ?? webCryptoDigest;
    const now = this.deps.now ?? (() => performance.now());
    let breathed = now();
    let anchor = file.anchor;
    this.update({ logCheck: { phase: "running", done: 0, total } });
    for (let start = 0; start < total; start += batch) {
      const checks = await verifyChain(anchor, records.slice(start, start + batch), digest);
      if (run !== this.logRun) return;
      const broken = checks.find((c) => c.status !== "verified");
      if (broken !== undefined) {
        this.update({ logCheck: { phase: "bad", brokenSeq: broken.seq, total } });
        return;
      }
      anchor = checks.at(-1)?.computed ?? anchor;
      this.update({ logCheck: { phase: "running", done: start + checks.length, total } });
      if (now() - breathed <= FRAME_MS) continue;
      await this.deps.breathe?.();
      breathed = now();
      if (run !== this.logRun) return;
    }
    this.update({ logCheck: { phase: "good", total } });
  }

  // ---- live -----------------------------------------------------------------

  private setLive(patch: Partial<LiveState>): void {
    this.update({ live: { ...this.getSnapshot().live, ...patch } });
  }

  setPort(port: string): void {
    this.setLive({ port });
  }

  setRememberPort(rememberPort: boolean): void {
    this.setLive({ rememberPort });
    if (!rememberPort) this.deps.storage?.removeItem(PORT_KEY);
  }

  async connect(token: string): Promise<void> {
    const { port, rememberPort } = this.getSnapshot().live;
    if (!validPort(port) || token.trim() === "") {
      this.setLive({ phase: "unconfigured", detail: "Enter a port between 1 and 65535 and an operator token." });
      return;
    }
    if (rememberPort) this.deps.storage?.setItem(PORT_KEY, port);
    this.liveAbort?.abort();
    const abort = new AbortController();
    this.liveAbort = abort;
    this.token = token.trim();
    this.setLive({ ...initialLive(null), port, rememberPort, phase: "connecting" });
    let response: Response;
    try {
      response = await this.deps.fetch(`http://127.0.0.1:${port}/events`, {
        headers: { Authorization: `Bearer ${this.token}`, Accept: "text/event-stream" },
        cache: "no-store",
        signal: abort.signal,
      });
    } catch {
      if (!abort.signal.aborted) this.setLive({ phase: "unreachable", detail: null });
      return;
    }
    if (!response.ok || response.body === null) {
      const refusal = refusalOf(response.status, await response.text().catch(() => ""));
      if (!abort.signal.aborted) this.setLive(refusal);
      return;
    }
    await this.read(response.body, abort);
  }

  private async read(body: ReadableStream<Uint8Array>, abort: AbortController): Promise<void> {
    const reader = body.getReader();
    const decoder = new TextDecoder();
    const parser = new SseParser();
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done || abort.signal.aborted) break;
        for (const message of parser.feed(decoder.decode(value, { stream: true }))) {
          const event = parseEvent(message.data);
          if (event === null) continue;
          this.update({ live: applyEvent(this.getSnapshot().live, event) });
          if (this.getSnapshot().live.phase === "version_mismatch") {
            abort.abort();
            return;
          }
        }
      }
    } catch {
      // A reset connection ends the stream like a close does.
    }
    if (!abort.signal.aborted) this.setLive({ phase: "unreachable", detail: "The gateway closed the event stream." });
  }

  /** Connect again with the token already held in memory. */
  retry(): Promise<void> {
    return this.connect(this.token);
  }

  disconnect(): void {
    this.liveAbort?.abort();
    this.liveAbort = null;
    this.token = "";
    const { port, rememberPort } = this.getSnapshot().live;
    this.update({ live: { ...initialLive(null), port, rememberPort } });
  }

  async resolveApproval(id: string, verdict: "approve" | "deny"): Promise<void> {
    const { port } = this.getSnapshot().live;
    this.update({ live: setApprovalStatus(this.getSnapshot().live, id, "sending") });
    let status: "approved" | "denied" | "failed";
    try {
      const response = await this.deps.fetch(`http://127.0.0.1:${port}/approvals/${encodeURIComponent(id)}/${verdict}`, {
        method: "POST",
        headers: { Authorization: `Bearer ${this.token}` },
      });
      status = response.ok ? (verdict === "approve" ? "approved" : "denied") : "failed";
    } catch {
      status = "failed";
    }
    this.update({ live: setApprovalStatus(this.getSnapshot().live, id, status) });
  }
}
