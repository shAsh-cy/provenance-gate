// The page's background: two soft fields that change with the selected call
// and the drifting line pattern of security printing. The fields stay in the
// window, the pattern scrolls away with the opening screen. Both move by
// transform only, in the gate's frame loop. Decoration, hidden from readers.

/** Drawn through the midpoints of its steps, so no straight piece shows. */
function family(count: number, height: (k: number, t: number) => number): string[] {
  return Array.from({ length: count }, (_, k) => {
    const y = (x: number) => height(k, (x / 1400) * Math.PI * 2);
    let d = "";
    for (let x = -100; x <= 1500; x += 25) d += `${x === -100 ? "M" : `Q${x - 12.5} ${(2 * y(x - 12.5) - (y(x - 25) + y(x)) / 2).toFixed(1)} `}${x} ${y(x).toFixed(1)}`;
    return d;
  });
}

const FAMILIES = [
  family(20, (k, t) => 350 + (k - 10) * 15 * Math.cos(t * 1.5 + 0.6) + 60 * Math.sin(t * 2 + k * 0.09) + 34 * Math.sin(t * 5 - k * 0.16)),
  family(14, (k, t) => 350 + (k - 7) * 22 * Math.sin(t * 1.1 + 0.4) + 74 * Math.cos(t * 1.7 - k * 0.11)),
];

// The pattern is drawn only in the strips where it shows, beside the text and
// behind the stack. One wide layer under a mask would make the browser blend
// the whole screen again for every step of the drift.
const PANES = [
  { name: "left", view: "-60 0 420 700" },
  { name: "middle", view: "440 0 560 700" },
  { name: "right", view: "1080 0 420 700" },
] as const;

export function Backdrop() {
  return (
    <div data-backdrop="" aria-hidden="true">
      <div className="cp-sky">
        <div className="cp-field cp-field--a" data-field="">
          <i className="cp-glow cp-glow--trusted" />
          <i className="cp-glow cp-glow--untrusted" />
        </div>
        <div className="cp-field cp-field--b" data-field="">
          <i className="cp-glow cp-glow--trusted" />
          <i className="cp-glow cp-glow--untrusted" />
        </div>
      </div>
      <div className="cp-pattern">
        {PANES.map(({ name, view }) => (
          <div className={`cp-lines cp-lines--${name}`} key={name}>
            {FAMILIES.map((paths, i) => (
              <svg key={i} data-lines="" viewBox={view} preserveAspectRatio="none">
                <defs>
                  <linearGradient id={`cp-lines-${name}-${i}`} gradientUnits="userSpaceOnUse" x1="0" x2="1400">
                    <stop stopColor="var(--pg-grad-1)" />
                    <stop offset=".38" stopColor="var(--pg-grad-2)" />
                    <stop offset=".72" stopColor="var(--pg-grad-3)" />
                    <stop offset="1" stopColor="var(--pg-grad-4)" />
                  </linearGradient>
                </defs>
                <g fill="none" stroke={`url(#cp-lines-${name}-${i})`}>
                  {paths.map((d) => (
                    <path key={d} d={d} vectorEffect="non-scaling-stroke" />
                  ))}
                </g>
              </svg>
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}
