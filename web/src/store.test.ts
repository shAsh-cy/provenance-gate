import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Store, useStore } from "./store.ts";

describe("Store", () => {
  it("notifies only on change and unsubscribes", () => {
    const store = new Store({ a: 1, b: "x" });
    const listener = vi.fn();
    const off = store.subscribe(listener);
    store.update({ a: 1 });
    expect(listener).not.toHaveBeenCalled();
    store.update({ a: 2 });
    expect(listener).toHaveBeenCalledTimes(1);
    off();
    store.update({ a: 3 });
    expect(listener).toHaveBeenCalledTimes(1);
    expect(store.getSnapshot()).toEqual({ a: 3, b: "x" });
  });

  it("useStore reads a slice and re-renders on update", () => {
    const store = new Store({ count: 0 });
    const { result } = renderHook(() => useStore(store, (s) => s.count));
    expect(result.current).toBe(0);
    act(() => {
      store.update({ count: 5 });
    });
    expect(result.current).toBe(5);
  });
});
