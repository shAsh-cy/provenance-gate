// Text from outside, made safe to judge. A character that cannot be seen, one
// that looks like another, and a long gap are written out in square brackets,
// and right-to-left text is kept apart so that it cannot move its neighbours.
// Shared by both interfaces: controls/VisibleText.tsx draws the parts, and
// `visible` gives the same as one string.

export interface Part {
  /** mark: written out for the reader, for example `[U+200B]`. rtl: right-to-left text, to be isolated. */
  kind: "plain" | "mark" | "rtl";
  text: string;
  /** What is odd about a hidden or look-alike character, in words, with the letter to show and its code. */
  odd?: { shown: string; words: string; code: string };
}

/** Nothing on screen, or only a gap: format and control characters, fillers, odd spaces, separators, unassigned and private ones. */
const HIDDEN = String.raw`[\p{Default_Ignorable_Code_Point}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}\u2800]|[^\P{Cc}\n\r\t]|\r(?!\n)|[^\P{Zs} ]`;
const RTL = String.raw`[\p{Script=Hebrew}\p{Script=Arabic}\p{Script=Syriac}\p{Script=Thaana}\p{Script=Nko}\p{Script=Adlam}]`;
/** In order: a stack of accents, a hidden character, a tab, a long gap, many empty lines, a run of right-to-left text. */
const ODD = new RegExp(String.raw`(?<accents>\p{M}{3,})|(?<hidden>${HIDDEN})|(?<tab>\t)|(?<gap> {8,})|(?<lines>\n{4,})|(?<rtl>${RTL}(?:[\p{M} ]*${RTL})*\p{M}*)`, "gu");
const ANY_HIDDEN = new RegExp(HIDDEN, "u");

/** Letters that belong to another alphabet than the Latin letters beside them. East Asian text mixes with Latin as a matter of course. */
const FOREIGN = /[^\P{L}\p{Script=Latin}\p{Script=Common}\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}\p{Script=Bopomofo}]/u;
/** Letters and signs drawn to look like plain Latin ones: full width, mathematical, phonetic, and dots and slashes that are neither. */
const DISGUISED = /[\uff01-\uff5e\u{1d400}-\u{1d7ff}\u0131\u0250-\u02af\u1d00-\u1dbf\ua720-\ua7ff\u2024\u2044\u2215\u02d0\u0589]/u;
/** Cyrillic and Greek letters with a Latin twin. A name made of nothing else can pass for a Latin one. */
const TWINS = /^[асеорхуіјѕԁһӏԛԝАВЕКМНОРСТУХІЈЅαονρυΑΒΕΖΗΙΚΜΝΟΡΤΥΧ]+$/u;

/** The Latin letter that each of these is taken for, in the same order. */
const TWIN_LETTERS = ["асеорхуіјѕԁһӏԛԝАВЕКМНОРСТУХІЈЅαονρυΑΒΕΖΗΙΚΜΝΟΡΤΥΧı․⁄∕ː։", "aceopxyijsdhlqwABEKMHOPCTYXIJSaovpuABEZHIKMNOPTYXi.//::"] as const;

const bareCode = (c: string) => `U+${(c.codePointAt(0) ?? 0).toString(16).toUpperCase().padStart(4, "0")}`;
const code = (c: string) => `[${bareCode(c)}]`;

/** What a reader would take this letter for, or null when it only stands out as foreign. */
function twin(c: string): string | null {
  const known = TWIN_LETTERS[1].charAt(TWIN_LETTERS[0].indexOf(c));
  if (TWIN_LETTERS[0].includes(c)) return known;
  const plain = c.normalize("NFKC");
  return plain !== c && /^[!-~]$/.test(plain) ? plain : null;
}

function lookalike(c: string): Part {
  const like = twin(c);
  return { kind: "mark", text: c + code(c), odd: { shown: c, words: like === null ? "a letter of another alphabet" : `looks like ${like}, but is a different ${/[\p{L}\p{N}]/u.test(like) ? "letter" : "sign"}`, code: bareCode(c) } };
}
const plural = (n: number, one: string) => `[${n.toLocaleString("en")} ${one}${n === 1 ? "" : "s"}]`;

/** The name without what cannot be seen in it: what a reader takes it for. */
export const bare = (text: string): string => text.replace(new RegExp(HIDDEN, "gu"), "").normalize("NFKC");

