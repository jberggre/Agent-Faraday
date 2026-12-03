import { escapeAttr, escapeHtml, icon } from "../ui.js";

/**
 * Curated list of AI tools and local runners Faraday can connect to.
 * Entries with `backendGap: true` advertise upcoming runners honestly.
 */
export const ONBOARDING_ASSISTANTS = [
  {
    id: "claude",
    name: "Claude",
    subtitle: "Anthropic Claude Code & desktop workflows",
    aliases: ["claude", "claude-code", "anthropic"],
  },
  {
    id: "gemini",
    name: "Gemini",
    subtitle: "Google Gemini CLI & multimodal reasoning",
    aliases: ["gemini", "gemini-cli", "google"],
  },
  {
    id: "antigravity",
    name: "Antigravity",
    subtitle: "Antigravity / agy autonomous agent",
    aliases: ["antigravity", "agy"],
  },
  {
    id: "opencode",
    name: "OpenCode Free",
    subtitle: "Free cloud models",
    free: true,
    aliases: ["opencode", "opencode-free"],
  },
  {
    id: "copilot",
    name: "GitHub Copilot",
    subtitle: "Copilot CLI & GitHub-connected coding",
    aliases: ["copilot", "github-copilot", "github_copilot"],
  },
  {
    id: "qwen",
    name: "Qwen",
    subtitle: "Qwen coding assistant & cloud models",
    aliases: ["qwen", "qwen-code"],
  },
  {
    id: "hermes",
    name: "Hermes",
    subtitle: "Hermes research & coding companion",
    aliases: ["hermes"],
  },
  {
    id: "ollama",
    name: "Local Ollama",
    subtitle: "Runs privately on your GPU",
    local: true,
    aliases: ["ollama"],
  },
  {
    id: "codex",
    name: "OpenAI Codex",
    subtitle: "Memory export ready; CLI runner coming soon",
    backendGap: true,
    note: "Memory export ready; CLI runner coming soon",
    aliases: ["codex", "openai-codex"],
  },
  {
    id: "grok",
    name: "Grok",
    subtitle: "Integration planned",
    backendGap: true,
    note: "Integration planned",
    aliases: ["grok", "xai"],
  },
];

/** Beginner-friendly starting goals shown in Step 3 of onboarding. */
export const GUIDED_GOALS = [
  {
    id: "personal-site",
    title: "Build my personal website",
    subtitle: "Walk me through design, copy, and live preview step by step",
    template: "website",
    prompt:
      "Walk me through building a clean personal website step by step. Ask me a couple simple questions about who I am and what style I like first.",
  },
  {
    id: "simple-app",
    title: "Make a useful web app",
    subtitle: "Interactive tool, tracker, or calculator with instant preview",
    template: "webapp",
    prompt:
      "Help me build a clean interactive web app. Ask me what I want it to do and suggest a friendly design.",
  },
  {
    id: "explain-folder",
    title: "Explain or improve a project",
    subtitle: "Understand files you already have or fix something broken",
    template: "",
    prompt: "Look through this project and explain what it does in simple, plain English.",
  },
  {
    id: "just-chat",
    title: "Just start talking",
    subtitle: "Open a blank workspace and ask anything",
    template: "",
    prompt: "",
  },
];

const EXPERIENCE_CHOICES = [
  {
    id: "never_coded",
    label: "Never coded",
    description: "Plain English, step-by-step guidance, and zero jargon.",
  },
  {
    id: "know_a_little",
    label: "Know a little",
    description: "Friendly explanations with helpful control over files and previews.",
  },
  {
    id: "developer",
    label: "Developer",
    description: "Full technical details, diffs, commands, and model routing.",
  },
];

const MASCOT_CHOICES = [
  {
    id: "nebula",
    name: "Nebula",
    tagline: "Calm cosmic guide who keeps every step clear.",
    accent: "#5cc8ff",
    mark: '<circle cx="16" cy="16" r="11" fill="#5cc8ff" fill-opacity="0.18" stroke="#5cc8ff" stroke-width="1.6"/><circle cx="16" cy="16" r="4.5" fill="#5cc8ff"/><path d="M6 19c4 3.5 16-3 20-7" stroke="#ff8c42" stroke-width="1.5" stroke-linecap="round"/>',
  },
  {
    id: "buddy",
    name: "Buddy",
    tagline: "Upbeat builder who celebrates quick wins and prototypes.",
    accent: "#ff8c42",
    mark: '<path d="M17.5 4L9.5 17h6l-1.5 11L23 15h-6z" fill="#ff8c42" fill-opacity="0.22" stroke="#ff8c42" stroke-width="1.6" stroke-linejoin="round"/>',
  },
  {
    id: "vesper",
    name: "Vesper",
    tagline: "Thoughtful owl who explains the why behind every choice.",
    accent: "#a78bfa",
    mark: '<rect x="7" y="7" width="18" height="18" rx="7" fill="#a78bfa" fill-opacity="0.18" stroke="#a78bfa" stroke-width="1.6"/><circle cx="12.5" cy="15" r="1.8" fill="#a78bfa"/><circle cx="19.5" cy="15" r="1.8" fill="#a78bfa"/><path d="M14.5 19.5l1.5 1.5 1.5-1.5" stroke="#a78bfa" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>',
  },
];

