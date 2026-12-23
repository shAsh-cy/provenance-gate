// The Minimal interface: header with view tabs, the interface switch and the
// theme switch, the selected view and the evidence strip. Views other than
// Replay load on demand. The whole interface is one lazy chunk of the shell.
import "../styles/base.css";
import "../styles/app.css";
import { Logo } from "../checkpoint/marks.tsx";
import { Skeleton, Tabs } from "../components/index.ts";
import { DarkSwitch, lazyPart } from "../controls/index.ts";
import { VIEWS, type AppStore, type ViewId } from "../state/appStore.ts";
import { HeaderLinks } from "../shell/HeaderLinks.tsx";
import { InterfaceSwitch } from "../shell/InterfaceSwitch.tsx";
import { useStore } from "../store.ts";
import { EvidenceStrip } from "../views/EvidenceStrip.tsx";
import { ReplayView } from "../views/ReplayView.tsx";

const FlowView = lazyPart(() => import("../views/flow/FlowView.tsx"));
const BenchView = lazyPart(() => import("../views/bench/BenchView.tsx"));
const LiveView = lazyPart(() => import("../views/live/LiveView.tsx"));
const AuditView = lazyPart(() => import("../views/audit/AuditView.tsx"));

const LABELS: Record<ViewId, string> = { replay: "Replay", flow: "Flow", bench: "Benchmark", live: "Live", audit: "Audit" };
const TABS = VIEWS.map((id) => ({ id, label: LABELS[id] }));

const LOADING = (
  <div className="busy" role="status" aria-busy="true" aria-label="Loading view">
    <Skeleton lines={6} height={20} />
  </div>
);

function View({ view, store }: { view: ViewId; store: AppStore }) {
  switch (view) {
    case "replay":
      return <ReplayView store={store} />;
    case "flow":
      return <FlowView store={store} waiting={LOADING} />;
    case "bench":
      return <BenchView store={store} waiting={LOADING} />;
    case "live":
      return <LiveView store={store} waiting={LOADING} />;
    case "audit":
      return <AuditView store={store} waiting={LOADING} />;
  }
}

export default function MinimalApp({ store }: { store: AppStore }) {
  const view = useStore(store, (s) => s.view);
  const theme = useStore(store, (s) => s.theme);
  return (
    <div className="shell">
      <header className="topbar">
        <a className="brand" href="#replay">
          <Logo />
          <span className="brand__name">Provenance Gate</span>
        </a>
        <nav className="topbar__nav" aria-label="Views">
          <Tabs
            tabs={TABS}
            selected={view}
            label="Views"
            idPrefix="view"
            onSelect={(id) => {
              store.selectView(id);
            }}
          />
        </nav>
        <p className="head-what">It checks where each value came from before your AI agent can use it.</p>
        <HeaderLinks />
        <InterfaceSwitch store={store} />
        <DarkSwitch
          dark={theme === "dark"}
          onChange={(dark) => {
            store.setTheme(dark ? "dark" : "light");
          }}
        />
      </header>
      <main className="views">
        {VIEWS.map((id) => (
          <div
            key={id}
            id={`view-panel-${id}`}
            role="tabpanel"
            aria-labelledby={`view-${id}`}
            className={`view view--${id}`}
            hidden={id !== view}
          >
            {id === view ? <View view={id} store={store} /> : null}
          </div>
        ))}
      </main>
      <EvidenceStrip store={store} />
    </div>
  );
}