/** Whether any part is a hidden or look-alike character. */
export const misleads = (parts: readonly Part[]): boolean => parts.some((p) => p.odd !== undefined);

/** Whether `text` has a character that a reader cannot see. */
export const hasHidden = (text: string): boolean => ANY_HIDDEN.test(text);

/** The word with every letter marked that looks like another one. */
function word(text: string): Part[] {
  const letters = text.replace(/\P{L}/gu, "");
  const mixed = /\p{Script=Latin}/u.test(letters) || (letters.length > 1 && TWINS.test(letters));
  const parts: Part[] = [];
  let plain = "";
  for (const c of text) {
    if (!DISGUISED.test(c) && !(mixed && FOREIGN.test(c))) {
      plain += c;
      continue;
    }
    if (plain !== "") parts.push({ kind: "plain", text: plain });
    plain = "";
    parts.push(lookalike(c));
  }
  if (plain !== "") parts.push({ kind: "plain", text: plain });
  return parts;
}

function words(text: string): Part[] {
  if (/^[\n\r -~]*$/.test(text)) return text === "" ? [] : [{ kind: "plain", text }];
  return text.split(/(\s+)/).flatMap((t) => (t === "" ? [] : /^\s/.test(t) ? [{ kind: "plain", text: t } as const] : word(t)));
}

function odd(groups: Record<string, string | undefined>): Part {
  const { accents, hidden, tab, gap, lines, rtl } = groups;
  if (rtl !== undefined) return { kind: "rtl", text: rtl };
  const text = accents !== undefined ? Array.from(accents, code).join("") : hidden !== undefined ? code(hidden) : tab !== undefined ? "[tab]" : gap !== undefined ? plural(gap.length, "space") : `${plural(lines?.length ?? 0, "line break")}\n`;
  if (hidden !== undefined) return { kind: "mark", text, odd: { shown: "", words: "invisible character", code: bareCode(hidden) } };
  return { kind: "mark", text };
}

/** `text` in parts, with everything that could mislead a reader written out. */
export function partsOf(text: string): Part[] {
  const start = /^ {1,7}(?! )/.exec(text)?.[0].length ?? 0;
  const end = start === text.length ? 0 : (/(?<! ) {1,7}$/.exec(text)?.[0].length ?? 0);
  const middle = text.slice(start, text.length - end);
  const parts: Part[] = start === 0 ? [] : [{ kind: "mark", text: plural(start, "space") }];
  let from = 0;
  for (const m of middle.matchAll(ODD)) {
    // A right-to-left letter against a Latin one is marked like any other mixed letter.
    const [before, after] = [middle.charAt(m.index - 1), middle.charAt(m.index + m[0].length)];
    const part = odd(m.groups ?? {});
    parts.push(...words(middle.slice(from, m.index)));
    parts.push(...(part.kind === "rtl" && /[A-Za-z0-9]/.test(before + after) ? Array.from(part.text, lookalike) : [part]));
    from = m.index + m[0].length;
  }
  parts.push(...words(middle.slice(from)));
  if (end > 0) parts.push({ kind: "mark", text: plural(end, "space") });
  return parts;
}

/** The parts as one string. Right-to-left text sits between isolates, so it stays where it is. */
export const joined = (parts: readonly Part[]): string => parts.map((p) => (p.kind === "rtl" ? `\u2068${p.text}\u2069` : p.text)).join("");

export const visible = (text: string): string => joined(partsOf(text));

export interface Reading {
  whole: readonly Part[];
  /** The beginning, when the whole is too long to show at once. */
  brief: readonly Part[] | null;
  length: number;
}

const LINES = 14;

/** A value to be read: all of it, or its beginning with the rest one press away. */
export function reading(text: string, max: number): Reading {
  const lines = text.split("\n", LINES + 1);
  const head = lines.length > LINES ? lines.slice(0, LINES).join("\n") : text;
  // Never between the two halves of one character.
  const cut = head.length > max ? head.slice(0, max).replace(/[\ud800-\udbff]$/, "") : head;
  const more: Part = { kind: "plain", text: "…" };
  return { whole: partsOf(text), brief: cut.length < text.length ? [...partsOf(cut.trimEnd()), more] : null, length: text.length };
}
