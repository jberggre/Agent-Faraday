// Four readable config files, one owner, validated updates.
// faraday.json: identity, privacy, defaults, spend, channels, preferences
// models.json: local model endpoint and hosted providers
// agents.json: the team roles and routing
// automations.json: goals link, budgets, quiet hours

import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { AgentRole, FarConfig, HarnessNumberKey, HarnessSettings, RouteName, UserPreferences } from "@faraday/protocol";
import { DEFAULT_HARNESS, HARNESS_NUMBER_LIMITS, defaultAccessForDepth, isAccessMode, isDepth, isRouteName, isRunMode, isThemeName } from "@faraday/protocol";
import {
  CURRENT_DEFAULTS_VERSION,
  parseAgentsFile,
  readDefaultsVersion,
  readMigrationNote,
  restoreMigrationBackup,
  runDefaultsMigration,
  serializeAgents,
  writeDefaultsVersion,
  writeMigrationNote,
  type AddedTools,
  type MigrationNote,
} from "./agentsMigration.ts";
import { DEFAULT_FAST_ENGINE, mergeFastEngine } from "./fastEngine.ts";
import { mergeThinking } from "./thinking.ts";
import { runPrivacyMigration } from "./privacyMigration.ts";

export interface ConfigSnapshot {
  files: Record<string, string>;
  config: FarConfig;
  agents: AgentRole[];
}

export function defaultPreferences(depth: FarConfig["identity"]["depth"]): UserPreferences {
  return {
    depth,
    access: defaultAccessForDepth(depth),
    route: "auto",
    theme: "nebula-dark",
    reducedMotion: false,
    tutor: depth !== "expert",
    companion: "nebula",
  };
}

export function defaultHarness(): HarnessSettings {
  return { ...DEFAULT_HARNESS };
}

function mergeHarness(raw: unknown, fallback: HarnessSettings): HarnessSettings {
  if (typeof raw !== "object" || raw === null) return fallback;
  const input = raw as Partial<HarnessSettings>;
  // Stored files are clamped to the shared limits so a hand-edited value cannot break the daemon.
  const num = (key: HarnessNumberKey): number => {
    const value = input[key];
    const limit = HARNESS_NUMBER_LIMITS[key];
    if (typeof value !== "number" || !Number.isFinite(value)) return fallback[key];
    const bounded = Math.max(limit.min, Math.min(limit.max, value));
    return limit.integer ? Math.floor(bounded) : bounded;
  };
  return {
    defaultMode: isRunMode(input.defaultMode) ? input.defaultMode : fallback.defaultMode,
    defaultRoute: isRouteName(input.defaultRoute) ? input.defaultRoute : fallback.defaultRoute,
    defaultAccess: isAccessMode(input.defaultAccess) ? input.defaultAccess : fallback.defaultAccess,
    maxSteps: num("maxSteps"),
    turnTimeoutMs: num("turnTimeoutMs"),
    checkinSeconds: num("checkinSeconds"),
    missionMaxTurns: num("missionMaxTurns"),
    missionMaxMinutes: num("missionMaxMinutes"),
    loopMaxIterations: num("loopMaxIterations"),
    loopMaxMinutes: num("loopMaxMinutes"),
    compactionThreshold: num("compactionThreshold"),
    helperConcurrency: num("helperConcurrency"),
    skillAutoLoad: typeof input.skillAutoLoad === "boolean" ? input.skillAutoLoad : fallback.skillAutoLoad,
    notifications: typeof input.notifications === "boolean" ? input.notifications : fallback.notifications,
    safetyCopy: typeof input.safetyCopy === "boolean" ? input.safetyCopy : fallback.safetyCopy,
  };
}

