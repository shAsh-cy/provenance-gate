import { useId, useState, type ReactNode } from "react";
import { IconChevron } from "./icons.tsx";

export interface PanelProps {
  title: string;
  children: ReactNode;
  actions?: ReactNode;
  collapsible?: boolean;
  defaultOpen?: boolean;
  className?: string;
}

/** A surface with a heading. Collapsible panels start closed unless defaultOpen. */
export function Panel({ title, children, actions, collapsible = false, defaultOpen = true, className }: PanelProps) {
  const [open, setOpen] = useState(collapsible ? defaultOpen : true);
  const bodyId = useId();
  return (
    <section className={`panel ${className ?? ""}`} aria-label={title}>
      <header className={`panel__header ${open ? "" : "panel__header--collapsed"}`}>
        {collapsible ? (
          <button
            type="button"
            className="panel__toggle"
            aria-expanded={open}
            aria-controls={bodyId}
            onClick={() => {
              setOpen(!open);
            }}
          >
            <IconChevron className="icon panel__chevron" />
            {title}
          </button>
        ) : (
          <h2 className="panel__title">{title}</h2>
        )}
        {actions}
      </header>
      {open ? (
        <div id={bodyId} className="panel__body">
          {children}
        </div>
      ) : null}
    </section>
  );
}
