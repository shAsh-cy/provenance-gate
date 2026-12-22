// Everything below the recorded run: the live gate, the log and the measured
// numbers. The opening screen does not need it, so it is a file of its own
// that loads after that screen.
import { useEffect } from "react";
import type { AppStore } from "../state/appStore.ts";
import { useStore } from "../store.ts";
import { Evidence } from "./Evidence.tsx";
import { Live } from "./Live.tsx";
import { Log } from "./Log.tsx";

export default function Rest({ store }: { store: AppStore }) {
  const runs = useStore(store, (s) => s.data.scenarios.status);
  const settled = runs !== "idle" && runs !== "loading";
  // The browser looks for the place that an address names before this part is there. The runs above it have their height once they are loaded.
  useEffect(() => {
    if (settled && window.location.hash.startsWith("#cp-") && window.scrollY < 80) document.getElementById(window.location.hash.slice(1))?.scrollIntoView();
  }, [settled]);
  return (
    <>
      <Live store={store} />
      <Log store={store} />
      <Evidence store={store} />
    </>
  );
}