export function defaultConfig(): FarConfig {
  return {
    identity: { name: "Faraday", depth: "standard" },
    privacy: {
      checks: true,
      privateProjects: [],
      keywords: ["private", "confidential", "secret", "password", "passphrase", "api_key"],
    },
    defaults: { access: "ask", route: "auto", mode: "build" },
    models: {
      ollamaUrl: "http://127.0.0.1:11434",
      localModel: "gemma4:12b",
      localThinking: {},
      fastEngine: { ...DEFAULT_FAST_ENGINE },
      localContextWindow: 32_768,
      localTimeoutMs: 180_000,
      hostedTimeoutMs: 120_000,
      providers: [
        {
          id: "openai-compatible",
          label: "OpenAI-compatible endpoint",
          kind: "openai",
          baseUrl: "https://api.openai.com/v1",
          model: "gpt-4o-mini",
          apiKeyEnv: "OPENAI_API_KEY",
          private: false,
        },
        {
          id: "anthropic",
          label: "Anthropic",
          kind: "anthropic",
          baseUrl: "https://api.anthropic.com/v1",
          model: "claude-sonnet-4-5",
          apiKeyEnv: "ANTHROPIC_API_KEY",
          private: false,
        },
      ],
    },
    search: {
      provider: "duckduckgo",
      endpoint: "https://html.duckduckgo.com/html/",
    },
    spend: { monthlyCapUsd: 5, perRunCapUsd: 1 },
    channels: { telegramEnabled: false, ownerAllowlist: [] },
    harness: defaultHarness(),
    reach: { read: "computer", write: "ask", photos: false },
    preferences: defaultPreferences("standard"),
  };
}

export function defaultAgents(): AgentRole[] {
  return [
    {
      id: "front-desk",
      name: "Front Desk",
      mandate: "Understand the request, choose the right route and hand work to the right role.",
      modelRoute: "auto",
      tools: ["fs_list", "fs_read", "fs_read_range", "fs_outline", "fs_search", "web_fetch", "web_search", "memory_search", "memory_add", "remind", "schedule_task", "update_plan", "ask_owner", "git_status", "git_diff", "git_log", "harness_monitor", "delegate"],
      skills: ["plan-first"],
      maxSteps: 6,
      escalation: "builder",
      jobs: ["quick answer", "triage"],
    },
    {
      id: "builder",
      name: "Builder",
      mandate: "Make the smallest correct change, run the checks and show the evidence.",
      modelRoute: "auto",
      tools: ["fs_list", "fs_read", "fs_read_range", "fs_outline", "fs_search", "web_fetch", "web_search", "subagent", "delegate", "fs_patch", "fs_edit_lines", "fs_write", "run_command", "run_check", "run_background", "process", "memory_search", "memory_add", "remind", "schedule_task", "update_plan", "ask_owner", "git_status", "git_diff", "git_log", "browser_check", "harness_monitor"],
      skills: ["plan-first", "verify-change"],
      maxSteps: 40,
      escalation: "architect",
      jobs: ["build", "fix"],
    },
    {
      id: "architect",
      name: "Architect",
      mandate: "Decide structure, find root causes and propose measured designs. It does not edit files.",
      modelRoute: "deep",
      tools: ["fs_list", "fs_read", "fs_read_range", "fs_outline", "fs_search", "web_fetch", "web_search", "update_plan", "ask_owner", "git_status", "git_diff", "git_log", "delegate"],
      skills: ["design-review"],
      maxSteps: 10,
      escalation: "owner",
      jobs: ["design", "plan"],
    },
    {
      id: "reviewer",
      name: "Reviewer",
      mandate: "Review a change in a proven no-edit, no-shell state and report concrete risks.",
      modelRoute: "deep",
      tools: ["fs_list", "fs_read", "fs_read_range", "fs_outline", "fs_search", "git_status", "git_diff", "git_log"],
      skills: ["code-review"],
      maxSteps: 8,
      escalation: "owner",
      jobs: ["review"],
    },
    {
      id: "vision",
      name: "Vision",
      mandate: "Read an image and describe only what is visible.",
      modelRoute: "fast",
      tools: ["fs_read"],
      skills: [],
      maxSteps: 4,
      escalation: "architect",
      jobs: ["image"],
    },
    {
      id: "indexer",
      name: "Memory Indexer",
      mandate: "Turn text into searchable facts and documents with sources.",
      modelRoute: "fast",
      tools: ["memory_search"],
      skills: [],
      maxSteps: 4,
      escalation: "owner",
      jobs: ["memory"],
    },
  ];
}

