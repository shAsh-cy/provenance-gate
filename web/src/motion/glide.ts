// The pill glide: one marker element that moves from the item that was
// selected to the one that is, so the eye sees which took over from which.
// Movement is a CSS transition on transform; this module only measures.

export interface Box {
  left: number;
  top: number;
  width: number;
  height: number;
}

export function boxOf(el: HTMLElement): Box {
  return { left: el.offsetLeft, top: el.offsetTop, width: el.offsetWidth, height: el.offsetHeight };
}

/** Put `pill` over `box`. The opening placement does not animate. */
export function placePill(pill: HTMLElement, box: Box): void {
  pill.style.width = `${box.width}px`;
  pill.style.height = `${box.height}px`;
  pill.style.transform = `translate(${box.left}px, ${box.top}px)`;
  if (pill.dataset.ready === undefined) {
    // Read layout once so the starting position is applied before transitions turn on.
    pill.getBoundingClientRect();
    pill.dataset.ready = "";
  }
}

/**
 * Keep the `[data-pill]` inside `container` over its `[data-glide="selected"]`
 * item, also when the layout changes. Returns a function that stops watching.
 */
export function followSelected(container: HTMLElement, selected: string): () => void {
  const pill = container.querySelector<HTMLElement>("[data-pill]");
  const place = () => {
    const item = [...container.querySelectorAll<HTMLElement>("[data-glide]")].find((el) => el.dataset.glide === selected);
    if (pill === null) return;
    pill.hidden = item === undefined;
    if (item !== undefined) placePill(pill, boxOf(item));
  };
  place();
  if (typeof ResizeObserver === "undefined") return () => undefined;
  const observer = new ResizeObserver(place);
  observer.observe(container);
  return () => {
    observer.disconnect();
  };
}
