// Runtime loading of the generated data files under /data. A file that is not
// there (404, or the host's HTML fallback) is "missing", which views show as
// "no data yet"; anything else that goes wrong is an "error" with a short,
// fixed reason. The schema field must match what the view expects.

export type Status = "idle" | "loading" | "ready" | "missing" | "error";

export interface Resource<T> {
  status: Status;
  data: T | null;
  error: string | null;
}

export const IDLE: Resource<never> = { status: "idle", data: null, error: null };

export type Fetch = (input: string, init?: RequestInit) => Promise<Response>;

export async function loadJson<T extends { schema: string }>(fetcher: Fetch, url: string, schema: string): Promise<Resource<T>> {
  let response: Response;
  // A copy of the site can stand in a folder of its host.
  const address = `${import.meta.env.BASE_URL}${url.replace(/^\//, "")}`;
  try {
    response = await fetcher(address, { cache: "no-cache" });
  } catch {
    return { status: "error", data: null, error: "The request failed before a response arrived." };
  }
  const type = response.headers.get("content-type") ?? "";
  if (response.status === 404 || type.includes("text/html")) return { status: "missing", data: null, error: null };
  if (!response.ok) return { status: "error", data: null, error: `The server answered HTTP ${response.status}.` };
  let parsed: unknown;
  try {
    parsed = JSON.parse(await response.text());
  } catch {
    return { status: "error", data: null, error: "The file is not valid JSON." };
  }
  if (typeof parsed !== "object" || parsed === null || (parsed as { schema?: unknown }).schema !== schema) {
    return { status: "error", data: null, error: `The file does not declare schema ${schema}.` };
  }
  return { status: "ready", data: parsed as T, error: null };
}
