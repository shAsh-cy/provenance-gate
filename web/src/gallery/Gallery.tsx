import { useState } from "react";
import { Badge, Button, EmptyState, ErrorState, LabelChip, Panel, Skeleton, StatTile, Tabs, Toggle } from "../components/index.ts";
import type { Label } from "../data/types.ts";

const LABELS: Label[] = [
  { integrity: "trusted_user", confidentiality: "public", readers: null },
  { integrity: "trusted_tool", confidentiality: "user", readers: ["alice"] },
  { integrity: "untrusted", confidentiality: "public", readers: null },
  { integrity: "untrusted", confidentiality: "secret", readers: [] },
];
const TABS = [
  { id: "replay", label: "Replay" },
  { id: "flow", label: "Flow" },
  { id: "bench", label: "Benchmark" },
] as const;

/** Component gallery: every component in every variant, in the current theme. */
export function Gallery() {
  const [dark, setDark] = useState(false);
  const [tab, setTab] = useState<(typeof TABS)[number]["id"]>("replay");
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  return (
    <main className="gallery">
      <header className="gallery__header">
        <h1>Component gallery</h1>
        <Toggle checked={dark} label="Dark theme" onChange={setDark} />
      </header>
      <Panel title="Buttons">
        <div className="gallery__row">
          <Button variant="primary">Approve</Button>
          <Button>Secondary</Button>
          <Button variant="ghost">Ghost</Button>
          <Button variant="danger">Deny</Button>
          <Button size="sm">Small</Button>
          <Button disabled>Disabled</Button>
        </div>
      </Panel>
      <Panel title="Tabs and toggle">
        <Tabs tabs={TABS} selected={tab} onSelect={setTab} label="Example views" idPrefix="gallery" />
      </Panel>
      <Panel title="Badges and label chips">
        <div className="gallery__row">
          <Badge>neutral</Badge>
          <Badge tone="ok">allowed</Badge>
          <Badge tone="danger">blocked</Badge>
          <Badge tone="warn">scripted</Badge>
          <Badge tone="accent">mode A</Badge>
        </div>
        <div className="gallery__row">
          {LABELS.map((label) => (
            <LabelChip key={`${label.integrity}-${label.confidentiality}`} label={label} />
          ))}
        </div>
      </Panel>
      <Panel title="Stat tiles">
        <div className="gallery__row">
          <StatTile label="Sample tile" value="1,234" detail="sample data, not a measurement" />
          <StatTile label="Sample ratio" value="3 / 4" detail="sample data" />
          <StatTile label="Sample latency" value="0.00 ms" detail="sample data" />
        </div>
      </Panel>
      <Panel title="Collapsed secondary panel" collapsible defaultOpen={false}>
        Hidden until opened.
      </Panel>
      <div className="gallery__grid">
        <Panel title="Empty state">
          <EmptyState title="No rows measured yet" body="Run make bench-smoke to record the smoke tier." />
        </Panel>
        <Panel title="Error state">
          <ErrorState title="Could not load bench.json" body="The file is missing from this build." action={<Button>Try again</Button>} />
        </Panel>
        <Panel title="Loading">
          <Skeleton lines={4} />
        </Panel>
      </div>
    </main>
  );
}
