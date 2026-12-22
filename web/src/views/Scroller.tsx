// A box whose content can be wider than a phone. It scrolls sideways on its
// own, so the page never does, and it takes the focus so that the arrow keys
// can scroll it.
import type { ReactNode } from "react";

export function Scroller({ label, className = "table-wrap", children }: { label: string; className?: string; children: ReactNode }) {
  return (
    // A box that scrolls has to be reachable from the keyboard.
    // eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex
    <div className={className} role="group" aria-label={label} tabIndex={0}>
      {children}
    </div>
  );
}
