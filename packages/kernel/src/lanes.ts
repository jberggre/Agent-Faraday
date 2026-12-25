// Parallel helper lanes: each helper works in its own disposable copy. The
// owner compares results and merges one or more lanes into the workspace.
// Nothing is committed or pushed.

import { existsSync, mkdirSync, readFileSync, renameSync, rmSync, writeFileSync, chmodSync, statSync } from "node:fs";
import { dirname, join, relative, resolve, sep } from "node:path";
import type { AutonomyState, HelperInfo, HelperScore, LaneRecord, Workspace } from "@faraday/protocol";
import { newId, nowUnix } from "@faraday/protocol";
import type { ConfigStore } from "./config.ts";
import type { Store } from "./store.ts";
import { getHelperAdapter } from "./helperRegistry.ts";
import type { HelperAdapter, HelperTaskMode } from "./helperRegistry.ts";
import { normalizeHelperTaskMode } from "./helperRegistry.ts";
import { runHelperTask } from "./orchestrator.ts";
import type { HelperChange } from "./orchestrator.ts";
import { hasSymlinkComponent } from "./orchestrator.ts";
import { isProtectedWrite } from "./policy.ts";
import { type FencePolicy, checkOutbound, policyOf } from "./fenceFloor.ts";
import { copyWorkspaceFiltered } from "./helperCopy.ts";
import { isNotUtf8 } from "./utf8File.ts";

export interface LaneDeps {
  store: Store;
  config: ConfigStore;
  listHelpers: () => HelperInfo[];
  audit: (kind: string, summary: string, options?: { sessionId?: string; runId?: string; data?: Record<string, unknown> }) => void;
  emit: (sessionId: string, runId: string | undefined, type: "lane.created" | "lane.updated" | "lane.finished" | "lane.merged" | "lane.rejected", data: Record<string, unknown>) => void;
  autonomyState: () => AutonomyState;
}

export interface LaneStartInput {
  helperId: string;
  prompt: string;
  workspaceId: string;
  mode?: string;
  title?: string;
}

// Staging copy for a lane: secret file names are left out and nothing else is changed here.
// The helper run that sends the copy redacts key values before the model or helper sees them.
function copyForLane(source: string, policy: FencePolicy): string {
  return copyWorkspaceFiltered(source, policy, { fenceContent: false, redact: false }).dest;
}

function diffText(changes: HelperChange[]): string {
  const parts: string[] = [];
  for (const change of changes) {
    parts.push(`--- ${change.existed ? `a/${change.path}` : "/dev/null"}`, `+++ b/${change.path}`);
    const before = (change.before ?? "").split("\n");
    const after = (change.after ?? "").split("\n");
    const max = Math.max(before.length, after.length);
    for (let i = 0; i < max; i++) {
      if (before[i] === after[i]) continue;
      if (before[i] !== undefined) parts.push(`-${before[i]}`);
      if (after[i] !== undefined) parts.push(`+${after[i]}`);
    }
  }
  return parts.join("\n").slice(0, 20_000);
}

function writeAtomic(full: string, content: string): void {
  const tmp = join(dirname(full), `.faraday-lane-${process.pid}-${Date.now()}-${Math.random().toString(36).slice(2)}.tmp`);
  writeFileSync(tmp, content, "utf8");
  try {
    const old = statSync(full, { throwIfNoEntry: false });
    if (old) chmodSync(tmp, old.mode & 0o7777);
    // Rename is atomic on the same filesystem.
    renameSync(tmp, full);
  } catch (error) {
    rmSync(tmp, { force: true });
    throw error;
  }
}

function parseUsage(output: string): { tokens: number; costUsd: number } {
  let tokens = 0;
  let costUsd = 0;
  const tokenMatch = /(?:^|\n)\s*(?:total\s+)?tokens?\s*[:=]\s*([\d,]+)/i.exec(output);
  if (tokenMatch) tokens = Number(tokenMatch[1].replaceAll(",", "")) || 0;
  const costMatch = /(?:^|\n)\s*(?:cost|usd|total\s+cost)\s*[:=]\s*\$?([\d.]+)/i.exec(output);
  if (costMatch) costUsd = Number(costMatch[1]) || 0;
  return { tokens, costUsd };
}

export class LaneManager {
  private readonly deps: LaneDeps;

  constructor(deps: LaneDeps) {
    this.deps = deps;
  }

  list(): LaneRecord[] {
    return this.deps.store.listLanes();
  }

  get(id: string): LaneRecord | undefined {
    return this.deps.store.getLane(id);
  }

