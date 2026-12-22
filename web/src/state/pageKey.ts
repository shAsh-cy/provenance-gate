// The page key of provgate-console (ADR 0078). The console opens the page at
// `/#key=...`; a fragment never reaches a server. The key leaves the address
// bar at once and goes nowhere but the X-Provgate-Key header. Any page can
// open such an address, so a key is stored only after the console accepted it:
// a made-up one never replaces a good one. Nothing here puts a key in an error
// or a log.

export const PAGE_KEY = "provgate-console.key";
const SHAPE = /^[\w-]{16,256}$/;

type KeyStorage = Pick<Storage, "getItem" | "setItem"> | null;

/** What the console client needs to know about keys. */
export interface Keys {
  /** The key to send now. Read anew for every request: a login in another tab replaces it. */
  current: () => string | null;
  /** The keys worth trying for a session, one from the address at the start. */
  candidates: () => string[];
  /** The console took this key: keep it for a reload and for other tabs. */
  accept: (key: string) => void;
  /** The console refused this key. */
  refuse: (key: string) => void;
}

const usable = (key: string | null): key is string => key !== null && SHAPE.test(key);

export class PageKey implements Keys {
  private readonly storage: KeyStorage;
  /** From the address, not judged yet. */
  private arrived: string | null = null;
  /** An accepted key, held only where the browser stores nothing. */
  private unstored: string | null = null;

  constructor(storage: KeyStorage) {
    this.storage = storage;
  }

  /** Take a key out of the address bar and hold it until the console has judged it. True when there was a usable one. */
  take(location: Pick<Location, "hash" | "pathname" | "search">, history: Pick<History, "replaceState">): boolean {
    const found = /^#key=([^&]*)/.exec(location.hash)?.[1];
    if (found === undefined) return false;
    history.replaceState(null, "", `${location.pathname}${location.search}`);
    if (!SHAPE.test(found)) return false;
    this.arrived = found;
    return true;
  }

  current(): string | null {
    let stored: string | null = null;
    try {
      stored = this.storage?.getItem(PAGE_KEY) ?? null;
    } catch {
      // Storage may be off; then the key held here is the only one.
    }
    return usable(stored) ? stored : this.unstored;
  }

  candidates(): string[] {
    return [...new Set([this.arrived, this.current()])].filter(usable);
  }

  accept(key: string): void {
    // A key that came from storage is not written back: another tab may have stored a newer one meanwhile.
    if (key !== this.arrived) return;
    this.arrived = null;
    this.unstored = null;
    try {
      if (this.storage === null) throw new Error("no storage");
      this.storage.setItem(PAGE_KEY, key);
    } catch {
      this.unstored = key;
    }
  }

  refuse(key: string): void {
    if (this.arrived === key) this.arrived = null;
  }
}
