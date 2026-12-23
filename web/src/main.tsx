import { arrived, pageKey, storage } from "./boot.ts";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./styles/shell.css";
import { App } from "./App.tsx";
import { loadInterface } from "./shell/interfaces.ts";
import { AppStore, initialUi, nextFrame, parseHash, publicSite } from "./state/appStore.ts";
import { followAddress, readAddress } from "./state/address.ts";
import { PAGE_KEY } from "./state/pageKey.ts";

const ui = initialUi(window.location.search, storage);
// Start the interface's code now, in parallel with its data.
const interfaceCode = loadInterface(ui);

const linked = readAddress(window.location.search);
const route = parseHash(window.location.hash);
const scenarioId = route.scenarioId ?? linked.scenarioId;
const system = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
const isPublic = publicSite(window.location.hostname);
const store = new AppStore(
  {
    fetch: (input, init) => window.fetch(input, init),
    storage,
    pageKey,
    publicSite: isPublic,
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
    route: { view: route.view, scenarioId },
    theme: linked.theme ?? system,
    ui,
    // A call belongs to the run that the same link names.
    ...(scenarioId === linked.scenarioId ? { step: linked.step, mode: linked.mode } : {}),
  },
);

const applyRoot = () => {
  const state = store.getSnapshot();
  document.documentElement.dataset.theme = state.theme;
  document.documentElement.dataset.ui = state.ui;
};
applyRoot();
store.subscribe(applyRoot);
followAddress(store, system);
const onRoute = () => {
  // A new link opened in this same tab changes only the fragment.
  if (pageKey.take(window.location, window.history)) {
    if (!isPublic) void store.consoleClient.newKey();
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
if (arrived && !isPublic) void store.consoleClient.newKey();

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
