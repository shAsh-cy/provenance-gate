// Small marks: the origin shapes (circle, square, triangle, and an open diamond where none was recorded), the verdict
// marks and the logo. Shape carries the meaning; colour repeats it.
import type { Origin } from "./model/words.ts";

const SHAPES: Record<Origin, string> = {
  user: "M2 9a7 7 0 1 0 14 0a7 7 0 1 0-14 0z",
  tool: "M2.5 2.5h13v13h-13z",
  untrusted: "M9 1.5 17 16H1z",
  unknown: "M9 1 17 9 9 17 1 9zM9 4.5 4.5 9 9 13.5 13.5 9z",
};

export function OriginMark({ origin }: { origin: Origin }) {
  return (
    <svg className={`cp-mark cp-ink-${origin}`} viewBox="0 0 18 18" aria-hidden="true">
      <path d={SHAPES[origin]} fill="currentColor" fillRule="evenodd" />
    </svg>
  );
}

const SIGNS = { good: "m3 9.5 4 4 8-9", bad: "m4 4 10 10M14 4 4 14", open: "M9 3.5v7M9 14v.5" };

export function Sign({ kind }: { kind: keyof typeof SIGNS }) {
  return (
    <svg className="cp-mark" viewBox="0 0 18 18" aria-hidden="true">
      <path d={SIGNS[kind]} fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export function Logo() {
  return (
    <svg className="cp-logo" viewBox="0 0 26 26" aria-hidden="true">
      <defs>
        <linearGradient id="cp-logo-ink" x1="0" x2="1">
          <stop stopColor="var(--pg-grad-1)" />
          <stop offset=".5" stopColor="var(--pg-grad-2)" />
          <stop offset="1" stopColor="var(--pg-grad-3)" />
        </linearGradient>
      </defs>
      <path d="M2 8 13 2l11 6-11 6zM2 13l11 6 11-6M2 18l11 6 11-6" fill="none" stroke="url(#cp-logo-ink)" strokeWidth="2.4" strokeLinejoin="round" />
    </svg>
  );
}
