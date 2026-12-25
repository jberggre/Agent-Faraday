import { createHash, randomBytes, timingSafeEqual } from "node:crypto";
import { existsSync, rmSync, writeFileSync } from "node:fs";
import { defaultConnectors, defaultDevices, type DeviceShape } from "./catalog.ts";
import type { ConnectorRecord, DeviceRecord, HelperScore, LaneRecord, RunnerRecord } from "@faraday/protocol";
import { newId, nowUnix } from "@faraday/protocol";
import type { LaneManager } from "./lanes.ts";
import type { RunnerManager } from "./runners.ts";
import type { Store } from "./store.ts";
import { bindCtx, readMaybe } from "./serviceTypes.ts";
import { checkpointPath } from "./tools.ts";
import { refuseNonUtf8 } from "./utf8File.ts";

export interface RegistryContext {
  readonly store: Store;
  readonly runners: RunnerManager;
  readonly lanes: LaneManager;
  audit: (kind: string, summary: string, options?: { sessionId?: string; runId?: string; data?: Record<string, unknown> }) => unknown;
}

export function createRunner(ctx: RegistryContext, input: Parameters<RunnerManager["create"]>[0]): RunnerRecord {
  return ctx.runners.create(input);
}

export function listRunners(ctx: RegistryContext): RunnerRecord[] {
  return ctx.runners.list();
}

export function getRunner(ctx: RegistryContext, id: string): RunnerRecord | undefined {
  return ctx.runners.get(id);
}

export function startRunner(ctx: RegistryContext, id: string): RunnerRecord {
  return ctx.runners.start(id);
}

export function pauseRunner(ctx: RegistryContext, id: string): RunnerRecord {
  return ctx.runners.pause(id);
}

export function resumeRunner(ctx: RegistryContext, id: string): RunnerRecord {
  return ctx.runners.resume(id);
}

export function stopRunner(ctx: RegistryContext, id: string): RunnerRecord {
  return ctx.runners.stop(id);
}

export function steerRunner(ctx: RegistryContext, id: string, note: string): RunnerRecord {
  return ctx.runners.steer(id, note);
}

export function deleteRunner(ctx: RegistryContext, id: string): boolean {
  return ctx.runners.remove(id);
}

export function startLane(ctx: RegistryContext, input: Parameters<LaneManager["start"]>[0]): LaneRecord {
  return ctx.lanes.start(input);
}

export function runLanes(ctx: RegistryContext, inputs: Parameters<LaneManager["runMany"]>[0]): Promise<LaneRecord[]> {
  return ctx.lanes.runMany(inputs);
}

export function listLanes(ctx: RegistryContext): LaneRecord[] {
  return ctx.lanes.list();
}

export function getLane(ctx: RegistryContext, id: string): LaneRecord | undefined {
  return ctx.lanes.get(id);
}

export function mergeLane(ctx: RegistryContext, id: string): LaneRecord {
  return ctx.lanes.merge(id);
}

export function rejectLane(ctx: RegistryContext, id: string): LaneRecord {
  return ctx.lanes.reject(id);
}

export function helperScoreboard(ctx: RegistryContext): HelperScore[] {
  return ctx.lanes.scoreboard();
}

export function routeHelpers(ctx: RegistryContext, mode: string): string[] {
  return ctx.lanes.routeHelpers(mode);
}

