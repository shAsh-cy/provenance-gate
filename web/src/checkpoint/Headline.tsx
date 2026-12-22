// The headline: the verdict on the selected call. When the call changes, its
// lettering wears down grade by grade, the words change at the worst grade,
// and it comes back to the grade of the new call. The text itself is always
// real text and changes once.
import { useEffect, useRef, useState, type Ref } from "react";
import { reducedMotion } from "../motion/index.ts";
import type { Headline as Words } from "./model/calls.ts";

const GRADES = [0, 10, 20, 35, 50, 70] as const;
export type Grade = (typeof GRADES)[number];
export const GRADE_MS = 50;

/** The grades between two headlines: down to 70, then up to the new one. `swap` is where the words change. */
export function gradeSteps(from: Grade, to: Grade): { steps: Grade[]; swap: number } {
  const down = GRADES.slice(GRADES.indexOf(from));
  const up = GRADES.slice(GRADES.indexOf(to)).toReversed();
  return { steps: [...down, ...up.slice(1)], swap: down.length - 1 };
}

export function Headline({ words, ref }: { words: Words; ref?: Ref<HTMLHeadingElement> }) {
  const [shown, setShown] = useState({ lines: words.lines, grade: words.grade as Grade });
  const current = useRef(shown);
  const key = `${words.lines.join("\n")}|${words.grade}`;
  useEffect(() => {
    const target = { lines: words.lines, grade: words.grade as Grade };
    const show = (next: typeof target) => {
      current.current = next;
      setShown(next);
    };
    if (`${current.current.lines.join("\n")}|${current.current.grade}` === key) return undefined;
    const { steps, swap } = reducedMotion() ? { steps: [target.grade], swap: 0 } : gradeSteps(current.current.grade, target.grade);
    const timers = steps.map((grade, i) =>
      setTimeout(
        () => {
          show({ lines: i >= swap ? target.lines : current.current.lines, grade });
        },
        i * GRADE_MS,
      ),
    );
    return () => {
      for (const t of timers) clearTimeout(t);
    };
    // `key` stands for the words: an equal headline must not play again.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return (
    <h1 className="cp-headline" ref={ref} tabIndex={-1} data-grade={shown.grade} aria-live="polite">
      {shown.lines.map((line, i) => (
        <span key={i}>{line} </span>
      ))}
    </h1>
  );
}
