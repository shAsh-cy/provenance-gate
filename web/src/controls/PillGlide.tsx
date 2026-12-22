// A row of choices where one marker glides to the chosen one. For the
// interface switch and other short sets of alternatives.
import { useLayoutEffect, useRef } from "react";
import { followSelected } from "../motion/index.ts";
import "./controls.css";

export interface PillOption<T extends string> {
  id: T;
  label: string;
}

export interface PillGlideProps<T extends string> {
  options: readonly PillOption<T>[];
  selected: T;
  label: string;
  onSelect: (id: T) => void;
}

/** Keep the marker inside the returned ref's element over the `[data-glide]` item named `selected`. `order` changes when the items change places. */
export function useGlide<E extends HTMLElement>(selected: string, order = "") {
  const ref = useRef<E>(null);
  // Measuring the laid out items is the one thing only an effect can do here.
  useLayoutEffect(() => (ref.current === null ? undefined : followSelected(ref.current, selected)), [selected, order]);
  return ref;
}

export function PillGlide<T extends string>({ options, selected, label, onSelect }: PillGlideProps<T>) {
  const ref = useGlide<HTMLDivElement>(selected);
  return (
    <div className="pgx-glide" role="group" aria-label={label} ref={ref}>
      <span className="pgx-pill" data-pill="" aria-hidden="true" />
      {options.map((o) => (
        <button
          key={o.id}
          type="button"
          data-glide={o.id}
          aria-pressed={o.id === selected}
          onClick={() => {
            onSelect(o.id);
          }}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}
