// A card or menu that grows out of the thing it explains. It opens below the
// trigger, above when there is no room, closes on Escape, a press outside or
// a scroll, and gives the focus back.
import { useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { createPortal } from "react-dom";
import "./controls.css";

export interface Placement {
  left: number;
  top: number;
  /** transform-origin, inside the card: the point it grows from. */
  originX: number;
  originY: number;
}

const GAP = 12;

/** Where a card of `width` by `height` goes for a trigger box in a window. A menu is `aligned`: it starts at its trigger's left edge. */
export function placeCard(trigger: DOMRect, width: number, height: number, view: { width: number; height: number }, aligned = false): Placement {
  const middle = trigger.left + Math.min(trigger.width / 2, 40);
  const left = Math.max(GAP, Math.min(view.width - width - GAP, aligned ? trigger.left : middle - width * 0.3));
  const above = trigger.bottom + height + GAP * 2 > view.height && trigger.top - height - GAP > 0;
  const top = above ? trigger.top - height - GAP : Math.max(GAP, Math.min(view.height - height - GAP, trigger.bottom + GAP));
  return { left, top, originX: middle - left, originY: above ? height + GAP : -GAP };
}

export interface OriginMenuProps {
  /** Accessible name of the card. */
  label: string;
  trigger: ReactNode;
  triggerClass?: string;
  triggerStyle?: CSSProperties;
  /** A dialog explains; a menu offers choices. */
  kind?: "dialog" | "menu";
  onFocusTrigger?: () => void;
  onBlurTrigger?: () => void;
  children: (close: () => void) => ReactNode;
}

const FOCUSABLE = "button:not(:disabled), a[href], input, summary";

export function OriginMenu({ label, trigger, triggerClass = "", triggerStyle, kind = "dialog", onFocusTrigger, onBlurTrigger, children }: OriginMenuProps) {
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const card = useRef<HTMLDivElement>(null);
  const id = useId();

  const close = () => {
    setOpen(false);
    button.current?.focus({ preventScroll: true });
  };

  useLayoutEffect(() => {
    const el = card.current;
    if (!open || el === null || button.current === null) return;
    const p = placeCard(button.current.getBoundingClientRect(), el.offsetWidth, el.offsetHeight, { width: window.innerWidth, height: window.innerHeight }, kind === "menu");
    el.style.left = `${p.left}px`;
    el.style.top = `${p.top}px`;
    el.style.transformOrigin = `${p.originX}px ${p.originY}px`;
    el.getBoundingClientRect();
    el.dataset.open = "";
    const target = el.querySelector<HTMLElement>('[aria-checked="true"]') ?? el.querySelector<HTMLElement>(FOCUSABLE) ?? el;
    target.focus({ preventScroll: true });
  }, [open, kind]);

  useEffect(() => {
    if (!open) return undefined;
    const events = new AbortController();
    const { signal } = events;
    const dismiss = () => {
      setOpen(false);
      button.current?.focus({ preventScroll: true });
    };
    document.addEventListener(
      "pointerdown",
      (e) => {
        if (e.target instanceof Node && card.current?.contains(e.target) !== true && button.current?.contains(e.target) !== true) setOpen(false);
      },
      { signal },
    );
    document.addEventListener(
      "keydown",
      (e) => {
        if (e.key === "Escape") dismiss();
      },
      { signal },
    );
    window.addEventListener(
      "scroll",
      () => {
        dismiss();
      },
      { signal, passive: true },
    );
    return () => {
      events.abort();
    };
  }, [open]);

  return (
    <>
      <button
        ref={button}
        type="button"
        className={triggerClass}
        style={triggerStyle}
        aria-haspopup={kind}
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        onFocus={onFocusTrigger}
        onBlur={() => {
          // Moving into the open card is not leaving.
          if (!open) onBlurTrigger?.();
        }}
        onClick={() => {
          setOpen(!open);
        }}
      >
        {trigger}
      </button>
      {open
        ? createPortal(
            // The role is `menu` or `dialog`, which the rule cannot read from a variable.
            // eslint-disable-next-line jsx-a11y/no-static-element-interactions
            <div
              ref={card}
              id={id}
              className="pgx-card"
              role={kind}
              aria-label={label}
              tabIndex={-1}
              onKeyDown={(e) => {
                if (kind !== "menu" || (e.key !== "ArrowDown" && e.key !== "ArrowUp")) return;
                e.preventDefault();
                const items = [...e.currentTarget.querySelectorAll<HTMLElement>(FOCUSABLE)];
                const at = items.findIndex((el) => el === document.activeElement);
                items[(at + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length]?.focus();
              }}
              onBlur={(e) => {
                // Tabbing past the end leaves the card, so it closes.
                if (!(e.relatedTarget instanceof Node) || e.currentTarget.contains(e.relatedTarget)) return;
                setOpen(false);
                onBlurTrigger?.();
              }}
            >
              {children(close)}
            </div>,
            document.body,
          )
        : null}
    </>
  );
}
