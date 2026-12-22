import { expect, test, vi } from "vitest";
import { memoryStorage } from "../testing.ts";
import { PAGE_KEY, PageKey } from "./pageKey.ts";

const KEY = "abcDEF0123456789_-";
const at = (hash: string) => ({ hash, pathname: "/", search: "?view=minimal" });

const history = () => ({ replaceState: vi.fn() });

test("the key leaves the address at once and is stored only when the console has accepted it", () => {
  const storage = memoryStorage();
  const bar = history();
  const key = new PageKey(storage);
  expect(key.take(at("#live"), bar)).toBe(false);
  expect(bar.replaceState).not.toHaveBeenCalled();
  expect(key.take(at(`#key=${KEY}`), bar)).toBe(true);
  expect(bar.replaceState).toHaveBeenCalledWith(null, "", "/?view=minimal");
  expect(storage.map.has(PAGE_KEY)).toBe(false);
  expect(key.candidates()).toEqual([KEY]);
  key.accept(KEY);
  expect(storage.map.get(PAGE_KEY)).toBe(KEY);
  expect(PAGE_KEY).toContain("provgate-console");
  expect(new PageKey(storage).candidates()).toEqual([KEY]);
  // Another tab signs in again: this one follows, and never writes its old key back.
  storage.setItem(PAGE_KEY, "newer-key-0123456789");
  expect(key.current()).toBe("newer-key-0123456789");
  key.accept(KEY);
  expect(key.current()).toBe("newer-key-0123456789");
});

test("a made-up key does not replace the stored one, and is forgotten once refused", () => {
  const storage = memoryStorage({ [PAGE_KEY]: KEY });
  const key = new PageKey(storage);
  key.take(at("#key=made-up-key-0123456789"), history());
  expect(key.candidates()).toEqual(["made-up-key-0123456789", KEY]);
  key.refuse("made-up-key-0123456789");
  expect(key.candidates()).toEqual([KEY]);
  expect(storage.map.get(PAGE_KEY)).toBe(KEY);
});

test("a malformed key is removed from the address and never used", () => {
  const storage = memoryStorage({ [PAGE_KEY]: "bad key\n" });
  const bar = history();
  const key = new PageKey(storage);
  expect(key.take(at("#key=<b>"), bar)).toBe(false);
  expect(bar.replaceState).toHaveBeenCalledTimes(1);
  expect(key.candidates()).toEqual([]);
});

test("without storage the key works until the page closes", () => {
  const broken = {
    getItem: () => {
      throw new Error("off");
    },
    setItem: () => {
      throw new Error("off");
    },
  };
  for (const storage of [null, broken]) {
    const key = new PageKey(storage);
    expect(key.candidates()).toEqual([]);
    key.take(at(`#key=${KEY}`), history());
    key.accept(KEY);
    expect([key.current(), ...key.candidates()]).toEqual([KEY, KEY]);
  }
});