export function revertLane(ctx: RegistryContext, id: string, options: { force?: boolean } = {}): { laneId: string; restored: number; skipped: string[] } {
  const lane = ctx.store.getLane(id);
  if (!lane) throw new Error("Lane not found.");
  const workspace = ctx.store.getWorkspace(lane.workspaceId);
  if (!workspace) throw new Error("Workspace not found.");
  const checkpoints = ctx.store.listRunCheckpoints(lane.id);
  if (checkpoints.length === 0) throw new Error("This lane has no merged changes to revert.");
  const conflict = checkpoints.find((checkpoint) => {
    const full = checkpointPath(workspace.path, checkpoint.path);
    const current = readMaybe(full);
    return current !== checkpoint.after;
  });
  if (conflict && !options.force) throw new Error(`Revert stopped: ${conflict.path} changed after the merge. Use force to overwrite it.`);
  let restored = 0;
  const skipped: string[] = [];
  for (const checkpoint of checkpoints) {
    const full = checkpointPath(workspace.path, checkpoint.path);
    try {
      refuseNonUtf8(full, checkpoint.path);
      if (checkpoint.existed && checkpoint.before !== null) writeFileSync(full, checkpoint.before, "utf8");
      else if (existsSync(full)) rmSync(full, { force: true });
      restored++;
      ctx.store.markCheckpointReverted(checkpoint.id);
    } catch (error) {
      skipped.push(`${checkpoint.path}: ${error instanceof Error ? error.message : String(error)}`);
    }
  }
  ctx.audit("lane.reverted", `Reverted ${restored} file change(s) from lane ${id}`, { data: { laneId: id, restored, skipped } });
  return { laneId: id, restored, skipped };
}

export function listConnectors(ctx: RegistryContext): ConnectorRecord[] {
  const overrides = readJson<Record<string, boolean>>(ctx, "connector_overrides", {});
  return defaultConnectors(ctx.store).map((connector) => ({
    ...connector,
    enabled: overrides[connector.id] ?? connector.enabled,
  }));
}

export function toggleConnector(ctx: RegistryContext, id: string, enabled: boolean): ConnectorRecord[] {
  const connector = listConnectors(ctx).find((c) => c.id === id);
  if (!connector) throw new Error("Connector not found.");
  if (enabled && connector.status === "unavailable") {
    throw new Error("This connector is unavailable on this machine.");
  }
  if (enabled && connector.kind === "account") {
    throw new Error("Connecting an account needs credentials. Use the connector setup when it is available; this alpha only stores the record.");
  }
  if (enabled && connector.status !== "connected") {
    ctx.audit("connector.toggle_unavailable", `Switch-on refused for connector ${id}: no live transport`, {});
    throw new Error(`Cannot switch on ${connector.name}: live transport is not available in this version. The connector record is kept as declared only.`);
  }
  const overrides = readJson<Record<string, boolean>>(ctx, "connector_overrides", {});
  overrides[id] = enabled;
  ctx.store.setMeta("connector_overrides", JSON.stringify(overrides));
  ctx.audit("connector.toggle", `${enabled ? "Enabled" : "Disabled"} connector ${id}`, {});
  return listConnectors(ctx);
}

export function addConnector(ctx: RegistryContext, input: { name: string; kind: ConnectorRecord["kind"]; note?: string }): ConnectorRecord[] {
  const name = input.name.trim();
  if (!name) throw new Error("A connector needs a name.");
  const custom = readJson<ConnectorRecord[]>(ctx, "connectors", []);
  const record: ConnectorRecord = {
    id: newId("conn"),
    name,
    kind: input.kind,
    enabled: false,
    status: input.kind === "mcp" || input.kind === "channel" ? "not-configured" : "experimental",
    scopes: [],
    note: input.note ?? "Declared by the owner. Not configured or proved yet.",
    sharedWith: [],
  };
  custom.push(record);
  ctx.store.setMeta("connectors", JSON.stringify(custom));
  ctx.audit("connector.add", `Declared connector "${name}"`, {});
  return listConnectors(ctx);
}

export function listDevices(ctx: RegistryContext): DeviceRecord[] {
  const devices = defaultDevices(ctx.store);
  return devices.map((device) => ({ ...device }));
}

export function saveDevices(ctx: RegistryContext, devices: DeviceRecord[]): void {
  ctx.store.setMeta("devices", JSON.stringify(devices));
}

function hashDeviceToken(token: string): string {
  return createHash("sha256").update(token, "utf8").digest("hex");
}

