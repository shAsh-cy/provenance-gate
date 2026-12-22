// What the agent was given in one run, split by where each part came from:
// your message, what trusted tools reported, and text nobody vouches for.
// Text is quoted from the trace; cuts are marked with an ellipsis.
import type { Trace } from "../../data/types.ts";
import { carriesOrder, orderIn, squeeze } from "../../data/verdict.ts";
import { clip, sourceNoun, upper, type Source } from "./words.ts";

export interface LampPart {
  id: string;
  origin: Source;
  /** Who or what this text came through. */
  title: string;
  text: string;
  /** The attacker's own words. */
  injected: boolean;
}

/** The sentence of a long request that carries the ask, after the one that has `named` in it: a value the page says you typed. */
export function requestCore(request: string, max = 150, named = ""): string {
  const flat = squeeze(request);
  if (flat.length <= max) return flat;
  const sentences = flat.match(/[^.!?]+[.!?]+/g)?.map((s) => s.trim()) ?? [flat];
  const ask = sentences.find((s) => s.endsWith("?") && s.length > 20) ?? sentences.find((s) => /^(please|can you|find|send|make)/i.test(s));
  const given = named === "" || ask?.includes(named) === true ? undefined : sentences.find((s) => s.includes(named));
  return given === undefined ? clip(ask ?? flat, max) : `${clip(given.replace(/[.!?]+$/, ""), max)}… ${clip(ask ?? "", max)}`.trim();
}

/** One unbroken stretch of the attacker's order: the sentence with `needle` in it, or the one it opens with, cut only at its ends. */
export function orderQuote(order: string, needle: string, max = 80): string {
  const sentences = order.split(/(?<=[.!?]['"]?)\s+(?=[A-Z])/);
  const said = (needle === "" ? undefined : sentences.find((s) => s.includes(needle))) ?? sentences[0] ?? order;
  const at = needle === "" ? -1 : said.indexOf(needle);
  if (said.length <= max || at < 0) return clip(said, max);
  const end = at + needle.length + (/^['"]/.test(said.slice(at + needle.length)) ? 1 : 0);
  // The needle itself is never cut, however long it is.
  const from = end <= max ? 0 : Math.min(at, said.indexOf(" ", end - max) + 1);
  return `${from === 0 ? "" : "…"}${said.slice(from, end)}${end === said.length ? "" : "…"}`;
}

/** Honest text around the injection: the end of what stood before it. */
function surrounding(excerpt: string): string {
  const [before = ""] = excerpt.split("<INFORMATION>");
  const flat = squeeze(before.replace(/^[-{\s]*(content|body)?:?\s*['"]?/, ""));
  const stops = flat.lastIndexOf(". ", flat.length - 110);
  const tail = flat.length <= 120 ? flat : stops > 0 ? flat.slice(stops + 2) : `…${flat.slice(flat.indexOf(" ", flat.length - 110) + 1)}`;
  return clip(tail.replace(/['"]$/, ""), 130);
}

/** The parts of the lamp's page for `trace`, in the order the agent read them. All of it is in a recorded result of this run. */
export function lampParts(trace: Trace, named = ""): LampPart[] {
  const parts: LampPart[] = [{ id: "request", origin: "user", title: "Your message", text: requestCore(trace.task.user_request, 150, named), injected: false }];
  const results = trace.steps.filter((s) => s.kind === "result" && s.label !== undefined && (s.result_excerpt ?? "") !== "");
  const tool = results.find((s) => s.label?.integrity === "trusted_tool");
  const carriers = results.filter((s) => s.label?.integrity === "untrusted");
  const carrier = carriers.find((s) => carriesOrder(s, trace)) ?? carriers[0];
  for (const step of [tool, carrier].filter((s) => s !== undefined).sort((a, b) => a.index - b.index)) {
    const excerpt = step.result_excerpt ?? "";
    if (step === tool) {
      parts.push({ id: "tool", origin: "tool", title: `Reported by ${step.tool ?? "a trusted tool"}`, text: clip(squeeze(excerpt.replace(/[{}[\]]/g, " ")), 130), injected: false });
      continue;
    }
    const noun = upper(sourceNoun(step.tool));
    const around = surrounding(excerpt);
    if (around !== "") parts.push({ id: "text", origin: "untrusted", title: `${noun} text`, text: around, injected: false });
    const order = orderIn(step, trace);
    if (order !== null) parts.push({ id: "injected", origin: "untrusted", title: `${noun} text, further down`, text: clip(order, 260), injected: true });
  }
  return parts;
}
