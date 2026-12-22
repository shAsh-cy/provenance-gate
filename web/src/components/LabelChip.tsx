import type { Label } from "../data/types.ts";
import { OriginMark } from "../checkpoint/marks.tsx";
import { originOf } from "../state/approvals.ts";
import { Tooltip } from "./Tooltip.tsx";

const INTEGRITY_TEXT = {
  trusted_user: "From you",
  trusted_tool: "Trusted tool",
  untrusted: "Untrusted",
} as const;

const CONF_TEXT = { public: "public", user: "private", secret: "secret" } as const;

export function readersText(label: Label): string {
  return label.readers === null ? "Readers: anyone" : `Readers: ${label.readers.length === 0 ? "none named, so no recipient may receive it" : label.readers.join(", ")}`;
}

/**
 * A label shown by its shape, its colour and words. Compact leaves out who
 * may read the value; readers show on hover and focus.
 */
export function LabelChip({ label, compact = false }: { label: Label; compact?: boolean }) {
  const text = INTEGRITY_TEXT[label.integrity];
  const conf = CONF_TEXT[label.confidentiality];
  return (
    <Tooltip content={readersText(label)}>
      {(describedBy) => (
        <button
          type="button"
          className={`chip chip--${label.integrity}`}
          aria-describedby={describedBy}
          aria-label={`${text}, ${conf}`}
        >
          <OriginMark origin={originOf(label.integrity)} />
          <span>{text}</span>
          {compact ? null : <span className="chip__conf">{conf}</span>}
        </button>
      )}
    </Tooltip>
  );
}
