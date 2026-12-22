// Runs before every other module of the app: main.tsx imports it at the top.
// It takes the console's page key out of the address bar, so no later code,
// history entry or error can carry it.
import { PageKey } from "./state/pageKey.ts";

function safeStorage(): Storage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

export const storage = safeStorage();
export const pageKey = new PageKey(storage);
/** Whether this page was opened through the console's link. */
export const arrived = pageKey.take(window.location, window.history);
