// The reader's motion setting. Every moving part asks here, so the still
// version is chosen in one place.

const QUERY = "(prefers-reduced-motion: reduce)";

export function reducedMotion(): boolean {
  return typeof window.matchMedia === "function" && window.matchMedia(QUERY).matches;
}

/** Call `listener` when the setting changes; returns a function that stops. */
export function onReducedMotion(listener: () => void): () => void {
  if (typeof window.matchMedia !== "function") return () => undefined;
  const media = window.matchMedia(QUERY);
  media.addEventListener("change", listener);
  return () => {
    media.removeEventListener("change", listener);
  };
}