export function agentsForJob(agents: AgentRole[], job: string): AgentRole[] {
  const match = agents.filter((agent) => agent.jobs.includes(job));
  return match.length > 0 ? match : agents.filter((agent) => agent.id === "builder");
}

function mergeConfig(raw: unknown, fallback: FarConfig): FarConfig {
  if (typeof raw !== "object" || raw === null) return fallback;
  const input = raw as Partial<FarConfig>;
  const depth = input.identity?.depth && isDepth(input.identity.depth) ? input.identity.depth : fallback.identity.depth;
  const basePrefs = defaultPreferences(depth);
  const prefsIn = (input.preferences ?? {}) as Partial<UserPreferences>;
  const preferences: UserPreferences = {
    depth,
    access: isAccessMode(prefsIn.access) ? prefsIn.access : basePrefs.access,
    route: isRouteName(prefsIn.route) ? prefsIn.route : basePrefs.route,
    theme: isThemeName(prefsIn.theme) ? prefsIn.theme : basePrefs.theme,
    reducedMotion: typeof prefsIn.reducedMotion === "boolean" ? prefsIn.reducedMotion : basePrefs.reducedMotion,
    tutor: typeof prefsIn.tutor === "boolean" ? prefsIn.tutor : basePrefs.tutor,
    companion:
      prefsIn.companion === "nebula" || prefsIn.companion === "sparky" || prefsIn.companion === "vesper"
        ? prefsIn.companion
        : "nebula",
  };
  return {
    identity: { name: input.identity?.name || fallback.identity.name, depth },
    privacy: {
      checks: typeof input.privacy?.checks === "boolean" ? input.privacy.checks : fallback.privacy.checks,
      privateProjects: Array.isArray(input.privacy?.privateProjects)
        ? input.privacy.privateProjects.filter((v): v is string => typeof v === "string")
        : fallback.privacy.privateProjects,
      keywords: Array.isArray(input.privacy?.keywords)
        ? input.privacy.keywords.filter((v): v is string => typeof v === "string")
        : fallback.privacy.keywords,
      ...(typeof input.privacy?.notice === "string" ? { notice: input.privacy.notice } : {}),
      ...(typeof input.privacy?.damaged === "string" ? { damaged: input.privacy.damaged } : {}),
    },
    defaults: {
      access: isAccessMode(input.defaults?.access) ? input.defaults.access : fallback.defaults.access,
      route: isRouteName(input.defaults?.route) ? input.defaults.route : fallback.defaults.route,
      mode:
        input.defaults?.mode === "build" ||
        input.defaults?.mode === "plan" ||
        input.defaults?.mode === "review" ||
        input.defaults?.mode === "ask" ||
        input.defaults?.mode === "research"
          ? input.defaults.mode
          : fallback.defaults.mode,
    },
    models: {
      ollamaUrl:
        typeof input.models?.ollamaUrl === "string" ? input.models.ollamaUrl : fallback.models.ollamaUrl,
      localModel:
        typeof input.models?.localModel === "string" ? input.models.localModel : fallback.models.localModel,
      localThinking: mergeThinking(fallback.models.localThinking, input.models?.localThinking),
      fastEngine: mergeFastEngine(fallback.models.fastEngine, input.models?.fastEngine),
      localContextWindow:
        typeof input.models?.localContextWindow === "number" && input.models.localContextWindow >= 2048
          ? Math.min(1_048_576, Math.floor(input.models.localContextWindow))
          : fallback.models.localContextWindow,
      localTimeoutMs:
        typeof input.models?.localTimeoutMs === "number" && input.models.localTimeoutMs >= 5000
          ? Math.min(1_800_000, Math.floor(input.models.localTimeoutMs))
          : fallback.models.localTimeoutMs,
      hostedTimeoutMs:
        typeof input.models?.hostedTimeoutMs === "number" && input.models.hostedTimeoutMs >= 5000
          ? Math.min(1_800_000, Math.floor(input.models.hostedTimeoutMs))
          : fallback.models.hostedTimeoutMs,
      providers: Array.isArray(input.models?.providers)
        ? input.models.providers.filter(
            (p) =>
              p &&
              typeof p === "object" &&
              typeof p.id === "string" &&
              (p.kind === "openai" || p.kind === "anthropic") &&
              typeof p.baseUrl === "string" &&
              typeof p.model === "string" &&
              typeof p.apiKeyEnv === "string" &&
              (p.secretId === undefined || typeof p.secretId === "string"),
          )
        : fallback.models.providers,
    },
    search: {
      provider:
        input.search?.provider === "duckduckgo" || input.search?.provider === "searxng" || input.search?.provider === "none"
          ? input.search.provider
          : fallback.search.provider,
      endpoint: typeof input.search?.endpoint === "string" ? input.search.endpoint : fallback.search.endpoint,
    },
    spend: {
      monthlyCapUsd: typeof input.spend?.monthlyCapUsd === "number" ? input.spend.monthlyCapUsd : fallback.spend.monthlyCapUsd,
      perRunCapUsd: typeof input.spend?.perRunCapUsd === "number" ? input.spend.perRunCapUsd : fallback.spend.perRunCapUsd,
    },
    channels: {
      telegramEnabled:
        typeof input.channels?.telegramEnabled === "boolean"
          ? input.channels.telegramEnabled
          : fallback.channels.telegramEnabled,
      ownerAllowlist: Array.isArray(input.channels?.ownerAllowlist)
        ? input.channels.ownerAllowlist.filter((v): v is string => typeof v === "string")
        : fallback.channels.ownerAllowlist,
    },
    harness: mergeHarness(input.harness, fallback.harness),
    // A value that is not understood gets the stricter choice.
    reach: {
      read: input.reach?.read === undefined ? fallback.reach.read : input.reach.read === "computer" ? "computer" : "project",
      write: input.reach?.write === undefined ? fallback.reach.write : input.reach.write === "ask" ? "ask" : "project",
      photos: input.reach?.photos === true,
    },
    preferences,
  };
}

