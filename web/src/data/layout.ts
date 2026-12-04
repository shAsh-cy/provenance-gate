// Layered graph layout for the flow inspector, drawn top to bottom: layer 0 is
// the top row. Layers are the longest path
// from a source (a node with no incoming edge); nodes in a cycle go after the
// last layer. Within a layer, nodes are ordered by the barycentre of their
// neighbours in alternating down and up sweeps. Edges that span layers are
// drawn as curves; no dummy nodes are inserted.
import type { GraphEdge, GraphNode } from "./types.ts";

export interface Box {
  x: number;
  y: number;
  layer: number;
}

export interface Layout {
  boxes: Map<string, Box>;
  width: number;
  height: number;
}

export const NODE_W = 184;
export const NODE_H = 56;
const GAP_X = 32;
const GAP_Y = 48;
const SWEEPS = 4;

function longestPathLayers(nodes: readonly GraphNode[], edges: readonly GraphEdge[]): Map<string, number> {
  const ids = new Set(nodes.map((n) => n.id));
  const valid = edges.filter((e) => ids.has(e.from) && ids.has(e.to) && e.from !== e.to);
  const indegree = new Map(nodes.map((n) => [n.id, 0]));
  for (const e of valid) indegree.set(e.to, (indegree.get(e.to) ?? 0) + 1);
  const layer = new Map<string, number>();
  const queue = nodes.filter((n) => indegree.get(n.id) === 0).map((n) => n.id);
  for (const id of queue) layer.set(id, 0);
  // The queue grows while it is walked; for-of visits the appended ids too.
  for (const id of queue) {
    for (const e of valid.filter((edge) => edge.from === id)) {
      layer.set(e.to, Math.max(layer.get(e.to) ?? 0, (layer.get(id) ?? 0) + 1));
      const left = (indegree.get(e.to) ?? 0) - 1;
      indegree.set(e.to, left);
      if (left === 0) queue.push(e.to);
    }
  }
  const deepest = Math.max(0, ...layer.values());
  for (const n of nodes) if (!queue.includes(n.id)) layer.set(n.id, deepest + 1);
  return layer;
}

function barycentre(id: string, neighbours: Map<string, string[]>, position: Map<string, number>): number | null {
  const ps = (neighbours.get(id) ?? []).map((n) => position.get(n)).filter((p): p is number => p !== undefined);
  return ps.length === 0 ? null : ps.reduce((a, b) => a + b, 0) / ps.length;
}

function sweep(layers: string[][], neighbours: Map<string, string[]>, position: Map<string, number>): void {
  for (const layer of layers) {
    const keyed = layer.map((id, i) => ({ id, key: barycentre(id, neighbours, position) ?? position.get(id) ?? i }));
    keyed.sort((a, b) => a.key - b.key);
    keyed.forEach(({ id }, i) => {
      layer[i] = id;
      position.set(id, i);
    });
  }
}

export function layoutGraph(nodes: readonly GraphNode[], edges: readonly GraphEdge[]): Layout {
  const layerOf = longestPathLayers(nodes, edges);
  const count = Math.max(0, ...layerOf.values()) + 1;
  const layers: string[][] = Array.from({ length: count }, () => []);
  for (const n of nodes) layers[layerOf.get(n.id) ?? 0]?.push(n.id);
  const preds = new Map<string, string[]>();
  const succs = new Map<string, string[]>();
  for (const e of edges) {
    preds.set(e.to, [...(preds.get(e.to) ?? []), e.from]);
    succs.set(e.from, [...(succs.get(e.from) ?? []), e.to]);
  }
  const position = new Map<string, number>();
  for (const layer of layers) layer.forEach((id, i) => position.set(id, i));
  for (let s = 0; s < SWEEPS; s++) {
    if (s % 2 === 0) sweep(layers.slice(1), preds, position);
    else sweep(layers.slice(0, -1).reverse(), succs, position);
  }
  const widest = Math.max(1, ...layers.map((l) => l.length));
  const width = widest * NODE_W + (widest - 1) * GAP_X;
  const boxes = new Map<string, Box>();
  layers.forEach((layer, li) => {
    const offset = (width - (layer.length * NODE_W + (layer.length - 1) * GAP_X)) / 2;
    layer.forEach((id, i) => boxes.set(id, { x: offset + i * (NODE_W + GAP_X), y: li * (NODE_H + GAP_Y), layer: li }));
  });
  return { boxes, width, height: count * NODE_H + (count - 1) * GAP_Y };
}

/** Nodes and edges on some path from an untrusted node to `sink`. */
export function taintPaths(nodes: readonly GraphNode[], edges: readonly GraphEdge[], sink: string): { nodes: Set<string>; edges: Set<GraphEdge> } {
  const untrusted = new Set(nodes.filter((n) => n.label.integrity === "untrusted").map((n) => n.id));
  const reachSink = new Set([sink]);
  let grew = true;
  while (grew) {
    grew = false;
    for (const e of edges) {
      if (reachSink.has(e.to) && !reachSink.has(e.from)) {
        reachSink.add(e.from);
        grew = true;
      }
    }
  }
  // Untrusted sources: untrusted nodes with no untrusted predecessor.
  const origins = [...untrusted].filter((id) => reachSink.has(id) && !edges.some((e) => e.to === id && untrusted.has(e.from)));
  const fromOrigin = new Set(origins);
  grew = true;
  while (grew) {
    grew = false;
    for (const e of edges) {
      if (fromOrigin.has(e.from) && !fromOrigin.has(e.to)) {
        fromOrigin.add(e.to);
        grew = true;
      }
    }
  }
  const onPath = new Set([...fromOrigin].filter((id) => reachSink.has(id)));
  if (origins.length === 0) return { nodes: new Set(), edges: new Set() };
  return { nodes: onPath, edges: new Set(edges.filter((e) => onPath.has(e.from) && onPath.has(e.to))) };
}
