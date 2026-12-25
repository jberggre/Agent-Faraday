import test from "node:test";
import assert from "node:assert/strict";
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { ConfigStore, defaultAgents, defaultConfig } from "../packages/kernel/src/config.ts";
import { planDefaultsMigration } from "../packages/kernel/src/agentsMigration.ts";

interface Seeded {
  root: string;
  configDir: string;
  agentsPath: string;
  cleanup: () => void;
}

// Seeds all four config files so that load() never falls into save() and rewrites agents.json.
function seed(agentsText: string): Seeded {
  const root = mkdtempSync(join(tmpdir(), "faraday-agents-migration-"));
  const configDir = join(root, "data", "config");
  mkdirSync(configDir, { recursive: true });
  writeFileSync(join(configDir, "faraday.json"), JSON.stringify(defaultConfig(), null, 2));
  writeFileSync(join(configDir, "models.json"), JSON.stringify(defaultConfig().models, null, 2));
  writeFileSync(join(configDir, "automations.json"), "{}\n");
  const agentsPath = join(configDir, "agents.json");
  writeFileSync(agentsPath, agentsText);
  return {
    root,
    configDir,
    agentsPath,
    cleanup: () => {
      chmodSync(configDir, 0o755);
      rmSync(root, { recursive: true, force: true });
    },
  };
}

interface Role {
  id: string;
  name: string;
  mandate: string;
  modelRoute: string;
  tools: string[];
  skills: string[];
  maxSteps: number;
  escalation: string;
  jobs: string[];
}

// The owner's saved roles as an install from before the defaults change would hold them.
function legacyRoles(): Role[] {
  const roles = JSON.parse(JSON.stringify(defaultAgents())) as Role[];
  for (const role of roles) {
    role.tools = role.tools.filter((tool) => tool !== "fs_outline" && tool !== "fs_read_range");
  }
  roles.push({
    id: "scribe",
    name: "Scribe",
    mandate: "Keep the owner's notes tidy.",
    modelRoute: "fast",
    tools: ["fs_read"],
    skills: [],
    maxSteps: 3,
    escalation: "owner",
    jobs: ["notes"],
  });
  return roles;
}

function roleById(roles: Role[], id: string): Role {
  const found = roles.find((role) => role.id === id);
  assert.ok(found, `role ${id} present`);
  return found;
}

function stampPath(configDir: string): string {
  return join(configDir, "defaults-version.json");
}

function readStamp(configDir: string): { defaultsVersion: number; undone: boolean } {
  return JSON.parse(readFileSync(stampPath(configDir), "utf8"));
}

function backupsIn(configDir: string): string[] {
  return readdirSync(configDir).filter((name) => name.startsWith("agents.json.bak-before-defaults-"));
}

test("an unmodified old agents.json gains the read-only tools for built-in roles", () => {
  const seeded = seed(JSON.stringify(legacyRoles(), null, 2));
  try {
    const store = new ConfigStore(join(seeded.root, "data"));
    for (const id of ["front-desk", "builder", "architect", "reviewer"]) {
      const tools = roleById(store.agents as Role[], id).tools;
      assert.ok(tools.includes("fs_outline"), `${id} has fs_outline`);
      assert.ok(tools.includes("fs_read_range"), `${id} has fs_read_range`);
    }
    assert.deepEqual(readStamp(seeded.configDir), { defaultsVersion: 2, undone: false });
  } finally {
    seeded.cleanup();
  }
});

test("a role that already has a tool is unchanged for that tool", () => {
  const roles = legacyRoles();
  roleById(roles, "front-desk").tools.push("fs_outline");
  const before = roleById(roles, "front-desk").tools.slice();
  const seeded = seed(JSON.stringify(roles, null, 2));
  try {
    const store = new ConfigStore(join(seeded.root, "data"));
    const tools = roleById(store.agents as Role[], "front-desk").tools;
    assert.deepEqual(tools, [...before, "fs_read_range"]);
    assert.equal(tools.filter((tool) => tool === "fs_outline").length, 1);
  } finally {
    seeded.cleanup();
  }
});

test("a custom role is never touched", () => {
  const roles = legacyRoles();
  const scribe = JSON.stringify(roleById(roles, "scribe"));
  const seeded = seed(JSON.stringify(roles, null, 2));
  try {
    const store = new ConfigStore(join(seeded.root, "data"));
    assert.equal(JSON.stringify(roleById(store.agents as Role[], "scribe")), scribe);
  } finally {
    seeded.cleanup();
  }
});

test("write tools are never added, even when a built-in role lacks them", () => {
  const roles = legacyRoles();
  roleById(roles, "builder").tools = roleById(roles, "builder").tools.filter((tool) => tool !== "fs_edit_lines" && tool !== "fs_write");
  const seeded = seed(JSON.stringify(roles, null, 2));
  try {
    const store = new ConfigStore(join(seeded.root, "data"));
    for (const role of store.agents as Role[]) {
      assert.ok(!role.tools.includes("fs_edit_lines"), `${role.id} has no fs_edit_lines`);
      assert.ok(!role.tools.includes("fs_write"), `${role.id} has no fs_write`);
    }
    const builder = roleById(store.agents as Role[], "builder");
    assert.ok(builder.tools.includes("fs_patch"), "fs_patch was already in the saved list and stays");
  } finally {
    seeded.cleanup();
  }
});