const isObject = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value);
const isList = (value: unknown): boolean => value === undefined || (Array.isArray(value) && value.every((entry) => typeof entry === "string"));

// Whether a settings file can be used as it stands. A privacy setting of the wrong kind would be dropped, so it counts.
const USABLE: Record<string, (text: string) => boolean> = {
  "faraday.json": (text) => {
    const raw: unknown = JSON.parse(text);
    if (!isObject(raw)) return false;
    const privacy = raw.privacy === undefined ? {} : raw.privacy;
    return isObject(privacy) && ["boolean", "undefined"].includes(typeof privacy.checks) && isList(privacy.privateProjects) && isList(privacy.keywords);
  },
  "models.json": (text) => isObject(JSON.parse(text)),
  "agents.json": (text) => Boolean(parseAgentsFile(text)?.length),
};

/** What stands in for a damaged faraday.json: the careful choice everywhere, with the privacy lists from their second copy. */
function lockedDown(kept: string, secondCopy: string): FarConfig {
  const config = defaultConfig();
  try {
    const { privacy } = JSON.parse(readFileSync(secondCopy, "utf8")) as { privacy?: unknown };
    const saved = mergeConfig({ privacy }, config).privacy;
    config.privacy.privateProjects = saved.privateProjects;
    config.privacy.keywords = [...new Set([...config.privacy.keywords, ...saved.keywords])];
  } catch {
    // No readable second copy. Everything is private anyway.
  }
  config.privacy.damaged = kept;
  config.privacy.notice = `The settings file faraday.json was damaged. It is kept in Faraday's config folder as ${kept}, and your settings are back to their defaults. Until you save your privacy settings again, every project stays on this computer. To get your old settings back instead, stop Faraday, repair that file and rename it to faraday.json.`;
  config.reach = { read: "project", write: "ask", photos: false };
  return config;
}

export class ConfigStore {
  readonly dataDir: string;
  readonly configDir: string;
  config: FarConfig;
  agents: AgentRole[];
  defaultsVersion: number = CURRENT_DEFAULTS_VERSION;
  private defaultsUndone = false;
  /** Files set aside since the start, under their new names. */
  readonly keptAside: string[] = [];
  private migrationNote: MigrationNote | null = null;