const WIZARD_STEPS = [
  [1, "1. Your comfort"],
  [2, "2. AI Connections"],
  [3, "3. Start building"],
];

const FOUND_KIND_LABELS = {
  git: "Code project",
  node: "Website or app",
  python: "Python project",
  web: "Web page",
  other: "Project",
};

function assistantTokens(assistant) {
  if (typeof assistant === "string") return [assistant.toLowerCase()];
  const tokens = new Set();
  for (const raw of [assistant?.id, assistant?.name, ...(Array.isArray(assistant?.aliases) ? assistant.aliases : [])]) {
    const clean = String(raw || "").trim().toLowerCase();
    if (clean) tokens.add(clean);
  }
  return [...tokens];
}

function entryMatchesTokens(entry, tokens) {
  if (!entry || typeof entry !== "object") return false;
  const rawId = String(entry.id || "")
    .toLowerCase()
    .replace(/^(connector|account|tool|addon):/, "");
  const rawName = String(entry.name || entry.label || entry.tool || "").toLowerCase();
  return tokens.some((token) => {
    if (rawId === token || rawName === token) return true;
    if (rawId && (rawId.includes(token) || token.includes(rawId))) return true;
    if (rawName && rawName.includes(token)) return true;
    return false;
  });
}

/**
 * Summarize an assistant's readiness from `/addons` items and `setup.needs`.
 * @param {object|string} assistant
 * @param {Array<object>} [addonsItems]
 * @param {Array<object>} [setupNeeds]
 * @returns {{ badge: string, tone: "ok"|"warn"|"muted" }}
 */
export function summarizeAssistantStatus(assistant, addonsItems = [], setupNeeds = []) {
  const item = typeof assistant === "string"
    ? ONBOARDING_ASSISTANTS.find((a) => a.id === assistant) || { id: assistant }
    : assistant || {};
  if (item.backendGap) {
    return { badge: "Coming soon", tone: "muted" };
  }

  const tokens = assistantTokens(item);
  const needs = Array.isArray(setupNeeds) ? setupNeeds : [];
  if (needs.some((need) => entryMatchesTokens(need, tokens))) {
    return { badge: "Needs sign-in", tone: "warn" };
  }

  const items = Array.isArray(addonsItems) ? addonsItems : [];
  const matched = items.find((entry) => entryMatchesTokens(entry, tokens));
  if (matched) {
    const st = String(matched.state || matched.status || "").toLowerCase();
    if (st === "needs_you" || matched.needs_login || matched.needsSignIn) {
      return { badge: "Needs sign-in", tone: "warn" };
    }
    if (
      st === "on" ||
      st === "built_in" ||
      st === "ok" ||
      st === "connected" ||
      st === "active" ||
      st === "ready" ||
      matched.connected === true ||
      matched.ready === true
    ) {
      return item.free
        ? { badge: "Free ready", tone: "ok" }
        : { badge: "Connected", tone: "ok" };
    }
    if (st === "off" || matched.disabled) {
      return { badge: "Available", tone: "muted" };
    }
  }

  if (item.free) {
    return { badge: "Free ready", tone: "ok" };
  }
  return { badge: "Available", tone: "muted" };
}

function renderMascotBadge(mascot) {
  return `<svg class="fa-mascot-svg" width="32" height="32" viewBox="0 0 32 32" fill="none" aria-hidden="true">${mascot.mark}</svg>`;
}

function renderWizardHeader(step) {
  const pills = WIZARD_STEPS.map(([num, label]) => {
    const stateClass = num === step ? " is-active" : num < step ? " is-done" : "";
    return `<li class="fa-wizard-pill${stateClass}"${num === step ? ' aria-current="step"' : ""}>${escapeHtml(label)}</li>`;
  }).join("");
  return `<header class="fa-wizard-head">
    <div class="fa-wizard-brand">
      <span class="fa-wizard-logo" aria-hidden="true">${icon("sparkles")}</span>
      <div>
        <h2 class="fa-wizard-title">Welcome to Faraday</h2>
        <p class="fa-wizard-sub">Set up your workspace in under a minute.</p>
      </div>
    </div>
    <ol class="fa-wizard-steps" aria-label="Setup steps">${pills}</ol>
    <button type="button" class="fa-app-secondary fa-wizard-skip" data-action="wizard-skip">Skip setup</button>
  </header>`;
}

