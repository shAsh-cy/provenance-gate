import type { KeyboardEvent } from "react";
import { useGlide } from "../controls/index.ts";

export interface TabItem<T extends string> {
  id: T;
  label: string;
}

export interface TabsProps<T extends string> {
  tabs: readonly TabItem<T>[];
  selected: T;
  onSelect: (id: T) => void;
  label: string;
  idPrefix?: string;
}

/** One marker glides to the chosen tab. WAI-ARIA tabs with roving focus: arrow keys, Home and End move selection. */
export function Tabs<T extends string>({ tabs, selected, onSelect, label, idPrefix = "tab" }: TabsProps<T>) {
  const list = useGlide<HTMLDivElement>(selected);
  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    const index = tabs.findIndex((t) => t.id === selected);
    const last = tabs.length - 1;
    const next =
      event.key === "ArrowRight" ? (index === last ? 0 : index + 1)
      : event.key === "ArrowLeft" ? (index === 0 ? last : index - 1)
      : event.key === "Home" ? 0
      : event.key === "End" ? last
      : -1;
    const tab = tabs[next];
    if (tab === undefined) return;
    event.preventDefault();
    onSelect(tab.id);
    const el = event.currentTarget.parentElement?.querySelector<HTMLButtonElement>(`#${idPrefix}-${tab.id}`);
    el?.focus();
  };
  return (
    <div role="tablist" aria-label={label} className="tabs" ref={list}>
      <span className="tabs__mark" data-pill="" role="presentation" />
      {tabs.map((tab) => (
        <button
          key={tab.id}
          id={`${idPrefix}-${tab.id}`}
          type="button"
          role="tab"
          data-glide={tab.id}
          aria-selected={tab.id === selected}
          aria-controls={`${idPrefix}-panel-${tab.id}`}
          tabIndex={tab.id === selected ? 0 : -1}
          className="tabs__tab"
          onKeyDown={onKeyDown}
          onClick={() => {
            onSelect(tab.id);
          }}
        >
          {tab.label}
        </button>
      ))}
    </div>
  );
}