export function createPairing(ctx: RegistryContext, name: string, kind: DeviceRecord["kind"] = "phone"): { device: DeviceRecord; token: string; note: string } {
  const devices: DeviceShape[] = defaultDevices(ctx.store).map((d) => ({ ...d }));
  const token = randomBytes(24).toString("base64url");
  const device: DeviceShape = {
    id: newId("dev"),
    name: name.trim() || "Paired device",
    kind,
    scopes: ["view", "approve", "chat"],
    pairedAt: nowUnix(),
    revoked: false,
    tokenPreview: `${token.slice(0, 4)}…${token.slice(-4)}`,
    tokenHash: hashDeviceToken(token),
  };
  devices.push(device);
  saveDevices(ctx, devices);
  ctx.audit("device.pair", `Paired device ${device.name} (token hash stored)`, { data: { deviceId: device.id } });
  const { tokenHash: _hash, ...publicDevice } = device;
  return {
    device: publicDevice,
    token,
    note: "Device token created and stored as a SHA-256 hash. To use it from another device, set up Tailscale Serve, not Funnel. Faraday does not check or enforce who can reach it. A paired device can do nearly everything this computer can, including approving actions, changing settings and running commands, so pair only a device you trust as much as this computer. Save this token now; it will not be shown again.",
  };
}

export function verifyDeviceToken(ctx: RegistryContext, token: string): DeviceRecord | null {
  if (!token) return null;
  const suppliedHash = createHash("sha256").update(token, "utf8").digest();
  const devices = defaultDevices(ctx.store);
  for (const device of devices) {
    if (device.revoked || !device.tokenHash) continue;
    const storedHash = Buffer.from(device.tokenHash, "hex");
    if (storedHash.length !== suppliedHash.length) continue;
    if (timingSafeEqual(suppliedHash, storedHash)) {
      const { tokenHash: _hash, ...publicDevice } = device;
      return publicDevice;
    }
  }
  return null;
}

export function revokeDevice(ctx: RegistryContext, id: string): DeviceRecord[] {
  const devices = listDevices(ctx).map((device) => (device.id === id ? { ...device, revoked: true } : device));
  saveDevices(ctx, devices);
  ctx.audit("device.revoke", `Revoked device ${id}`, {});
  return devices;
}

export function readJson<T>(ctx: RegistryContext, key: string, fallback: T): T {
  const raw = ctx.store.getMeta(key);
  if (!raw) return fallback;
  try {
    return JSON.parse(raw) as T;
  } catch {
    return fallback;
  }
}

/** The service.registry namespace: runners, lanes, connectors and devices, with the context bound in. */
export function createRegistryApi(ctx: RegistryContext) {
  return {
    createRunner: bindCtx(ctx, createRunner),
    listRunners: bindCtx(ctx, listRunners),
    getRunner: bindCtx(ctx, getRunner),
    startRunner: bindCtx(ctx, startRunner),
    pauseRunner: bindCtx(ctx, pauseRunner),
    resumeRunner: bindCtx(ctx, resumeRunner),
    stopRunner: bindCtx(ctx, stopRunner),
    steerRunner: bindCtx(ctx, steerRunner),
    deleteRunner: bindCtx(ctx, deleteRunner),
    startLane: bindCtx(ctx, startLane),
    runLanes: bindCtx(ctx, runLanes),
    listLanes: bindCtx(ctx, listLanes),
    getLane: bindCtx(ctx, getLane),
    mergeLane: bindCtx(ctx, mergeLane),
    rejectLane: bindCtx(ctx, rejectLane),
    revertLane: bindCtx(ctx, revertLane),
    helperScoreboard: bindCtx(ctx, helperScoreboard),
    routeHelpers: bindCtx(ctx, routeHelpers),
    listConnectors: bindCtx(ctx, listConnectors),
    toggleConnector: bindCtx(ctx, toggleConnector),
    addConnector: bindCtx(ctx, addConnector),
    listDevices: bindCtx(ctx, listDevices),
    createPairing: bindCtx(ctx, createPairing),
    verifyDeviceToken: bindCtx(ctx, verifyDeviceToken),
    revokeDevice: bindCtx(ctx, revokeDevice),
  };
}
