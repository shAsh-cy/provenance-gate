import type { ReactNode } from "react";

export function StatTile({ label, value, detail }: { label: string; value: ReactNode; detail?: ReactNode }) {
  return (
    <div className="stat">
      <span className="stat__label">{label}</span>
      <span className="stat__value">{value}</span>
      {detail === undefined ? null : <span className="stat__detail">{detail}</span>}
    </div>
  );
}
