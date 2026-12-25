// The owner's own workflow, chosen in the Pictures card: checked, shown node by node, and saved only with their yes.
// Nothing here is a tool, so neither a chat nor a model can reach it.

import { mkdirSync, renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { checkNodes, checkWorkflow, PICTURE_NODES, type ApiNode, type ApiWorkflow } from "./pictureComfy.ts";

export interface WorkflowReview {
  /** Plain words for why the file can't be used, or null. */
  problem: string | null;
  /** Nodes the owner has not allowed yet. */
  needed: Array<{ name: string; addedToComfy: boolean }>;
  workflow?: ApiWorkflow;
}

const refuse = (problem: string): WorkflowReview => ({ problem, needed: [] });

export function reviewWorkflow(text: string, objectInfo: Record<string, unknown>, allowed: string[] = []): WorkflowReview {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    return refuse("That file is not a workflow: it could not be read as JSON.");
  }
  const nodes = typeof value === "object" && value !== null ? Object.values(value) : [];
  const types = nodes.map((node) => (node as ApiNode | null)?.class_type).filter((type): type is string => typeof type === "string");
  // Every node counts as allowed here, so only faults that a yes cannot fix are reported.
  const fault = checkWorkflow(value, types) ?? checkNodes(value as ApiWorkflow, objectInfo, false);
  if (fault) return refuse(fault);
  const needed = [...new Set(types)]
    .filter((name) => !PICTURE_NODES.has(name) && !allowed.includes(name))
    .map((name) => {
      const from = (objectInfo[name] as { python_module?: string }).python_module ?? "";
      return { name, addedToComfy: from !== "nodes" && !from.startsWith("comfy_extras.") };
    });
  return { problem: null, needed, workflow: value as ApiWorkflow };
}

/** The file's own name, reduced to what a workflow name may hold. */
export function workflowNameFrom(fileName: string): string {
  const name = fileName.replace(/\.json$/i, "").replace(/[^A-Za-z0-9_.-]+/g, "-").replace(/^[-.]+|[-.]+$/g, "").slice(0, 70);
  return !name || name === "default" ? "my-workflow" : name;
}

export function saveWorkflow(pictureDir: string, name: string, workflow: ApiWorkflow): void {
  const folder = join(pictureDir, "workflows");
  mkdirSync(folder, { recursive: true });
  const path = join(folder, `${name}.json`);
  writeFileSync(`${path}.tmp`, `${JSON.stringify(workflow, null, 2)}\n`);
  renameSync(`${path}.tmp`, path);
}