  constructor(dataDir: string) {
    this.dataDir = dataDir;
    this.configDir = join(dataDir, "config");
    mkdirSync(this.configDir, { recursive: true });
    this.config = defaultConfig();
    this.agents = defaultAgents();
    this.load();
  }

  private file(name: string): string {
    return join(this.configDir, name);
  }

  private damaged(name: string): boolean {
    const path = this.file(name);
    if (!existsSync(path)) return false;
    try {
      return !USABLE[name](readFileSync(path, "utf8"));
    } catch {
      return true;
    }
  }

  /** Moves a settings file that cannot be used out of the way, so nothing writes over it. Returns its new name. */
  private keepAside(name: string): string | null {
    if (!this.damaged(name)) return null;
    const path = this.file(name);
    const kept = `${name}.damaged-${new Date().toISOString().replace(/[:.]/g, "-")}`;
    renameSync(path, this.file(kept));
    this.keptAside.push(kept);
    console.error(`Faraday could not read ${path}. It was kept as ${kept}.`);
    return kept;
  }

  load(): void {
    const faradayPath = this.file("faraday.json");
    runPrivacyMigration(this.configDir);
    const damaged = this.keepAside("faraday.json");
    if (damaged) this.config = lockedDown(damaged, this.file("automations.json"));
    else if (existsSync(faradayPath)) this.config = mergeConfig(JSON.parse(readFileSync(faradayPath, "utf8")), defaultConfig());
    else this.config = defaultConfig();
    // These two stay where they are until a save, which keeps them aside first.
    for (const name of ["models.json", "agents.json"]) {
      if (this.damaged(name)) console.error(`Faraday could not read ${this.file(name)} and is not using it. It will be kept under another name before anything is saved.`);
    }
    const modelsPath = this.file("models.json");
    if (existsSync(modelsPath)) {
      try {
        const models = JSON.parse(readFileSync(modelsPath, "utf8")) as Partial<FarConfig["models"]>;
        this.config.models = mergeConfig({ models }, defaultConfig()).models;
      } catch {
        // keep defaults
      }
    }
    const agentsPath = this.file("agents.json");
    this.migrationNote = readMigrationNote(this.configDir);
    const stamp = readDefaultsVersion(this.configDir);
    this.defaultsVersion = stamp?.defaultsVersion ?? CURRENT_DEFAULTS_VERSION;
    this.defaultsUndone = stamp?.undone ?? false;
    if (existsSync(agentsPath)) {
      try {
        const raw = readFileSync(agentsPath);
        const loaded = parseAgentsFile(raw.toString("utf8"));
        if (loaded && loaded.length > 0) {
          this.agents = loaded;
          if (!stamp) this.defaultsVersion = 0;
          if (!this.defaultsUndone && this.defaultsVersion < CURRENT_DEFAULTS_VERSION) {
            const migrated = runDefaultsMigration(this.configDir, raw, loaded, this.defaultsVersion, defaultAgents());
            if (migrated) {
              this.agents = migrated.agents;
              this.defaultsVersion = migrated.defaultsVersion;
              if (migrated.note) this.migrationNote = migrated.note;
            }
          }
        }
      } catch {
        // keep defaults
      }
    }
    this.writeMissingFiles();
  }

  // Runs after the agents migration has read agents.json. Only missing files are written:
  // an existing file is never rewritten here, so a missing faraday.json cannot clobber roles.
  private writeMissingFiles(): void {
    if (!existsSync(this.file("faraday.json"))) {
      writeFileSync(this.file("faraday.json"), JSON.stringify(this.config, null, 2));
    }
    if (!existsSync(this.file("models.json"))) {
      writeFileSync(this.file("models.json"), JSON.stringify(this.config.models, null, 2));
    }
    if (!existsSync(this.file("agents.json"))) {
      writeFileSync(this.file("agents.json"), serializeAgents(this.agents));
    }
    if (!existsSync(this.file("automations.json"))) {
      writeFileSync(this.file("automations.json"), JSON.stringify(this.automationsDoc(), null, 2));
    }
    if (!existsSync(this.file("defaults-version.json"))) this.stampDefaults();
  }

