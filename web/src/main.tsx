import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./styles/base.css";
import "./styles/app.css";
import { App } from "./App.tsx";
import { AppStore, parseHash } from "./state/appStore.ts";

function safeStorage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

const store = new AppStore(
  {
    fetch: (input, init) => window.fetch(input, init),
    storage: safeStorage(),
    writeHash: (hash) => {
      if (window.location.hash !== hash) window.history.pushState(null, "", hash);
    },
  },
  {
    route: parseHash(window.location.hash),
    theme: window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light",
  },
);

const applyTheme = () => {
  document.documentElement.dataset.theme = store.getSnapshot().theme;
};
applyTheme();
store.subscribe(applyTheme);
const onRoute = () => {
  store.applyRoute(parseHash(window.location.hash));
};
window.addEventListener("hashchange", onRoute);
window.addEventListener("popstate", onRoute);
store.start();

const root = document.getElementById("root");
if (root === null) throw new Error("missing #root element");
createRoot(root).render(
  <StrictMode>
    <App store={store} />
  </StrictMode>,
);
