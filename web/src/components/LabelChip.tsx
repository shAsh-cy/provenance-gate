import type { Label } from "../data/types.ts";
import { IconCheck, IconGlobe, IconLock, IconUser, IconWarn } from "./icons.tsx";
import { Tooltip } from "./Tooltip.tsx";

const INTEGRITY_TEXT = {
  trusted_user: "User input",
  trusted_tool: "Trusted tool",
  untrusted: "Untrusted",
} as const;

const CONF_TEXT = { public: "public", user: "private", secret: "secret" } as const;

export function readersText(label: Label): string {
  return label.readers === null ? "Readers: anyone" : `Readers: ${label.readers.length === 0 ? "none named, so no recipient may receive it" : label.readers.join(", ")}`;
}

/**
 * A label shown by colour, by an icon and by text (never colour alone).
 * Untrusted also gets a striped, dashed pattern. Readers show on hover and focus.
 */
export function LabelChip({ label, compact = false }: { label: Label; compact?: boolean }) {
  const Icon = label.integrity === "trusted_user" ? IconUser : label.integrity === "trusted_tool" ? IconCheck : IconWarn;
  const ConfIcon = label.confidentiality === "public" ? IconGlobe : IconLock;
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
          <Icon />
          {compact ? null : <span>{text}</span>}
          <span className="chip__conf">
            <ConfIcon />
            <span>{conf}</span>
          </span>
        </button>
      )}
    </Tooltip>
  );
}
