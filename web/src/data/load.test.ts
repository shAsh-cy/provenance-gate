import { afterEach, expect, test, vi } from "vitest";
import { loadJson } from "./load.ts";

afterEach(() => {
  vi.unstubAllEnvs();
});

test.each([
  ["/", "/data/perf.json"],
  ["/provenance-gate/", "/provenance-gate/data/perf.json"],
])("a site under %s reads its data from there", async (base, address) => {
  vi.stubEnv("BASE_URL", base);
  const asked: unknown[] = [];
  const found = await loadJson(
    (input) => {
      asked.push(input);
      return Promise.resolve(new Response('{"schema":"s/1"}', { headers: { "content-type": "application/json" } }));
    },
    "/data/perf.json",
    "s/1",
  );
  expect(asked).toEqual([address]);
  expect(found.status).toBe("ready");
});