  private automationsDoc(): { spend: FarConfig["spend"]; channels: FarConfig["channels"]; privacy: FarConfig["privacy"] } {
    return { spend: this.config.spend, channels: this.config.channels, privacy: this.config.privacy };
  }

  save(): void {
    // Damaged while Faraday ran, by a hand edit for one: keep that text before writing.
    for (const name of Object.keys(USABLE)) this.keepAside(name);
    writeFileSync(this.file("faraday.json"), JSON.stringify(this.config, null, 2));
    writeFileSync(this.file("models.json"), JSON.stringify(this.config.models, null, 2));
    writeFileSync(this.file("agents.json"), serializeAgents(this.agents));
    if (!existsSync(this.file("defaults-version.json"))) this.stampDefaults();
    if (!existsSync(this.file("automations.json"))) {
      writeFileSync(this.file("automations.json"), JSON.stringify(this.automationsDoc(), null, 2));
    }
  }

  updatePreferences(patch: Partial<UserPreferences>): UserPreferences {
    const current = this.config.preferences;
    const depth = patch.depth && isDepth(patch.depth) ? patch.depth : current.depth;
    const next: UserPreferences = {
      depth,
      access:
        patch.access && isAccessMode(patch.access)
          ? patch.access
          : depth !== current.depth
            ? defaultAccessForDepth(depth)
            : current.access,
      route: patch.route && isRouteName(patch.route) ? patch.route : current.route,
      theme: patch.theme && isThemeName(patch.theme) ? patch.theme : current.theme,
      reducedMotion:
        typeof patch.reducedMotion === "boolean" ? patch.reducedMotion : current.reducedMotion,
      tutor: typeof patch.tutor === "boolean" ? patch.tutor : current.tutor,
      companion:
        patch.companion === "nebula" || patch.companion === "sparky" || patch.companion === "vesper"
          ? patch.companion
          : current.companion,
    };
    this.config.preferences = next;
    this.config.identity.depth = depth;
    this.config.defaults.access = next.access;
    this.config.defaults.route = next.route;
    this.config.harness.defaultAccess = next.access;
    this.config.harness.defaultRoute = next.route;
    this.save();
    return next;
  }

  updateHarness(patch: Partial<HarnessSettings>): HarnessSettings {
    const next = mergeHarness({ ...this.config.harness, ...patch }, this.config.harness);
    this.config.harness = next;
    this.config.defaults.mode = next.defaultMode;
    this.config.defaults.route = next.defaultRoute;
    this.config.defaults.access = next.defaultAccess;
    this.config.preferences.access = next.defaultAccess;
    this.config.preferences.route = next.defaultRoute;
    this.save();
    return next;
  }

  updatePrivacy(patch: { checks?: boolean; privateProjects?: string[]; keywords?: string[] }): FarConfig["privacy"] {
    if (typeof patch.checks === "boolean") {
      this.config.privacy.checks = patch.checks;
      // Saving the setting answers the note about an earlier update.
      delete this.config.privacy.notice;
    }
    // Saving any privacy setting is the owner's answer to a damaged file.
    if (this.config.privacy.damaged && (typeof patch.checks === "boolean" || patch.privateProjects || patch.keywords)) {
      delete this.config.privacy.damaged;
      delete this.config.privacy.notice;
    }
    if (Array.isArray(patch.privateProjects)) {
      this.config.privacy.privateProjects = patch.privateProjects.filter((v) => typeof v === "string");
    }
    if (Array.isArray(patch.keywords)) {
      this.config.privacy.keywords = patch.keywords.filter((v) => typeof v === "string");
    }
    this.save();
    const autoPath = this.file("automations.json");
    writeFileSync(
      autoPath,
      JSON.stringify(
        { spend: this.config.spend, channels: this.config.channels, privacy: this.config.privacy },
        null,
        2,
      ),
    );
    return this.config.privacy;
  }

  setRoute(route: RouteName): void {
    if (isRouteName(route)) {
      this.config.preferences.route = route;
      this.config.defaults.route = route;
      this.config.harness.defaultRoute = route;
      this.save();
    }
  }

