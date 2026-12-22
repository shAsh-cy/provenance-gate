// The two interfaces and how to load them. Each is its own chunk. The code is
// loaded before the store changes interface, so the shell never has to draw a
// half-loaded one.
import type { ComponentType } from "react";
import type { AppStore, Ui } from "../state/appStore.ts";

export type InterfaceView = ComponentType<{ store: AppStore }>;

export const UI_LABELS: Record<Ui, string> = { checkpoint: "Checkpoint", minimal: "Minimal" };

const LOADERS: Record<Ui, () => Promise<{ default: InterfaceView }>> = {
  checkpoint: () => import("../checkpoint/CheckpointApp.tsx"),
  minimal: () => import("../minimal/MinimalApp.tsx"),
};

const loaded = new Map<Ui, InterfaceView>();

/** Download an interface. Calling it again costs nothing. */
export async function loadInterface(ui: Ui): Promise<void> {
  if (!loaded.has(ui)) loaded.set(ui, (await LOADERS[ui]()).default);
}

/** The interface's component, or null while its code has not arrived. */
export function interfaceView(ui: Ui): InterfaceView | null {
  return loaded.get(ui) ?? null;
}
