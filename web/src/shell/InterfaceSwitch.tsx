// The header control that changes interface. It waits for the other
// interface's code, then swaps inside a view transition where the browser has
// one. Without it, or with reduced motion, the swap is plain.
import { flushSync } from "react-dom";
import { PillGlide } from "../controls/PillGlide.tsx";
import { reducedMotion } from "../motion/index.ts";
import { UIS, type AppStore, type Ui } from "../state/appStore.ts";
import { useStore } from "../store.ts";
import { UI_LABELS, loadInterface } from "./interfaces.ts";

const OPTIONS = UIS.map((id) => ({ id, label: UI_LABELS[id] }));

export async function switchInterface(store: AppStore, ui: Ui): Promise<void> {
  if (store.getSnapshot().ui === ui) return;
  await loadInterface(ui);
  const swap = () => {
    flushSync(() => {
      store.setUi(ui);
    });
    window.scrollTo(0, 0);
  };
  if (typeof document.startViewTransition !== "function" || reducedMotion()) {
    swap();
    return;
  }
  await document.startViewTransition(swap).updateCallbackDone;
}

export function InterfaceSwitch({ store }: { store: AppStore }) {
  const ui = useStore(store, (s) => s.ui);
  return (
    <PillGlide
      options={OPTIONS}
      selected={ui}
      label="Interface"
      onSelect={(id) => {
        void switchInterface(store, id);
      }}
    />
  );
}
