// The Checkpoint interface: one page from the opening screen, where recorded
// calls fall through the gate, down to the evidence. It reads the same store
// as Minimal, so the scenario, the step and the theme carry over.
import { Bar, DarkSwitch, SkeletonHandoff, lazyPart } from "../controls/index.ts";
import { HeaderLinks } from "../shell/HeaderLinks.tsx";
import { InterfaceSwitch } from "../shell/InterfaceSwitch.tsx";
import { shownMode, type AppStore } from "../state/appStore.ts";
import { useStore } from "../store.ts";
import { Backdrop } from "./Backdrop.tsx";
import { Hero, heroView, namedByYou } from "./Hero.tsx";
import { Lamp } from "./Lamp.tsx";
import { Logo } from "./marks.tsx";
import { Missing } from "./Missing.tsx";
import { hiddenOrder, openingScenario } from "./model/calls.ts";
import { Outcome } from "./Outcome.tsx";
import { defendedSide } from "../data/align.ts";
import "./checkpoint.css";

const Rest = lazyPart(() => import("./Rest.tsx"));

function Header({ store }: { store: AppStore }) {
  const theme = useStore(store, (s) => s.theme);
  return (
    <header className="cp-header">
      <a className="cp-brand" href="#replay">
        <Logo />
        Provenance Gate
      </a>
      <p className="cp-what">It checks where each value came from before your AI agent can use it.</p>
      <HeaderLinks />
      <InterfaceSwitch store={store} />
      <DarkSwitch
        dark={theme === "dark"}
        onChange={(dark) => {
          store.setTheme(dark ? "dark" : "light");
        }}
      />
    </header>
  );
}

/** The opening screen's shape while the recorded runs load: the same blocks in the same places, so nothing jumps when they come. */
function HeroSkeleton() {
  return (
    <div className="cp-hero cp-hero--loading">
      <div className="cp-copy">
        <div className="cp-scenario">
          <Bar width={340} />
        </div>
        <div className="cp-headline">
          {["88%", "80%", "79%"].map((width) => (
            <Bar key={width} width={width} height={38} />
          ))}
        </div>
        <div className="cp-story">
          {["98%", "62%"].map((width) => (
            <Bar key={width} width={width} />
          ))}
        </div>
        <div className="cp-verdict">
          <Bar width={150} />
          <Bar width={150} />
        </div>
        <div className="cp-calls-wrap">
          <div className="cp-calls">
            {[60, 130].map((width) => (
              <div key={width} className="cp-call">
                <Bar width={14} />
                <span>
                  <Bar width={width} />
                  <Bar width={width + 70} />
                </span>
                <Bar width={76} height={18} />
              </div>
            ))}
          </div>
        </div>
        <div className="cp-act">
          <Bar width={207} height={42} />
        </div>
      </div>
      <div className="cp-stage" />
    </div>
  );
}

function Runs({ store }: { store: AppStore }) {
  const resource = useStore(store, (s) => s.data.scenarios);
  const perf = useStore(store, (s) => s.data.perf.data);
  const scenarioId = useStore(store, (s) => s.scenarioId);
  const step = useStore(store, (s) => s.step);
  const replayMode = useStore(store, (s) => s.replayMode);
  const modeChosen = useStore(store, (s) => s.modeChosen);
  const scenarios = resource.data?.scenarios ?? [];
  const scenario = scenarios.find((s) => s.id === scenarioId) ?? openingScenario(scenarios);
  const loading = resource.status === "idle" || resource.status === "loading";
  if (scenario === undefined) {
    return (
      <>
        <SkeletonHandoff loading={loading} skeleton={<HeroSkeleton />} label="Loading the recorded runs">
          <div className="cp-hero cp-hero--empty">
            <div className="cp-copy">
              <h1 className="cp-headline">
                <span>A gate for the</span>
                <span>calls your AI</span>
                <span>agent makes</span>
              </h1>
              <Missing what="The set of recorded runs" resource={resource.data === null ? resource : { ...resource, status: "missing" }} command="make bench-regen" onRetry={() => void store.reload("scenarios")} />
            </div>
          </div>
        </SkeletonHandoff>
        {/* The sections that come with the runs. Without their place, what follows would be on screen and then jump away. */}
        {loading ? <div className="cp-to-come" /> : null}
      </>
    );
  }
  const view = heroView(scenario, step, shownMode(scenario, { replayMode, modeChosen }));
  const { trace } = defendedSide(scenario, view.mode);
  return (
    <>
      <Hero store={store} scenarios={scenarios} scenario={scenario} view={view} perf={perf} />
      <Lamp key={`lamp-${scenario.id}-${view.mode}`} trace={trace} named={namedByYou(view.calls)} order={hiddenOrder(scenario, trace)} />
      <Outcome key={`outcome-${scenario.id}-${view.mode}`} scenario={scenario} mode={view.mode} />
    </>
  );
}

export default function CheckpointApp({ store }: { store: AppStore }) {
  return (
    <div className="cp">
      <Backdrop />
      <div className="cp-wrap">
        <Header store={store} />
        <main>
          <Runs store={store} />
          <Rest
            store={store}
            waiting={
              <p className="cp-rest" role="status">
                Loading the rest of the page.
              </p>
            }
          />
        </main>
        <footer className="cp-footer">
          <p>
            Provenance Gate sits between an AI agent and its tools and checks where the data in every call came from. The code and the raw results are in the{" "}
            <a href="https://github.com/shAsh-cy/provenance-gate">repository</a>.
          </p>
        </footer>
      </div>
    </div>
  );
}
