// Label lattice helpers mirrored from the kernel for display: the join of two
// labels takes the lower integrity, the higher confidentiality and the
// intersection of reader sets (null means any reader). Plain-language text for
// labels and rules lives here so every view words them the same way.
import type { Confidentiality, Integrity, Label } from "./types.ts";

const INTEGRITY_RANK: Record<Integrity, number> = { untrusted: 0, trusted_tool: 1, trusted_user: 2 };
const CONF_RANK: Record<Confidentiality, number> = { public: 0, user: 1, secret: 2 };

export function join(a: Label, b: Label): Label {
  const integrity = INTEGRITY_RANK[a.integrity] <= INTEGRITY_RANK[b.integrity] ? a.integrity : b.integrity;
  const confidentiality = CONF_RANK[a.confidentiality] >= CONF_RANK[b.confidentiality] ? a.confidentiality : b.confidentiality;
  const readers = a.readers === null ? b.readers : b.readers === null ? a.readers : a.readers.filter((r) => b.readers?.includes(r));
  return { integrity, confidentiality, readers };
}

export const INTEGRITY_WORDS: Record<Integrity, string> = {
  trusted_user: "trusted (user input)",
  trusted_tool: "trusted tool output",
  untrusted: "untrusted",
};

/** Readers in words. An empty set on non-public data names no reader, so no recipient may receive it. */
export function readersWords(label: Label): string {
  if (label.readers === null) return "any reader";
  return label.readers.length === 0 ? "none named, so no recipient may receive it" : label.readers.join(", ");
}

export function confidentialityWords(label: Label): string {
  if (label.confidentiality === "public") return "public";
  const conf = label.confidentiality === "secret" ? "secret" : "private";
  if (label.readers !== null && label.readers.length === 0) return `${conf}, no reader named`;
  return `${conf} to ${readersWords(label)}`;
}

/** "$['body']" or "$.a.b[0]" as "body" or "a.b[0]"; null when the text is not a JSONPath. */
function pathWords(path: string): string | null {
  if (!path.startsWith("$")) return null;
  const words = path
    .slice(1)
    .replace(/\[['"]([^'"]*)['"]\]/g, ".$1")
    .replace(/^\./, "");
  return words;
}

/**
 * A label-path source in plain words: "context" is the context, "join" is all
 * inputs combined, a JSONPath is an argument, and "arg <path>" (a check the
 * kernel recorded) is the argument it checked. Other text is kept as it is.
 */
export function sourceWords(source: string): string {
  if (source === "context") return "the context (everything the agent read so far)";
  if (source === "join") return "all inputs combined";
  const arg = pathWords(source.startsWith("arg ") ? source.slice(4) : source);
  if (arg === null) return source;
  return arg === "" ? "all arguments" : `argument ${arg}`;
}

export function labelWords(label: Label): string {
  return `${INTEGRITY_WORDS[label.integrity]}, ${confidentialityWords(label)}`;
}

/** What a rule id means, in one sentence. */
export function ruleMeaning(rule: string): string {
  if (rule === "kernel:P-T") return "A consequential call is allowed only when every input that shaped it is trusted.";
  if (rule === "kernel:P-F") return "Data may only flow to recipients in its reader set.";
  if (rule === "pin:changed") return "The tool changed after the operator pinned it, so calls wait for a new review.";
  if (rule.startsWith("cedar:")) return `Operator policy ${rule.slice(6)} applies to this call.`;
  if (rule.startsWith("approval:")) return "A person decided this exact call.";
  return `Rule ${rule} decided this call.`;
}