test("the migration planner refuses a write tool even if a table names one", () => {
  const roles = defaultAgents();
  const stripped = roles.map((role) => ({ ...role, tools: role.tools.filter((tool) => tool !== "fs_edit_lines") }));
  const plan = planDefaultsMigration(stripped, 0, defaultAgents(), { 1: ["fs_edit_lines", "fs_outline"] }, 1);
  assert.ok(plan.agents.every((role) => !role.tools.includes("fs_edit_lines")));
  assert.ok(plan.agents.some((role) => role.tools.includes("fs_outline")));
});

test("running the loader a second time leaves agents.json byte-identical", () => {
  const seeded = seed(JSON.stringify(legacyRoles(), null, 2));
  try {
    const dataDir = join(seeded.root, "data");
    new ConfigStore(dataDir);
    const agentsFirst = readFileSync(seeded.agentsPath);
    const stampFirst = readFileSync(stampPath(seeded.configDir));
    new ConfigStore(dataDir);
    assert.ok(agentsFirst.equals(readFileSync(seeded.agentsPath)));
    assert.ok(stampFirst.equals(readFileSync(stampPath(seeded.configDir))));
    assert.equal(backupsIn(seeded.configDir).length, 1);
  } finally {
    seeded.cleanup();
  }
});

test("the backup exists and equals the original bytes", () => {
  const original = JSON.stringify(legacyRoles(), null, 2);
  const seeded = seed(original);
  try {
    new ConfigStore(join(seeded.root, "data"));
    const backups = backupsIn(seeded.configDir);
    assert.equal(backups.length, 1);
    assert.match(backups[0], /^agents\.json\.bak-before-defaults-v2-/);
    assert.equal(readFileSync(join(seeded.configDir, backups[0]), "utf8"), original);
  } finally {
    seeded.cleanup();
  }
});

test("undo restores the exact original bytes and stays undone on the next load", () => {
  const original = JSON.stringify(legacyRoles(), null, 2);
  const seeded = seed(original);
  try {
    const dataDir = join(seeded.root, "data");
    const store = new ConfigStore(dataDir);
    assert.ok(store.pendingMigrationNote());
    assert.equal(store.undoDefaultsMigration(), true);
    assert.equal(readFileSync(seeded.agentsPath, "utf8"), original);
    assert.equal(store.pendingMigrationNote(), null);

    const again = new ConfigStore(dataDir);
    assert.equal(readFileSync(seeded.agentsPath, "utf8"), original);
    assert.equal(backupsIn(seeded.configDir).length, 1);
    assert.ok(!roleById(again.agents as Role[], "front-desk").tools.includes("fs_outline"));
    assert.deepEqual(readStamp(seeded.configDir), { defaultsVersion: 2, undone: true });
  } finally {
    seeded.cleanup();
  }
});

test("a file already at the current defaults version is untouched and gets no backup", () => {
  const original = JSON.stringify(legacyRoles(), null, 2);
  const seeded = seed(original);
  const stamp = JSON.stringify({ defaultsVersion: 2, undone: false }, null, 2);
  writeFileSync(stampPath(seeded.configDir), stamp);
  try {
    const store = new ConfigStore(join(seeded.root, "data"));
    assert.equal(readFileSync(seeded.agentsPath, "utf8"), original);
    assert.equal(readFileSync(stampPath(seeded.configDir), "utf8"), stamp);
    assert.equal(backupsIn(seeded.configDir).length, 0);
    assert.equal(store.pendingMigrationNote(), null);
    assert.ok(!roleById(store.agents as Role[], "front-desk").tools.includes("fs_outline"));
  } finally {
    seeded.cleanup();
  }
});

test("an invalid agents.json is left alone: no crash, no backup", () => {
  const broken = "{ this is not json";
  const seeded = seed(broken);
  try {
    const store = new ConfigStore(join(seeded.root, "data"));
    assert.equal(readFileSync(seeded.agentsPath, "utf8"), broken);
    assert.equal(backupsIn(seeded.configDir).length, 0);
    assert.equal(store.agents.length, defaultAgents().length);
  } finally {
    seeded.cleanup();
  }
});

// Root can write to a read-only folder, so this says nothing there.
test("a read-only config directory leaves the file unmigrated", { skip: process.getuid?.() === 0 }, () => {
  const original = JSON.stringify(legacyRoles(), null, 2);
  const seeded = seed(original);
  try {
    chmodSync(seeded.configDir, 0o555);
    const store = new ConfigStore(join(seeded.root, "data"));
    assert.equal(readFileSync(seeded.agentsPath, "utf8"), original);
    assert.equal(backupsIn(seeded.configDir).length, 0);
    assert.equal(store.pendingMigrationNote(), null);
    assert.ok(!roleById(store.agents as Role[], "front-desk").tools.includes("fs_outline"));
  } finally {
    seeded.cleanup();
  }
});