  start(input: LaneStartInput): LaneRecord {
    const typedPrompt = input.prompt.trim();
    if (!typedPrompt) throw new Error("A lane needs a prompt.");
    const workspace = this.deps.store.getWorkspace(input.workspaceId);
    if (!workspace) throw new Error("Workspace not found.");
    if (workspace.private) throw new Error("Private workspaces cannot use outside helpers.");
    if (this.deps.autonomyState().stopped) throw new Error("STOP switch is on. Resume autonomous work before starting a helper lane.");
    const policy = policyOf(this.deps.config.config.privacy);
    const outbound = checkOutbound(policy, { text: typedPrompt, privateProject: workspace.private });
    if (outbound.blocked) throw new Error(`Privacy checks blocked this lane prompt: ${outbound.reason}`);
    const prompt = outbound.text;
    const helper = this.deps.listHelpers().find((h) => h.id === input.helperId);
    if (!helper) throw new Error(`Unknown helper: ${input.helperId}`);
    if (helper.blockedReason) throw new Error(`${helper.name} is blocked: ${helper.blockedReason}`);
    if (!helper.canDelegate) throw new Error(`${helper.name} is not proved for delegation. Run: faraday fleet prove ${helper.id}`);
    const adapter = getHelperAdapter(helper.id);
    if (!adapter) throw new Error(`No adapter for helper ${helper.id}.`);
    const cap = Math.max(1, Math.min(6, this.deps.config.config.harness.helperConcurrency));
    const running = this.list().filter((lane) => lane.status === "running" || lane.status === "queued").length;
    if (running >= cap) throw new Error(`Too many helpers are running (limit ${cap}). Wait for one to finish, or raise "Helpers running at once" in agent settings.`);
    const score = this.scoreboard().find((item) => item.helperId === helper.id);
    if (score?.circuitOpen) throw new Error(`Circuit breaker is open for ${helper.name} after 3 consecutive failures. Wait for cooldown or reset.`);
    const mode: HelperTaskMode = normalizeHelperTaskMode(input.mode);
    const laneDir = copyForLane(workspace.path, policy);
    const now = nowUnix();
    const lane: LaneRecord = {
      id: newId("lane"),
      helperId: helper.id,
      helperName: helper.name,
      title: (input.title?.trim() || `${helper.name}: ${prompt.slice(0, 48)}`).slice(0, 120),
      prompt,
      mode,
      workspaceId: workspace.id,
      status: "running",
      output: "",
      changedFiles: [],
      diff: "",
      skipped: [],
      worktreePath: laneDir,
      durationMs: 0,
      createdAt: now,
      receipt: newId("rcpt"),
    };
    this.deps.store.createLane(lane);
    this.deps.audit("lane.start", `Started lane "${lane.title}" with ${helper.name}`, { data: { laneId: lane.id, helperId: helper.id, mode } });
    this.emit(lane, "lane.created", { status: "running" });
    void this.execute(lane.id, adapter, workspace, laneDir, prompt, mode);
    return lane;
  }

  async runMany(inputs: LaneStartInput[]): Promise<LaneRecord[]> {
    const cap = Math.max(1, Math.min(6, this.deps.config.config.harness.helperConcurrency));
    const lanes: LaneRecord[] = [];
    let index = 0;
    const worker = async (): Promise<void> => {
      while (index < inputs.length) {
        const current = inputs[index++];
        let lane: LaneRecord;
        try {
          lane = this.start(current);
        } catch (error) {
          this.deps.audit("lane.rejected", `Lane was not started: ${error instanceof Error ? error.message : String(error)}`, { data: { helperId: current.helperId } });
          continue;
        }
        lanes.push(lane);
        await this.waitForLane(lane.id);
      }
    };
    await Promise.all(Array.from({ length: Math.min(cap, inputs.length) }, () => worker()));
    const ids = new Set(lanes.map((lane) => lane.id));
    return this.list().filter((lane) => ids.has(lane.id));
  }

  private async waitForLane(id: string): Promise<void> {
    const deadline = Date.now() + 10 * 60_000;
    while (Date.now() < deadline) {
      const lane = this.deps.store.getLane(id);
      if (!lane || (lane.status !== "running" && lane.status !== "queued")) return;
      await new Promise((resolvePromise) => setTimeout(resolvePromise, 100));
    }
  }

