import { policyOf, screenStoredText } from "./fenceFloor.ts";
import { defaultDevices } from "./catalog.ts";
import type { ConfigStore } from "./config.ts";
import type { RunMode, SkillRecord, SkillScope } from "@faraday/protocol";
import { newId, nowUnix } from "@faraday/protocol";
import type { Store } from "./store.ts";
import { BUILTIN_SKILLS, bindCtx } from "./serviceTypes.ts";

export interface SkillsContext {
  readonly store: Store;
  readonly config: ConfigStore;
  audit: (kind: string, summary: string, options?: { sessionId?: string; runId?: string; data?: Record<string, unknown> }) => unknown;
}

export function seedBuiltin(ctx: SkillsContext): void {
  if (ctx.store.listSkills().length === 0) {
    for (const skill of BUILTIN_SKILLS) {
      ctx.store.addSkill({
        id: newId("skill"),
        name: skill.name,
        description: skill.description,
        body: skill.body,
        origin: "builtin",
        status: skill.status,
        version: 1,
        enabled: true,
        autoLoad: true,
        createdAt: nowUnix(),
      });
    }
  }
  defaultDevices(ctx.store);
}

export function screenSkillText(ctx: SkillsContext, text: string): void {
  const fence = screenStoredText(policyOf(ctx.config.config.privacy), text);
  if (fence.blocked) throw new Error(`This skill looks like it contains a secret or private keyword and was not saved: ${fence.reason}`);
}

export function skillApplies(skill: SkillRecord, mode: RunMode, agentId: string, workspaceId: string): boolean {
  const scope = skill.appliesTo;
  if (!scope) return true;
  if (Array.isArray(scope.modes) && scope.modes.length > 0 && !scope.modes.includes(mode)) return false;
  if (Array.isArray(scope.agents) && scope.agents.length > 0 && !scope.agents.includes(agentId)) return false;
  if (Array.isArray(scope.workspaces) && scope.workspaces.length > 0 && !scope.workspaces.includes(workspaceId)) return false;
  return true;
}

export function createSkill(ctx: SkillsContext, input: { name: string; description: string; body: string; appliesTo?: SkillScope; autoLoad?: boolean }): SkillRecord {
  const name = input.name.trim().toLowerCase().replace(/[^a-z0-9-]/g, "-").replace(/-+/g, "-");
  if (!name) throw new Error("A skill needs a name.");
  if (ctx.store.listSkills().some((skill) => skill.name === name)) throw new Error("A skill with this name already exists.");
  if (!input.body.trim()) throw new Error("A skill needs a body.");
  screenSkillText(ctx, `${input.name}\n${input.description}\n${input.body}`);
  const skill: SkillRecord = {
    id: newId("skill"),
    name,
    description: input.description.trim(),
    body: input.body,
    origin: "local",
    status: "draft",
    version: 1,
    enabled: true,
    autoLoad: input.autoLoad !== false,
    appliesTo: input.appliesTo,
    createdAt: nowUnix(),
  };
  ctx.store.addSkill(skill);
  ctx.audit("skill.create", `Created draft skill ${name}`, {});
  return skill;
}

export function updateSkill(
  ctx: SkillsContext,
  id: string,
  patch: { description?: string; body?: string; enabled?: boolean; autoLoad?: boolean; appliesTo?: SkillScope },
): SkillRecord {
  const skill = ctx.store.getSkill(id);
  if (!skill) throw new Error("Skill not found.");
  const description = typeof patch.description === "string" ? patch.description.trim() : skill.description;
  const body = typeof patch.body === "string" ? patch.body : skill.body;
  if (!description) throw new Error("A skill needs a description.");
  if (!body.trim()) throw new Error("A skill needs a body.");
  const contentChanged = description !== skill.description || body !== skill.body;
  if (contentChanged) screenSkillText(ctx, `${skill.name}\n${description}\n${body}`);
  const updated = ctx.store.updateSkill(id, {
    description,
    body,
    enabled: typeof patch.enabled === "boolean" ? patch.enabled : skill.enabled,
    autoLoad: typeof patch.autoLoad === "boolean" ? patch.autoLoad : skill.autoLoad,
    appliesTo: patch.appliesTo !== undefined ? patch.appliesTo : skill.appliesTo,
    ...(contentChanged ? { status: "draft" as const, version: skill.version + 1 } : {}),
  });
  if (!updated) throw new Error("Skill not found.");
  ctx.audit("skill.update", `Updated skill ${skill.name}${contentChanged ? " (needs retest)" : ""}`, { data: { skillId: id, contentChanged } });
  return updated;
}

