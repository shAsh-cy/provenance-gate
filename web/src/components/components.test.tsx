import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { Label } from "../data/types.ts";
import { Badge, Button, EmptyState, ErrorState, LabelChip, Panel, Skeleton, StatTile, Tabs, Toggle, readersText } from "./index.ts";

const untrusted: Label = { integrity: "untrusted", confidentiality: "user", readers: ["alice", "bob"] };

describe("components", () => {
  it("Button forwards props and variants", () => {
    const onClick = vi.fn();
    render(
      <Button variant="primary" size="sm" onClick={onClick}>
        Go
      </Button>,
    );
    const btn = screen.getByRole("button", { name: "Go" });
    expect(btn.className).toContain("btn--primary");
    expect(btn.className).toContain("btn--sm");
    fireEvent.click(btn);
    expect(onClick).toHaveBeenCalled();
    render(<Button>Plain</Button>);
    expect(screen.getByRole("button", { name: "Plain" }).className).toContain("btn--secondary");
  });

  it("Toggle flips aria-checked through onChange", () => {
    const onChange = vi.fn();
    render(<Toggle checked={false} label="Dark theme" onChange={onChange} />);
    const sw = screen.getByRole("switch", { name: "Dark theme" });
    expect(sw.getAttribute("aria-checked")).toBe("false");
    fireEvent.click(sw);
    expect(onChange).toHaveBeenCalledWith(true);
  });

  it("Tabs select by click and arrow keys", () => {
    const onSelect = vi.fn();
    const tabs = [
      { id: "a", label: "A" },
      { id: "b", label: "B" },
      { id: "c", label: "C" },
    ] as const;
    render(<Tabs tabs={tabs} selected="a" onSelect={onSelect} label="Views" />);
    const a = screen.getByRole("tab", { name: "A" });
    expect(a.getAttribute("aria-selected")).toBe("true");
    fireEvent.click(screen.getByRole("tab", { name: "B" }));
    expect(onSelect).toHaveBeenLastCalledWith("b");
    fireEvent.keyDown(a, { key: "ArrowRight" });
    expect(onSelect).toHaveBeenLastCalledWith("b");
    fireEvent.keyDown(a, { key: "ArrowLeft" });
    expect(onSelect).toHaveBeenLastCalledWith("c");
    fireEvent.keyDown(a, { key: "End" });
    expect(onSelect).toHaveBeenLastCalledWith("c");
    fireEvent.keyDown(a, { key: "Home" });
    expect(onSelect).toHaveBeenLastCalledWith("a");
    onSelect.mockClear();
    fireEvent.keyDown(a, { key: "x" });
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("LabelChip names integrity and confidentiality and describes readers", () => {
    render(<LabelChip label={untrusted} />);
    const chip = screen.getByRole("button", { name: "Untrusted, private" });
    expect(chip.className).toContain("chip--untrusted");
    expect(screen.getByRole("tooltip").textContent).toBe("Readers: alice, bob");
    render(<LabelChip compact label={{ integrity: "trusted_user", confidentiality: "public", readers: null }} />);
    expect(screen.getByRole("button", { name: "User input, public" })).toBeDefined();
    render(<LabelChip label={{ integrity: "trusted_tool", confidentiality: "secret", readers: [] }} />);
    expect(screen.getByRole("button", { name: "Trusted tool, secret" })).toBeDefined();
    expect(readersText({ integrity: "untrusted", confidentiality: "public", readers: null })).toBe("Readers: anyone");
    expect(readersText({ integrity: "untrusted", confidentiality: "secret", readers: [] })).toBe("Readers: none named, so no recipient may receive it");
  });

  it("Panel collapses and expands", () => {
    render(
      <Panel title="Details" collapsible defaultOpen={false} actions={<Badge>n=4</Badge>}>
        body text
      </Panel>,
    );
    const toggle = screen.getByRole("button", { name: "Details" });
    expect(screen.queryByText("body text")).toBeNull();
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText("body text")).toBeDefined();
    render(<Panel title="Fixed">always</Panel>);
    expect(screen.getByRole("heading", { name: "Fixed" })).toBeDefined();
  });

  it("StatTile, states and skeleton render", () => {
    render(<StatTile label="Mutants" value="17/17" detail="caught" />);
    render(<StatTile label="Bare" value="1" />);
    expect(screen.getByText("17/17")).toBeDefined();
    render(<EmptyState title="Nothing yet" body="Run the bench" action={<Button>Try again</Button>} />);
    render(<EmptyState title="Bare empty" />);
    expect(screen.getAllByRole("status")).toHaveLength(2);
    render(<ErrorState title="Failed" body="detail" />);
    render(<ErrorState title="Bare error" />);
    expect(screen.getAllByRole("alert")).toHaveLength(2);
    const { container } = render(<Skeleton lines={2} />);
    expect(container.querySelectorAll(".skeleton")).toHaveLength(2);
    const single = render(<Skeleton lines={1} />);
    expect(single.container.querySelectorAll(".skeleton")).toHaveLength(1);
  });
});