  private async execute(laneId: string, adapter: HelperAdapter, workspace: Workspace, laneDir: string, prompt: string, mode: HelperTaskMode): Promise<void> {
    const started = Date.now();
    try {
      const result = await runHelperTask(adapter, {
        workspacePath: laneDir,
        prompt,
        mode,
        policy: policyOf(this.deps.config.config.privacy),
        dataDir: this.deps.config.dataDir,
      });
      const changes = result.appliedChanges;
      const ok = result.ok;
      const usage = parseUsage(result.output);
      const updated = this.deps.store.updateLane(laneId, {
        status: ok ? "done" : "failed",
        output: result.output,
        changedFiles: result.changedFiles,
        diff: diffText(changes),
        skipped: result.skipped,
        changes,
        durationMs: Date.now() - started,
        tokens: usage.tokens,
        costUsd: usage.costUsd,
        error: ok ? undefined : result.detail ?? "Helper lane failed.",
        finishedAt: nowUnix(),
      });
      if (!ok || changes.length === 0) {
        rmSync(laneDir, { recursive: true, force: true });
        if (updated) this.deps.store.updateLane(laneId, { worktreePath: undefined });
      }
      if (updated) {
        this.deps.audit("lane.finished", `Lane "${updated.title}" ${updated.status} in ${updated.durationMs} ms`, {
          data: { laneId, helperId: adapter.id, changedFiles: updated.changedFiles, ok },
        });
        this.emit(updated, "lane.finished", { status: updated.status, changedFiles: updated.changedFiles, durationMs: updated.durationMs });
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      rmSync(laneDir, { recursive: true, force: true });
      const updated = this.deps.store.updateLane(laneId, {
        status: "failed",
        error: message,
        durationMs: Date.now() - started,
        finishedAt: nowUnix(),
        worktreePath: undefined,
      });
      if (updated) {
        this.deps.audit("lane.failed", `Lane "${updated.title}" failed: ${message}`, { data: { laneId, helperId: adapter.id } });
        this.emit(updated, "lane.finished", { status: "failed", error: message });
      }
    }
  }

  merge(id: string): LaneRecord {
    const lane = this.deps.store.getLane(id);
    if (!lane) throw new Error("Lane not found.");
    if (lane.status !== "done") throw new Error(`Only a finished lane can be merged (this lane is ${lane.status}).`);
    if (lane.mode !== "build") throw new Error("Only a build run can keep its changes. Review, plan and research runs are reports only.");
    const changes = lane.changes ?? [];
    if (changes.length === 0) throw new Error("This lane made no file changes to merge.");
    const workspace = this.deps.store.getWorkspace(lane.workspaceId);
    if (!workspace) throw new Error("Workspace not found.");
    const root = resolve(workspace.path);
    const conflicts: string[] = [];
    for (const change of changes) {
      if (isProtectedWrite(change.path)) throw new Error(`Refusing to merge protected path ${change.path}.`);
      // A link in the project could lead the write to any file, past the checks on its name.
      if (hasSymlinkComponent(root, change.path)) throw new Error(`Refusing to merge through a link: ${change.path}`);
      const full = resolve(root, change.path);
      if (full !== root && !full.startsWith(root + sep)) throw new Error(`Refusing to merge outside the workspace: ${change.path}`);
      const current = existsSync(full) ? readFileSync(full, "utf8") : null;
      if (change.existed) {
        if (current === null) conflicts.push(`${change.path} (missing in workspace)`);
        else if (current !== change.before || isNotUtf8(full)) conflicts.push(`${change.path} (changed since the lane started)`);
      } else if (current !== null) {
        conflicts.push(`${change.path} (file now exists in workspace)`);
      }
    }
    if (conflicts.length > 0) throw new Error(`Merge conflict: ${conflicts.join("; ")}. Reject this lane or resolve the conflict first.`);
    const applied: HelperChange[] = [];
    try {
      for (const change of changes) {
        const full = resolve(root, change.path);
        mkdirSync(dirname(full), { recursive: true });
        writeAtomic(full, change.after);
        applied.push(change);
        this.deps.store.addCheckpoint({
          id: newId("ckpt"),
          runId: lane.id,
          sessionId: `lane:${lane.id}`,
          workspaceId: workspace.id,
          path: change.path,
          existed: change.existed,
          before: change.before,
          after: change.after,
          createdAt: nowUnix(),
        });
      }
    } catch (error) {
      for (const change of applied.reverse()) {
        const full = resolve(root, change.path);
        try {
          if (change.existed && change.before !== null) writeAtomic(full, change.before);
          else rmSync(full, { force: true });
        } catch {
          // best effort rollback
        }
      }
      throw error;
    }
    if (lane.worktreePath) rmSync(lane.worktreePath, { recursive: true, force: true });
    const updated = this.deps.store.updateLane(id, {
      status: "merged",
      mergedAt: nowUnix(),
      worktreePath: undefined,
      receipt: lane.receipt ?? newId("rcpt"),
    }) ?? lane;
    this.deps.audit("lane.merged", `Merged lane "${lane.title}" (${changes.length} file change(s))`, {
      data: { laneId: id, workspaceId: workspace.id, changedFiles: lane.changedFiles, receipt: updated.receipt },
    });
    this.emit(updated, "lane.merged", { changedFiles: lane.changedFiles, receipt: updated.receipt });
    return updated;
  }

  reject(id: string): LaneRecord {
    const lane = this.deps.store.getLane(id);
    if (!lane) throw new Error("Lane not found.");
    if (lane.status === "merged") throw new Error("This lane is already merged.");
    if (lane.worktreePath) rmSync(lane.worktreePath, { recursive: true, force: true });
    const updated = this.deps.store.updateLane(id, {
      status: "rejected",
      rejectedAt: nowUnix(),
      worktreePath: undefined,
    }) ?? lane;
    this.deps.audit("lane.rejected", `Rejected lane "${lane.title}"`, { data: { laneId: id } });
    this.emit(updated, "lane.rejected", {});
    return updated;
  }

  scoreboard(): HelperScore[] {
    const helpers = this.deps.listHelpers();
    const lanes = this.deps.store.listLanes(500);
    const now = nowUnix();
    return helpers.map((helper) => {
      const own = lanes.filter((lane) => lane.helperId === helper.id);
      const finished = own.filter((lane) => lane.status !== "running" && lane.status !== "queued");
      const successes = finished.filter((lane) => lane.status === "done" || lane.status === "merged").length;
      const failures = finished.filter((lane) => lane.status === "failed" || lane.status === "rejected").length;
      const durations = finished.filter((lane) => lane.durationMs > 0).map((lane) => lane.durationMs);
      const last = own[0];
      const recent = finished.slice(0, 3);
      const lastFinished = last?.finishedAt ?? last?.createdAt ?? 0;
      const circuitOpen = recent.length === 3 && recent.every((lane) => lane.status === "failed") && now - lastFinished < 600;
      const lastError = last?.error ?? "";
      const quotaState: HelperScore["quotaState"] = helper.blockedReason
        ? "blocked"
        : /quota|rate limit|too many requests|429/i.test(lastError)
          ? "limited"
          : own.length > 0
            ? "ok"
            : "unknown";
      return {
        helperId: helper.id,
        name: helper.name,
        runs: own.length,
        successes,
        failures,
        avgDurationMs: durations.length > 0 ? Math.round(durations.reduce((a, b) => a + b, 0) / durations.length) : 0,
        tokens: own.reduce((sum, lane) => sum + (lane.tokens ?? 0), 0),
        costUsd: own.reduce((sum, lane) => sum + (lane.costUsd ?? 0), 0),
        lastRunAt: last?.createdAt,
        lastStatus: last?.status,
        circuitOpen,
        quotaState,
        jobFit: helper.jobFit,
        health: helper.status,
      };
    });
  }

  routeHelpers(mode: string): string[] {
    const wanted = normalizeHelperTaskMode(mode);
    const fit = wanted === "plan" ? "review" : wanted;
    const helpers = this.deps.listHelpers();
    return this.scoreboard()
      .filter((score) => {
        const helper = helpers.find((item) => item.id === score.helperId);
        if (!helper || !helper.canDelegate || helper.blockedReason) return false;
        if (score.circuitOpen || score.quotaState === "blocked" || score.quotaState === "limited") return false;
        return score.jobFit.length === 0 || score.jobFit.includes(fit);
      })
      .sort((a, b) => {
        const aRate = a.runs > 0 ? a.successes / a.runs : 0;
        const bRate = b.runs > 0 ? b.successes / b.runs : 0;
        if (bRate !== aRate) return bRate - aRate;
        return a.avgDurationMs - b.avgDurationMs;
      })
      .map((score) => score.helperId);
  }

  private emit(lane: LaneRecord, type: Parameters<LaneDeps["emit"]>[2], data: Record<string, unknown>): void {
    this.deps.emit(`lane:${lane.id}`, undefined, type, { laneId: lane.id, helperId: lane.helperId, title: lane.title, ...data });
  }
}
