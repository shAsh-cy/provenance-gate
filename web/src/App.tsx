// The app shell: one store, two interfaces. Each interface is its own chunk,
// so a reader downloads only the one on screen. The shell draws nothing itself
// except a line of text when an interface's code cannot be fetched.
import { createElement } from "react";
import { interfaceView } from "./shell/interfaces.ts";
import type { AppStore } from "./state/appStore.ts";
import { useStore } from "./store.ts";

export function App({ store }: { store: AppStore }) {
  const ui = useStore(store, (s) => s.ui);
  const view = interfaceView(ui);
  if (view === null) return <p className="shell-message">This page did not finish loading. Reload it to try again.</p>;
  return createElement(view, { store });
}
