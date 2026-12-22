import { arrived, pageKey, storage } from "./boot.ts";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./styles/shell.css";
import { App } from "./App.tsx";
import { loadInterface } from "./shell/interfaces.ts";
import { AppStore, initialUi, nextFrame, parseHash } from "./state/appStore.ts";
import { PAGE_KEY } from "./state/pageKey.ts";

const ui = initialUi(window.location.search, storage);
// Start the interface's code now, in parallel with its data.
const interfaceCode = loadInterface(ui);

const store = new AppStore(
  {
    fetch: (input, init) => window.fetch(input, init),
    storage,
    pageKey,
    breathe: nextFrame,
    writeHash: (hash) => {
      if (window.location.hash !== hash) window.history.pushState(null, "", hash);
    },
    writeUi: (next) => {
      const url = new URL(window.location.href);
      url.searchParams.set("view", next);
      window.history.replaceState(null, "", url);
    },
  },
  {
    route: parseHash(window.location.hash),
    theme: window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light",
    ui,
  },
);

const applyRoot = () => {
  const state = store.getSnapshot();
  document.documentElement.dataset.theme = state.theme;
  document.documentElement.dataset.ui = state.ui;
};
applyRoot();
store.subscribe(applyRoot);
const onRoute = () => {
  // A new link opened in this same tab changes only the fragment.
  if (pageKey.take(window.location, window.history)) {
    void store.consoleClient.newKey();
    return;
  }
  store.applyRoute(parseHash(window.location.hash));
};
window.addEventListener("hashchange", onRoute);
window.addEventListener("popstate", onRoute);
// Sent only for changes made by other tabs. `key` is null when all of storage was cleared.
window.addEventListener("storage", (event) => {
  if (event.key === PAGE_KEY || event.key === null) void store.consoleClient.keyStored();
});
store.start();
if (arrived) void store.consoleClient.newKey();

const root = document.getElementById("root");
if (root === null) throw new Error("missing #root element");
const render = () => {
  createRoot(root).render(
    <StrictMode>
      <App store={store} />
    </StrictMode>,
  );
};
interfaceCode.then(render, render);