function renderStepOne(state) {
  const selectedLevel = EXPERIENCE_CHOICES.some((c) => c.id === state.experienceLevel)
    ? state.experienceLevel
    : EXPERIENCE_CHOICES.some((c) => c.id === state.setup?.experience_level)
      ? state.setup.experience_level
      : "know_a_little";
  const tutorEnabled = Boolean(state.tutorEnabled ?? state.tutor?.enabled);
  const selectedMascot = MASCOT_CHOICES.some((m) => m.id === (state.tutorMascot || state.tutor?.mascot))
    ? (state.tutorMascot || state.tutor?.mascot)
    : "nebula";

  const levelCards = EXPERIENCE_CHOICES.map((choice) => {
    const active = choice.id === selectedLevel;
    return `<button type="button" role="radio" aria-checked="${active}" class="fa-choice-card${active ? " is-active" : ""}" data-action="set-experience" data-level="${escapeAttr(choice.id)}">
      <strong>${escapeHtml(choice.label)}</strong>
      <span>${escapeHtml(choice.description)}</span>
    </button>`;
  }).join("");

  const mascotCards = MASCOT_CHOICES.map((mascot) => {
    const active = mascot.id === selectedMascot;
    return `<button type="button" aria-pressed="${active}" class="fa-mascot-card${active ? " is-active" : ""}" data-action="wizard-pick-mascot" data-mascot="${escapeAttr(mascot.id)}">
      ${renderMascotBadge(mascot)}
      <span class="fa-mascot-copy">
        <strong>${escapeHtml(mascot.name)}</strong>
        <small>${escapeHtml(mascot.tagline)}</small>
      </span>
    </button>`;
  }).join("");

  const experienceErr = state.experienceError
    ? `<p class="fa-app-experience-error" role="alert">${escapeHtml(state.experienceError)}</p>`
    : "";

  return `<section class="fa-wizard-body" aria-label="Step 1: Your comfort">
    <div class="fa-wizard-section">
      <h3>How comfortable are you with code?</h3>
      <p class="fa-wizard-help">Faraday adapts explanations, buttons, and technical detail to match you. You can change this anytime.</p>
      <div class="fa-choice-grid" role="radiogroup" aria-label="Comfort level">${levelCards}</div>
      ${experienceErr}
    </div>
    <div class="fa-wizard-section">
      <div class="fa-wizard-toggle-row">
        <div>
          <h3>Want a mascot guide to teach you as you go?</h3>
          <p class="fa-wizard-help">Short, friendly tips appear right when a new feature shows up.</p>
        </div>
        <button type="button" role="switch" aria-checked="${tutorEnabled}" class="fa-switch${tutorEnabled ? " is-on" : ""}" data-action="wizard-tutor-toggle">
          <span class="fa-switch-knob" aria-hidden="true"></span>
          <span>${tutorEnabled ? "On" : "Off"}</span>
        </button>
      </div>
      <div class="fa-mascot-grid" role="group" aria-label="Choose a mascot guide">${mascotCards}</div>
    </div>
  </section>
  <footer class="fa-wizard-foot">
    <span></span>
    <button type="button" class="fa-app-primary" data-action="wizard-next">Next: Connect your AI tools</button>
  </footer>`;
}

