// Shows placeholders with the size and position of the content while it
// loads, then hands over without moving anything. The placeholder stays
// hidden until 150 ms have passed, so a fast load never flashes it, and it
// never holds the content back.
import type { ReactNode } from "react";
import "./controls.css";

export interface SkeletonHandoffProps {
  loading: boolean;
  /** Placeholder lines. Give them the content's own layout classes. */
  skeleton: ReactNode;
  label: string;
  children: ReactNode;
}

export function SkeletonHandoff({ loading, skeleton, label, children }: SkeletonHandoffProps) {
  if (!loading) return <>{children}</>;
  return (
    <div className="pgx-skeleton" role="status" aria-busy="true" aria-label={label}>
      {skeleton}
    </div>
  );
}

/** One placeholder bar. */
export function Bar({ width, height = 14 }: { width: number | string; height?: number }) {
  return <span className="pgx-bar" style={{ width, height }} />;
}
