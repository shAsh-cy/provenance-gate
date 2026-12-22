// The Minimal interface: header with view tabs, the interface switch and the
// theme switch, the selected view and the evidence strip. Views other than
// Replay load on demand. The whole interface is one lazy chunk of the shell.
import { lazy, Suspense } from "react";
import "../styles/base.css";
import "../styles/app.css";
import { Skeleton, Tabs, Toggle } from "../components/index.ts";
import { IconShield } from "../components/icons.tsx";
import { VIEWS, type AppStore, type ViewId } from "../state/appStore.ts";
import { InterfaceSwitch } from "../shell/InterfaceSwitch.tsx";
import { useStore } from "../store.ts";
import { EvidenceStrip } from "../views/EvidenceStrip.tsx";
import { ReplayView } from "../views/ReplayView.tsx";

const FlowView = lazy(() => import("../views/flow/FlowView.tsx"));
const BenchView = lazy(() => import("../views/bench/BenchView.tsx"));
const LiveView = lazy(() => import("../views/live/LiveView.tsx"));
const AuditView = lazy(() => import("../views/audit/AuditView.tsx"));

const LABELS: Record<ViewId, string> = { replay: "Replay", flow: "Flow", bench: "Benchmark", live: "Live", audit: "Audit" };
const TABS = VIEWS.map((id) => ({ id, label: LABELS[id] }));

function View({ view, store }: { view: ViewId; store: AppStore }) {
  switch (view) {
    case "replay":
      return <ReplayView store={store} />;
    case "flow":
      return <FlowView store={store} />;
    case "bench":
      return <BenchView store={store} />;
    case "live":
      return <LiveView store={store} />;
    case "audit":
      return <AuditView store={store} />;
  }
}

export default function MinimalApp({ store }: { store: AppStore }) {
  const view = useStore(store, (s) => s.view);
  const theme = useStore(store, (s) => s.theme);
  return (
    <div className="shell">
      <header className="topbar">
        <a className="brand" href="#replay">
          <IconShield className="icon brand__icon" />
          <span className="brand__name">Provenance Gate</span>
          <span className="brand__tagline">Information-flow control for MCP tool calls</span>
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
        <InterfaceSwitch store={store} />
        <Toggle
          checked={theme === "dark"}
          label="Dark theme"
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
            {id === view ? (
              <Suspense
                fallback={
                  <div className="busy" aria-busy="true" aria-label="Loading view">
                    <Skeleton lines={6} height={20} />
                  </div>
                }
              >
                <View view={id} store={store} />
              </Suspense>
            ) : null}
          </div>
        ))}
      </main>
      <EvidenceStrip store={store} />
    </div>
  );
}