test("a tool the owner removed after migration is not added back", () => {
  const seeded = seed(JSON.stringify(legacyRoles(), null, 2));
  try {
    const dataDir = join(seeded.root, "data");
    const store = new ConfigStore(dataDir);
    const frontDesk = roleById(store.agents as Role[], "front-desk");
    frontDesk.tools = frontDesk.tools.filter((tool) => tool !== "fs_outline");
    store.save();
    const later = new ConfigStore(dataDir);
    assert.ok(!roleById(later.agents as Role[], "front-desk").tools.includes("fs_outline"));
  } finally {
    seeded.cleanup();
  }
});

test("the pending note lists what was added until it is acknowledged", () => {
  const seeded = seed(JSON.stringify(legacyRoles(), null, 2));
  try {
    const dataDir = join(seeded.root, "data");
    const store = new ConfigStore(dataDir);
    const note = store.pendingMigrationNote();
    assert.ok(note);
    assert.equal(note.version, 2);
    assert.ok(existsSync(note.backupPath));
    const frontDesk = note.added.find((entry) => entry.role === "front-desk");
    assert.deepEqual(frontDesk?.tools, ["fs_outline", "fs_read_range"]);
    assert.ok(!note.added.some((entry) => entry.role === "scribe"));

    store.acknowledgeMigrationNote();
    assert.equal(store.pendingMigrationNote(), null);
    const later = new ConfigStore(dataDir);
    assert.equal(later.pendingMigrationNote(), null);
  } finally {
    seeded.cleanup();
  }
});

test("agents.json stays a bare array after migration, so an older reader still accepts it", () => {
  const seeded = seed(JSON.stringify(legacyRoles(), null, 2));
  try {
    new ConfigStore(join(seeded.root, "data"));
    const parsed: unknown = JSON.parse(readFileSync(seeded.agentsPath, "utf8"));
    assert.ok(Array.isArray(parsed));
    const frontDesk = (parsed as Role[]).find((role) => role.id === "front-desk");
    assert.ok(frontDesk?.tools.includes("fs_outline"));
  } finally {
    seeded.cleanup();
  }
});

test("a fresh install writes a bare agents.json and a current defaults version", () => {
  const root = mkdtempSync(join(tmpdir(), "faraday-agents-fresh-"));
  try {
    const dataDir = join(root, "data");
    const store = new ConfigStore(dataDir);
    const configDir = join(dataDir, "config");
    assert.ok(Array.isArray(JSON.parse(readFileSync(join(configDir, "agents.json"), "utf8"))));
    assert.deepEqual(readStamp(configDir), { defaultsVersion: 2, undone: false });
    assert.equal(store.pendingMigrationNote(), null);
    assert.equal(backupsIn(configDir).length, 0);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("a corrupt defaults-version.json counts as version 0", () => {
  const seeded = seed(JSON.stringify(legacyRoles(), null, 2));
  try {
    writeFileSync(stampPath(seeded.configDir), "{ not json");
    const store = new ConfigStore(join(seeded.root, "data"));
    assert.ok(roleById(store.agents as Role[], "front-desk").tools.includes("fs_outline"));
    assert.deepEqual(readStamp(seeded.configDir), { defaultsVersion: 2, undone: false });
  } finally {
    seeded.cleanup();
  }
});

test("a missing faraday.json does not rewrite agents.json and the custom role survives", () => {
  const seeded = seed(JSON.stringify(legacyRoles(), null, 2));
  try {
    rmSync(join(seeded.configDir, "faraday.json"));
    const store = new ConfigStore(join(seeded.root, "data"));
    assert.ok(roleById(store.agents as Role[], "scribe"));
    const onDisk = JSON.parse(readFileSync(seeded.agentsPath, "utf8")) as Role[];
    assert.deepEqual(roleById(onDisk, "scribe").tools, ["fs_read"]);
    assert.ok(existsSync(join(seeded.configDir, "faraday.json")));
  } finally {
    seeded.cleanup();
  }
});

test("an already stamped agents.json keeps its exact bytes when faraday.json is missing", () => {
  const original = JSON.stringify(legacyRoles(), null, 2);
  const seeded = seed(original);
  try {
    writeFileSync(stampPath(seeded.configDir), JSON.stringify({ defaultsVersion: 2, undone: false }, null, 2));
    rmSync(join(seeded.configDir, "faraday.json"));
    new ConfigStore(join(seeded.root, "data"));
    assert.equal(readFileSync(seeded.agentsPath, "utf8"), original);
    assert.ok(existsSync(join(seeded.configDir, "faraday.json")));
  } finally {
    seeded.cleanup();
  }
});
