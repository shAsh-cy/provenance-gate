// Shows one of two alternatives in the space of the larger one, so that
// switching between them never moves what stands around them.
import type { ReactNode } from "react";

export function Reserve<T extends string>({ shown, of }: { shown: T; of: Partial<Record<T, ReactNode>> }) {
  return (
    <div className="reserve">
      {(Object.entries(of) as [T, ReactNode][]).map(([id, node]) => (
        <div key={id} aria-hidden={id !== shown} inert={id !== shown} data-shown={id === shown ? "" : undefined}>
          {node}
        </div>
      ))}
    </div>
  );
}
