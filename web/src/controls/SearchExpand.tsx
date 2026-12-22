// Search that stays an icon until it is needed. It opens on a press or with
// "/", closes with Escape and clears itself when it closes.
import { useEffect, useRef, useState } from "react";
import "./controls.css";

export interface SearchExpandProps {
  label: string;
  placeholder: string;
  value: string;
  onChange: (value: string) => void;
  /** Open from the start, because the reader asked for the search before it was there. */
  asked?: boolean;
}

function typing(target: EventTarget | null): boolean {
  return target instanceof HTMLElement && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName));
}

/** The key that opens the search: "/" alone, and not while the reader writes in a field. */
export function asksForSearch(e: KeyboardEvent): boolean {
  return e.key === "/" && !e.ctrlKey && !e.metaKey && !e.altKey && !typing(e.target);
}

export function SearchExpand({ label, placeholder, value, onChange, asked = false }: SearchExpandProps) {
  const [open, setOpen] = useState(asked);
  const input = useRef<HTMLInputElement>(null);
  const button = useRef<HTMLButtonElement>(null);

  const expand = () => {
    setOpen(true);
    input.current?.focus();
  };
  const collapse = () => {
    setOpen(false);
    onChange("");
    button.current?.focus();
  };

  useEffect(() => {
    if (asked) input.current?.focus();
  }, [asked]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!asksForSearch(e)) return;
      e.preventDefault();
      setOpen(true);
      input.current?.focus();
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
    };
  }, []);

  return (
    <div className="pgx-search" data-open={open ? "" : undefined} role="search">
      <button ref={button} type="button" aria-label={open ? "Close the search" : label} aria-expanded={open} onClick={open ? collapse : expand}>
        <svg viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
          <circle cx="8.5" cy="8.5" r="6" />
          <path d="m13 13 5 5" />
        </svg>
      </button>
      <input
        ref={input}
        type="text"
        aria-label={label}
        placeholder={placeholder}
        value={value}
        tabIndex={open ? 0 : -1}
        onFocus={() => {
          setOpen(true);
        }}
        onChange={(e) => {
          onChange(e.target.value);
        }}
        onKeyDown={(e) => {
          if (e.key === "Escape") collapse();
        }}
      />
    </div>
  );
}