export function importSkill(ctx: SkillsContext, markdown: string): SkillRecord {
  const raw = markdown.replace(/\r\n/g, "\n").trim();
  if (!raw) throw new Error("Paste a skill in Markdown first.");
  let name = "";
  let description = "";
  let body = raw;
  const front = /^---\n([\s\S]*?)\n---\n?([\s\S]*)$/.exec(raw);
  if (front) {
    for (const line of front[1].split("\n")) {
      const match = /^([a-zA-Z_-]+):\s*(.*)$/.exec(line.trim());
      if (!match) continue;
      if (match[1].toLowerCase() === "name") name = match[2].trim();
      if (match[1].toLowerCase() === "description") description = match[2].trim();
    }
    body = front[2].trim();
  }
  const heading = /^#\s+(.+)$/m.exec(body);
  if (!name && heading) name = heading[1].trim();
  if (!name) throw new Error("A skill needs a name in front matter or a # heading.");
  if (!description) {
    const paragraph = body.split(/\n\s*\n/).map((p) => p.trim()).find((p) => p && !p.startsWith("#"));
    description = paragraph ? paragraph.slice(0, 160) : "Imported skill";
  }
  return createSkill(ctx, { name, description, body });
}

export function exportSkill(ctx: SkillsContext, id: string): string {
  const skill = ctx.store.getSkill(id);
  if (!skill) throw new Error("Skill not found.");
  return `---\nname: ${skill.name}\ndescription: ${skill.description}\nversion: ${skill.version}\nstatus: ${skill.status}\n---\n\n${skill.body.trim()}\n`;
}

export function testSkill(ctx: SkillsContext, id: string): SkillRecord {
  const skill = ctx.store.getSkill(id);
  if (!skill) throw new Error("Skill not found.");
  const ok = skill.body.trim().length >= 20 && /^#\s/.test(skill.body.trim()) && skill.description.trim().length >= 4;
  if (!ok) throw new Error("Skill test failed: add a heading (# ...), a description and at least 20 characters of body.");
  const tested = ctx.store.updateSkill(id, { status: "tested", version: skill.version + 1 });
  ctx.audit("skill.tested", `Skill test passed for ${skill.name}`, {});
  return tested ?? skill;
}

export function activateSkill(ctx: SkillsContext, id: string): SkillRecord {
  const skill = ctx.store.getSkill(id);
  if (!skill) throw new Error("Skill not found.");
  if (skill.status !== "tested" && skill.status !== "active") {
    throw new Error("A skill must pass its test before it can be active.");
  }
  const active = ctx.store.updateSkill(id, { status: "active", enabled: true });
  ctx.audit("skill.activate", `Activated skill ${skill.name}`, {});
  return active ?? skill;
}

export function retireSkill(ctx: SkillsContext, id: string): SkillRecord {
  const skill = ctx.store.getSkill(id);
  if (!skill) throw new Error("Skill not found.");
  const retired = ctx.store.updateSkill(id, { status: "retired" });
  ctx.audit("skill.retire", `Retired skill ${skill.name}`, {});
  return retired ?? skill;
}

export function markSkillUsed(ctx: SkillsContext, name: string): void {
  const skill = ctx.store.listSkills().find((s) => s.name === name);
  if (skill) ctx.store.updateSkill(skill.id, { lastUsedAt: nowUnix() });
}

/** The service.skills namespace: each method is the module function above with the context bound in. */
export function createSkillsApi(ctx: SkillsContext) {
  return {
    createSkill: bindCtx(ctx, createSkill),
    updateSkill: bindCtx(ctx, updateSkill),
    importSkill: bindCtx(ctx, importSkill),
    exportSkill: bindCtx(ctx, exportSkill),
    testSkill: bindCtx(ctx, testSkill),
    activateSkill: bindCtx(ctx, activateSkill),
    retireSkill: bindCtx(ctx, retireSkill),
    markSkillUsed: bindCtx(ctx, markSkillUsed),
  };
}
