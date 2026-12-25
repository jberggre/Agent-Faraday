// Capability Passports: what has been proven on this machine, for which version,
// with which evidence. A version change lapses the proof. Routing reads these.

import { accessSync, constants, existsSync, readFileSync, readdirSync, realpathSync, statSync, writeFileSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { delimiter, join } from "node:path";
import { arch, platform, release } from "node:os";
import { createHash } from "node:crypto";
import type { HelperInfo, Passport } from "@faraday/protocol";
import type { Store } from "./store.ts";
import { HELPER_ADAPTERS, getHelperAdapter } from "./helperRegistry.ts";

export function environmentLabel(): string {
  return `${platform()}-${release()}-${arch()}`;
}

export function evidenceHash(text: string): string {
  return createHash("sha256").update(text).digest("hex").slice(0, 16);
}

export class PassportStore {
  readonly store: Store;

  constructor(store: Store) {
    this.store = store;
  }

  list(): Passport[] {
    const raw = this.store.getMeta("passports");
    if (!raw) return [];
    try {
      const parsed = JSON.parse(raw) as Passport[];
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  }

  get(subjectType: Passport["subjectType"], subjectId: string): Passport | undefined {
    return this.list().find((p) => p.subjectType === subjectType && p.subjectId === subjectId);
  }

  upsert(passport: Passport): Passport {
    const list = this.list().filter(
      (p) => !(p.subjectType === passport.subjectType && p.subjectId === passport.subjectId),
    );
    list.push(passport);
    this.store.setMeta("passports", JSON.stringify(list));
    return passport;
  }

  prove(subjectType: Passport["subjectType"], subjectId: string, options: { version: string; proofCommand: string; evidence: string; reason?: string }): Passport {
    return this.upsert({
      subjectType,
      subjectId,
      version: options.version,
      environment: environmentLabel(),
      proofCommand: options.proofCommand,
      evidenceHash: evidenceHash(options.evidence),
      provedAt: Math.floor(Date.now() / 1000),
      status: "proven",
      reason: options.reason,
    });
  }

  lapse(subjectType: Passport["subjectType"], subjectId: string, reason: string): Passport {
    const current = this.get(subjectType, subjectId);
    return this.upsert({
      subjectType,
      subjectId,
      version: current?.version ?? "unknown",
      environment: environmentLabel(),
      proofCommand: current?.proofCommand ?? "",
      evidenceHash: current?.evidenceHash,
      provedAt: current?.provedAt,
      status: "lapsed",
      reason,
    });
  }
}

interface HelperCandidate {
  id: string;
  name: string;
  command: string;
  kind: HelperInfo["kind"];
  jobFit: string[];
  note: string;
}

export const HELPER_CANDIDATES: HelperCandidate[] = HELPER_ADAPTERS.map((adapter) => ({
  id: adapter.id,
  name: adapter.name,
  command: adapter.command,
  kind: adapter.kind,
  jobFit: adapter.jobFit,
  note: adapter.note,
}));

function pathDirs(): string[] {
  return (process.env.PATH ?? "").split(delimiter).filter(Boolean);
}

function findOnPath(command: string): string | null {
  if (!command) return null;
  for (const dir of pathDirs()) {
    const candidate = join(dir, command);
    try {
      accessSync(candidate, constants.X_OK);
      const stat = statSync(candidate);
      if (stat.isFile()) return candidate;
    } catch {
      // next
    }
  }
  return null;
}

// Asking every helper for its version took 6 s of an 8 s start, so the answer is
// remembered until the program file changes. Callers that are about to prove or
// use a helper pass `fresh` and ask it again.
function versionCacheFile(): string | null {
  return process.env.FARADAY_HOME ? join(process.env.FARADAY_HOME, "helper-versions.json") : null;
}

function cachedVersion(binary: string, fresh: boolean, mustAnswer: boolean): string | undefined {
  const file = versionCacheFile();
  if (!file) return commandVersion(binary);
  let key: string;
  try {
    const real = realpathSync(binary);
    const stat = statSync(real);
    key = `${binary}|${real}|${stat.size}|${stat.mtimeMs}`;
  } catch {
    return commandVersion(binary);
  }
  let cache: Record<string, string | null> = {};
  try {
    cache = JSON.parse(readFileSync(file, "utf8")) as Record<string, string | null>;
  } catch {
    // no cache yet
  }
  const known = cache[key];
  if (!fresh && known !== undefined && (known !== null || !mustAnswer)) return known ?? undefined;
  const version = commandVersion(binary);
  try {
    writeFileSync(file, JSON.stringify({ ...cache, [key]: version ?? null }));
  } catch {
    // a cache that cannot be written only costs time
  }
  return version;
}

function commandVersion(binary: string): string | undefined {
  try {
    const out = execFileSync(binary, ["--version"], {
      timeout: 1500,
      encoding: "utf8",
      stdio: ["ignore", "pipe", "ignore"],
    });
    return out.trim().split("\n")[0]?.slice(0, 120) || undefined;
  } catch {
    return undefined;
  }
}

export function detectHelpers(passports: PassportStore, fresh = false): HelperInfo[] {
  return HELPER_CANDIDATES.map((candidate) => {
    const adapter = getHelperAdapter(candidate.id);
    const blockedReason = adapter?.blockedReason;
    if (candidate.kind === "web") {
      const reviewProof: Passport = {
        subjectType: "helper",
        subjectId: candidate.id,
        version: "unconnected",
        environment: environmentLabel(),
        proofCommand: "",
        status: "unavailable",
        reason: blockedReason ?? "The web driver is not connected. It is experimental and cannot receive delegated data.",
      };
      return {
        id: candidate.id,
        name: candidate.name,
        command: candidate.command,
        installed: false,
        kind: candidate.kind,
        family: adapter?.family,
        jobFit: candidate.jobFit,
        strengths: adapter?.strengths,
        readOnly: adapter?.readOnly,
        blockedReason,
        reviewGuard: adapter?.reviewGuard,
        canDelegate: false,
        reviewProof,
        status: "unavailable",
        note: candidate.note,
      };
    }
    const binary = findOnPath(candidate.command);
    const existing = passports.get("helper", candidate.id);
    // Freebuff is never launched, and that includes asking it for its version: its
    // launcher starts the real program, and automated runs can strike the account.
    const version = binary && candidate.id !== "freebuff" ? cachedVersion(binary, fresh, existing?.status === "proven") : undefined;
    const expectedVersion = version ?? "not-installed";
    let reviewProof: Passport;
    if (blockedReason) {
      reviewProof = {
        subjectType: "helper",
        subjectId: candidate.id,
        version: expectedVersion,
        environment: environmentLabel(),
        proofCommand: "",
        status: "unavailable",
        reason: blockedReason,
      };
    } else if (!binary) {
      reviewProof = {
        subjectType: "helper",
        subjectId: candidate.id,
        version: "not-installed",
        environment: environmentLabel(),
        proofCommand: "",
        status: "unavailable",
        reason: `${candidate.command} is not installed on this machine.`,
      };
    } else if (existing && existing.status === "proven" && existing.version === expectedVersion) {
      reviewProof = existing;
    } else if (existing && existing.status === "proven" && existing.version !== expectedVersion) {
      reviewProof = passports.lapse("helper", candidate.id, `The helper version changed from ${existing.version} to ${expectedVersion}. Prove it again.`);
    } else {
      reviewProof = {
        subjectType: "helper",
        subjectId: candidate.id,
        version: expectedVersion,
        environment: environmentLabel(),
        proofCommand: "",
        status: "experimental",
        reason: "Detected on PATH, but no review-state proof has passed for this version.",
      };
    }
    const proven = !blockedReason && Boolean(binary) && reviewProof.status === "proven";
    return {
      id: candidate.id,
      name: candidate.name,
      command: candidate.command,
      installed: Boolean(binary),
      version,
      kind: candidate.kind,
      family: adapter?.family,
      jobFit: candidate.jobFit,
      strengths: adapter?.strengths,
      readOnly: adapter?.readOnly,
      blockedReason,
      reviewGuard: adapter?.reviewGuard,
      canDelegate: proven,
      reviewProof,
      status: blockedReason ? "unavailable" : binary ? (proven ? "available" : "experimental") : "unavailable",
      note: candidate.note,
    };
  });
}

export function countPathHelpers(): number {
  return HELPER_CANDIDATES.filter((c) => c.kind === "cli" && findOnPath(c.command)).length;
}

export function listFilesRecursive(dir: string, limit = 20): string[] {
  if (!existsSync(dir)) return [];
  const out: string[] = [];
  try {
    for (const name of readdirSync(dir).slice(0, limit)) out.push(name);
  } catch {
    // empty
  }
  return out;
}
