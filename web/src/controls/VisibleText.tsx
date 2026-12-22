// Text from outside as an approval shows it: what cannot be seen or could be
// mistaken is written out and marked, and right-to-left text stays in place.
// The words come before the code, and only once for each character.
import { Fragment } from "react";
import type { Part } from "../state/visible.ts";
import "./controls.css";

/** An address may break after a sign, so that no single letter ends up alone on a line. */
function Breakable({ text }: { text: string }) {
  if (!/\S{24}/.test(text)) return text;
  return text.split(/(?<=[@/_.-])(?=\w{2})/).map((piece, i) => (
    <Fragment key={i}>
      {i === 0 ? null : <wbr />}
      {piece}
    </Fragment>
  ));
}

function Odd({ part, explain }: { part: Part; explain: boolean }) {
  if (part.odd === undefined) return <mark>{part.text}</mark>;
  const { shown, words, code } = part.odd;
  return (
    <mark>
      {shown}[{explain ? `${words}, ` : ""}
      <small>{code}</small>]
    </mark>
  );
}

export function VisibleText({ parts }: { parts: readonly Part[] }) {
  return (
    <bdi className="pgx-visible">
      {parts.map((part, i) =>
        part.kind === "plain" ? (
          <Breakable key={i} text={part.text} />
        ) : part.kind === "rtl" ? (
          <bdi key={i}>{part.text}</bdi>
        ) : (
          <Odd key={i} part={part} explain={parts.findIndex((p) => p.odd?.code === part.odd?.code) === i} />
        ),
      )}
    </bdi>
  );
}
