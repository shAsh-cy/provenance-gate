import type { ReactNode } from "react";
import { IconAlert, IconBlock } from "./icons.tsx";

export function EmptyState({ title, body, action }: { title: string; body?: ReactNode; action?: ReactNode }) {
  return (
    <div className="state" role="status">
      <IconBlock className="icon state__icon" />
      <p className="state__title">{title}</p>
      {body === undefined ? null : <div className="state__body">{body}</div>}
      {action}
    </div>
  );
}

export function ErrorState({ title, body, action }: { title: string; body?: ReactNode; action?: ReactNode }) {
  return (
    <div className="state state--error" role="alert">
      <IconAlert className="icon state__icon" />
      <p className="state__title">{title}</p>
      {body === undefined ? null : <div className="state__body">{body}</div>}
      {action}
    </div>
  );
}

/** Placeholder blocks while data loads. Hidden from assistive technology; the region carries aria-busy. */
export function Skeleton({ lines = 3, width = "100%", height = 14 }: { lines?: number; width?: string; height?: number }) {
  return (
    <div aria-hidden="true">
      {Array.from({ length: lines }, (_, i) => (
        <span key={i} className="skeleton" style={{ width: i === lines - 1 && lines > 1 ? "60%" : width, height }} />
      ))}
    </div>
  );
}
