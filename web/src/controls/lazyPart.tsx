// A part of the page that is fetched when it is needed. The program that serves
// the page can be gone by then, so a part that does not come says so in its own
// place and can be asked for again. The rest of the page stays as it is.
import { Component, Suspense, lazy, useState, type ComponentType, type LazyExoticComponent, type ReactNode } from "react";

type Load<P> = () => Promise<{ default: ComponentType<P> }>;

/** Where the part would be, when its code did not come or when it broke while it was drawn. */
class Boundary extends Component<{ children: ReactNode; instead: ReactNode }, { failed: boolean }> {
  override state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  override render() {
    return this.state.failed ? this.props.instead : this.props.children;
  }
}

function Failed({ again }: { again: () => Promise<boolean> }) {
  const [trying, setTrying] = useState(false);
  const [tries, setTries] = useState(1);
  return (
    <div className="pgx-part" role="alert">
      <p>{`This part of the page did not load${tries === 1 ? "" : ", also not this time"}. The program that serves the page may have stopped.`}</p>
      {/* The button stays where it is while it works, so the keyboard keeps its place. */}
      <button
        type="button"
        className="pgx-button"
        aria-disabled={trying}
        onClick={() => {
          if (trying) return;
          setTrying(true);
          void again().then((came) => {
            if (came) return;
            setTrying(false);
            setTries(tries + 1);
          });
        }}
      >
        {trying ? "Loading it again" : "Try again"}
      </button>
    </div>
  );
}

/**
 * A component whose code is loaded when it is drawn. `waiting` stands in its
 * place until then. "Try again" fetches the code anew and draws the part only
 * when it has come.
 */
export function lazyPart<P extends object>(load: Load<P>): ComponentType<P & { waiting?: ReactNode }> {
  // One for all places that show the part, so that a part that was loaded once is there at once.
  let latest: LazyExoticComponent<ComponentType<P>> = lazy(load);
  return function LazyPart({ waiting = null, ...rest }: P & { waiting?: ReactNode }) {
    const [{ Part, turn }, setPart] = useState({ Part: latest, turn: 0 });
    const again = async () => {
      try {
        const loaded = await load();
        latest = lazy(() => Promise.resolve(loaded));
        setPart({ Part: latest, turn: turn + 1 });
        return true;
      } catch {
        return false;
      }
    };
    return (
      <Boundary key={turn} instead={<Failed again={again} />}>
        <Suspense fallback={waiting}>
          <Part {...(rest as unknown as P)} />
        </Suspense>
      </Boundary>
    );
  };
}
