// The app's one store: routing, theme, data files, replay playback, audit
// verification and the Live connection. Components read slices through
// useStore and call these methods from event handlers; nothing here renders.
// Side effects (fetch, timers, history, storage, digest) come in through
// AppDeps so tests can drive every path.
import { TAMPER_INDEX, tamper, verifyChain, type RecordCheck } from "../data/audit.ts";
import { webCryptoDigest, type Digest } from "../data/canonical.ts";
import { IDLE, loadJson, type Fetch, type Resource } from "../data/load.ts";
import { alignedReplay, type ReplayMode } from "../data/align.ts";
import { SseParser } from "../data/sse.ts";
import type { AuditSampleFile, BenchFile, EvidenceFile, PerfFile, ScenarioFile } from "../data/types.ts";
import { Store } from "../store.ts";
import { PORT_KEY, applyEvent, initialLive, parseEvent, setApprovalStatus, validPort, type LiveState } from "./live.ts";

export const VIEWS = ["replay", "flow", "bench", "live", "audit"] as const;
export type ViewId = (typeof VIEWS)[number];
export type Theme = "light" | "dark";
export type Side = "left" | "right";

export interface DataFiles {
  scenarios: Resource<ScenarioFile>;
  bench: Resource<BenchFile>;
  perf: Resource<PerfFile>;
  evidence: Resource<EvidenceFile>;
  audit: Resource<AuditSampleFile>;
}
export type DataKey = keyof DataFiles;

const FILES: Record<DataKey, { url: string; schema: string }> = {
  scenarios: { url: "/data/scenarios.json", schema: "provgate.scenarios/1" },
  bench: { url: "/data/bench.json", schema: "provgate.bench/1" },
  perf: { url: "/data/perf.json", schema: "provgate.perf/1" },
  evidence: { url: "/data/evidence.json", schema: "provgate.evidence/1" },
  audit: { url: "/data/audit-sample.json", schema: "provgate.audit-sample/1" },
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

export interface AppState {
  view: ViewId;
  theme: Theme;
  data: DataFiles;
  /** Scenario selected in Replay and Flow; null means the file's opening entry. */
  scenarioId: string | null;
  step: number | null;
  playing: boolean;
  /** The defended side Replay shows: mode A where the scenario has a mode A run (ADR 0073). */
  replayMode: ReplayMode;
  flowSide: Side;
  audit: AuditState;
  live: LiveState;
}

export interface AppDeps {
  fetch: Fetch;
  digest?: Digest;
  storage?: Pick<Storage, "getItem" | "setItem" | "removeItem"> | null;
  /** Called with the new hash when the store changes the route. */
  writeHash?: (hash: string) => void;
  stepMs?: number;
}

export interface Route {
  view: ViewId;
  scenarioId: string | null;
}

export function parseHash(hash: string): Route {
  const [view = "", scenario] = hash.replace(/^#/, "").split("/");
  const known = (VIEWS as readonly string[]).includes(view) ? (view as ViewId) : "replay";
  return { view: known, scenarioId: scenario === undefined || scenario === "" ? null : decodeURIComponent(scenario) };
}

export function routeHash(view: ViewId, scenarioId: string | null): string {
  return (view === "replay" || view === "flow") && scenarioId !== null ? `#${view}/${encodeURIComponent(scenarioId)}` : `#${view}`;
}

export class AppStore extends Store<AppState> {
  private readonly deps: AppDeps;
  private timer: ReturnType<typeof setInterval> | null = null;
  private liveAbort: AbortController | null = null;
  private token = "";
  private auditRun = 0;

  constructor(deps: AppDeps, initial: { route: Route; theme: Theme }) {
    const port = deps.storage?.getItem(PORT_KEY) ?? null;
    super({
      view: initial.route.view,
      theme: initial.theme,
      data: { scenarios: IDLE, bench: IDLE, perf: IDLE, evidence: IDLE, audit: IDLE },
      scenarioId: initial.route.scenarioId,
      step: null,
      playing: false,
      replayMode: "A",
      flowSide: "right",
      audit: { tampered: false, checks: null },
      live: initialLive(port),
    });
    this.deps = deps;
  }

  /** Load the evidence strip (evidence.json, with bench.json for its run counts and perf.json for its latency) and the data the current view needs. */
  start(): void {
    void this.ensure("evidence");
    void this.ensure("bench");
    void this.ensure("perf");
    for (const key of VIEW_DATA[this.getSnapshot().view]) void this.ensure(key);
  }

  // ---- routing and theme ----------------------------------------------------

  /** Apply a route from the address bar. */
  applyRoute(route: Route): void {
    if (route.view !== this.getSnapshot().view) this.pause();
    const scenarioChanged = route.scenarioId !== null && route.scenarioId !== this.getSnapshot().scenarioId;
    this.update(scenarioChanged ? { view: route.view, scenarioId: route.scenarioId, step: null } : { view: route.view });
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
    this.update({ scenarioId: id, step: null });
    const { view } = this.getSnapshot();
    this.deps.writeHash?.(routeHash(view, id));
  }

  /** Number of timeline positions for the selected scenario. */
  stepCount(): number {
    const { data, scenarioId } = this.getSnapshot();
    const list = data.scenarios.data?.scenarios ?? [];
    const scenario = list.find((s) => s.id === scenarioId) ?? list[0];
    return scenario === undefined ? 0 : alignedReplay(scenario, this.getSnapshot().replayMode).length;
  }

  /** Show the defended side in mode A or mode B; the timeline goes to the end of the new alignment. */
  setReplayMode(replayMode: ReplayMode): void {
    this.pause();
    this.update({ replayMode, step: null });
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
    this.update({ audit: { tampered, checks: null } });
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
      this.setLive({ phase: "unconfigured", detail: "Enter a port between 1 and 65535 and a client token." });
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
    if (response.status === 401 || response.status === 403) {
      this.setLive({ phase: "unauthorized" });
      return;
    }
    if (!response.ok || response.body === null) {
      this.setLive({ phase: "unreachable", detail: `The gateway answered HTTP ${response.status}.` });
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