  updateModels(patch: Partial<FarConfig["models"]>): FarConfig["models"] {
    const current = this.config.models;
    const next: FarConfig["models"] = {
      ...current,
      ollamaUrl: typeof patch.ollamaUrl === "string" ? patch.ollamaUrl.replace(/\/$/, "") : current.ollamaUrl,
      localModel: typeof patch.localModel === "string" ? patch.localModel.trim() : current.localModel,
      localThinking: mergeThinking(current.localThinking, patch.localThinking),
      fastEngine: mergeFastEngine(current.fastEngine, patch.fastEngine),
      localContextWindow:
        typeof patch.localContextWindow === "number" && patch.localContextWindow >= 2048
          ? Math.min(1_048_576, Math.floor(patch.localContextWindow))
          : current.localContextWindow,
      localTimeoutMs:
        typeof patch.localTimeoutMs === "number" && patch.localTimeoutMs >= 5000
          ? Math.min(1_800_000, Math.floor(patch.localTimeoutMs))
          : current.localTimeoutMs,
      hostedTimeoutMs:
        typeof patch.hostedTimeoutMs === "number" && patch.hostedTimeoutMs >= 5000
          ? Math.min(1_800_000, Math.floor(patch.hostedTimeoutMs))
          : current.hostedTimeoutMs,
      providers: Array.isArray(patch.providers) ? patch.providers : current.providers,
    };
    if (!next.localModel) throw new Error("Choose a local model name.");
    this.config.models = next;
    this.save();
    return next;
  }

  updateSearch(patch: Partial<FarConfig["search"]>): FarConfig["search"] {
    const current = this.config.search;
    const next: FarConfig["search"] = {
      provider:
        patch.provider === "duckduckgo" || patch.provider === "searxng" || patch.provider === "none"
          ? patch.provider
          : current.provider,
      endpoint: typeof patch.endpoint === "string" ? patch.endpoint : current.endpoint,
    };
    this.config.search = next;
    this.save();
    return next;
  }

  // The note for the defaults migration, or null once acknowledged or when nothing was added.
  pendingMigrationNote(): { version: number; added: AddedTools[]; backupPath: string } | null {
    const note = this.migrationNote;
    if (!note || note.acknowledged) return null;
    return { version: note.version, added: note.added, backupPath: note.backupPath };
  }

  acknowledgeMigrationNote(): void {
    if (!this.migrationNote || this.migrationNote.acknowledged) return;
    this.migrationNote = { ...this.migrationNote, acknowledged: true };
    writeMigrationNote(this.configDir, this.migrationNote);
  }

  // Restores the exact pre-migration bytes of agents.json. Edits made after the migration are lost.
  // The version file then records undone, so the migration never runs again for this file.
  undoDefaultsMigration(): boolean {
    const note = this.migrationNote;
    if (!note) return false;
    const restored = restoreMigrationBackup(this.configDir, note);
    if (!restored) return false;
    this.agents = restored;
    this.defaultsVersion = CURRENT_DEFAULTS_VERSION;
    this.defaultsUndone = true;
    this.migrationNote = { ...note, acknowledged: true };
    writeMigrationNote(this.configDir, this.migrationNote);
    this.stampDefaults();
    return true;
  }

  private stampDefaults(): void {
    try {
      writeDefaultsVersion(this.configDir, { defaultsVersion: this.defaultsVersion, undone: this.defaultsUndone });
    } catch {
      // Best effort; an unwritten stamp only means the file is checked again on the next load.
    }
  }

  snapshot(): ConfigSnapshot {
    const files: Record<string, string> = {};
    for (const name of ["faraday.json", "models.json", "agents.json", "automations.json"]) {
      const p = this.file(name);
      files[name] = existsSync(p) ? readFileSync(p, "utf8") : "";
    }
    return { files, config: this.config, agents: this.agents };
  }
}

export function routesList(): Array<{ route: RouteName; label: string; description: string }> {
  return [
    { route: "auto", label: "Auto", description: "Faraday picks the best available model for this request." },
    { route: "deep", label: "Deep think", description: "Prefers a stronger hosted model for large changes." },
    { route: "fast", label: "Fast", description: "Prefers the quickest local model." },
    { route: "private", label: "Private", description: "Uses only a loopback model. Network and delegation are off." },
  ];
}