function renderStepTwo(state) {
  const addonsItems = Array.isArray(state.addonsItems)
    ? state.addonsItems
    : Array.isArray(state.addons?.items)
      ? state.addons.items
      : [];
  const setupNeeds = Array.isArray(state.setupNeeds)
    ? state.setupNeeds
    : Array.isArray(state.setup?.needs)
      ? state.setup.needs
      : [];
  const memorySync = Boolean(state.memorySync ?? state.wizardMemorySync);

  const cards = ONBOARDING_ASSISTANTS.map((assistant) => {
    const { badge, tone } = summarizeAssistantStatus(assistant, addonsItems, setupNeeds);
    const detail = assistant.note || assistant.subtitle || "";
    return `<article class="fa-assistant-card${assistant.backendGap ? " is-upcoming" : ""}">
      <div class="fa-assistant-top">
        <strong>${escapeHtml(assistant.name)}</strong>
        <span class="fw-badge fw-badge--${escapeAttr(tone)}">${escapeHtml(badge)}</span>
      </div>
      <p class="fa-assistant-sub">${escapeHtml(detail)}</p>
    </article>`;
  }).join("");

  return `<section class="fa-wizard-body" aria-label="Step 2: AI Connections">
    <div class="fa-wizard-section">
      <div class="fa-wizard-row-head">
        <div>
          <h3>Your AI tools &amp; models</h3>
          <p class="fa-wizard-help">Use free cloud models, local Ollama on your GPU, or bring assistants you already pay for.</p>
        </div>
        <button type="button" class="fa-app-secondary" data-action="wizard-open-connections">Manage / Set up</button>
      </div>
      <div class="fa-assistant-grid">${cards}</div>
    </div>
    <label class="fa-wizard-check">
      <input type="checkbox" data-action="wizard-toggle-memory-sync"${memorySync ? " checked" : ""}>
      <span>
        <strong>Learn my style &amp; sync memory across connected tools</strong>
        <small>Keeps your preferences and project context aligned across assistants you connect.</small>
      </span>
    </label>
  </section>
  <footer class="fa-wizard-foot">
    <button type="button" class="fa-app-secondary" data-action="wizard-prev">Back</button>
    <button type="button" class="fa-app-primary" data-action="wizard-next">Next: Choose a starting point</button>
  </footer>`;
}

function renderStepThree(state) {
  const goals = GUIDED_GOALS.map((goal) =>
    `<button type="button" class="fa-goal-card" data-action="wizard-start-goal" data-goal="${escapeAttr(goal.id)}">
      <strong>${escapeHtml(goal.title)}</strong>
      <span>${escapeHtml(goal.subtitle)}</span>
    </button>`,
  ).join("");

  const discovered = Array.isArray(state.found) ? state.found : [];
  const foundCards = discovered.map((item) => {
    const path = String(item?.path ?? "");
    const name = String(item?.name ?? "");
    const kind = FOUND_KIND_LABELS[String(item?.kind ?? "")] || "Project";
    return `<article class="fa-app-found-card">
      <strong class="fa-app-found-name">${escapeHtml(name)}</strong>
      <span class="fa-app-found-kind">${escapeHtml(kind)}</span>
      <small class="fa-app-found-path">${escapeHtml(path)}</small>
      <button type="button" class="fa-app-secondary fa-app-found-add" data-action="add-found" data-path="${escapeAttr(path)}">Add</button>
    </article>`;
  }).join("");

  const findNote = String(state.findNote ?? "");
  const noteMarkup = !foundCards && findNote
    ? `<p class="fa-app-find-note">${escapeHtml(findNote)}</p>`
    : "";
  const finding = Boolean(state.finding);

  return `<section class="fa-wizard-body" aria-label="Step 3: Start building">
    <div class="fa-wizard-section">
      <h3>Pick a starting goal</h3>
      <p class="fa-wizard-help">Faraday will set up a fresh folder and start the conversation for you.</p>
      <div class="fa-goal-grid">${goals}</div>
    </div>
    <div class="fa-wizard-section">
      <div class="fa-wizard-row-head">
        <div>
          <h3>Existing folders</h3>
          <p class="fa-wizard-help">Already have a site, app, or folder you want to work on?</p>
        </div>
        <button type="button" class="fa-app-secondary" data-action="find-projects"${finding ? " disabled" : ""}>${finding ? "Looking..." : "Or import folders already on this computer"}</button>
      </div>
      ${foundCards ? `<div class="fa-found-grid">${foundCards}</div>` : ""}
      ${noteMarkup}
    </div>
  </section>
  <footer class="fa-wizard-foot">
    <button type="button" class="fa-app-secondary" data-action="wizard-prev">Back</button>
    <button type="button" class="fa-app-primary" data-action="wizard-finish">Open in Workspace</button>
  </footer>`;
}

/**
 * Render the 3-step onboarding wizard modal.
 * @param {object} [state]
 * @returns {string}
 */
export function renderOnboardingWizard(state = {}) {
  const step = [1, 2, 3].includes(Number(state.wizardStep)) ? Number(state.wizardStep) : 1;
  const content = step === 1
    ? renderStepOne(state)
    : step === 2
      ? renderStepTwo(state)
      : renderStepThree(state);

  return `<div class="fa-modal-backdrop fa-onboarding-backdrop" role="dialog" aria-modal="true" aria-label="Welcome to Faraday">
    <div class="fa-modal fa-onboarding-modal">
      ${renderWizardHeader(step)}
      ${content}
    </div>
  </div>`;
}
