/**
 * Experience-level adaptation helpers for the Faraday workbench.
 * Pure plain-text/object helpers; callers handle HTML escaping at render time.
 */

export const EXPERIENCE_LEVELS = Object.freeze([
  "never_coded",
  "know_a_little",
  "developer",
]);

export const EXPERIENCE_META = Object.freeze({
  never_coded: Object.freeze({
    id: "never_coded",
    title: "Just starting out",
    badge: "Guided",
    summary: "Plain-English steps, automatic live preview, and no code jargon.",
    hint: "Best if you've never written code — Faraday handles the details and explains each step simply.",
  }),
  know_a_little: Object.freeze({
    id: "know_a_little",
    title: "Know a little",
    badge: "Balanced",
    summary: "Friendly labels with quick model choices and automatic live preview.",
    hint: "Great if you know the basics — keeps things clear while letting you steer speed or depth.",
  }),
  developer: Object.freeze({
    id: "developer",
    title: "Developer",
    badge: "Full control",
    summary: "Full diffs, tool traces, worktree options, and developer tools.",
    hint: "Shows technical details, file diffs, execution traces, and advanced controls.",
  }),
});

const FILE_WRITE_TOOLS = new Set(["fs_write", "fs_patch", "fs_edit", "fs_multi_edit"]);
const FILE_READ_TOOLS = new Set(["fs_read", "fs_read_file", "read_file", "fs_list", "fs_search", "grep", "glob"]);
const SHELL_TOOLS = new Set(["shell_run", "proc_start", "test_run"]);
const WEB_TOOLS = new Set(["web_fetch", "web_search"]);
const IN_PROGRESS_STATUSES = new Set(["queued", "running", "streaming", "awaiting_approval"]);

function basenameOf(target) {
  const raw = String(target ?? "").trim().replace(/[\\/]+$/, "");
  if (!raw) return "";
  const parts = raw.split(/[\\/]/);
  return parts[parts.length - 1] || raw;
}

/**
 * Normalizes an experience level string, defaulting to `"know_a_little"`.
 * @param {unknown} level
 * @returns {"never_coded" | "know_a_little" | "developer"}
 */
export function normalizeExperience(level) {
  const value = typeof level === "string" ? level.trim() : "";
  return EXPERIENCE_LEVELS.includes(value) ? value : "know_a_little";
}

/**
 * Returns UI visibility and labeling flags for an experience level.
 * @param {unknown} level
 * @param {boolean} [showTechnical=false]
 */
export function uiLevelFlags(level, showTechnical = false) {
  const normalized = normalizeExperience(level);
  if (normalized === "developer" || showTechnical === true) {
    return {
      showDiffs: true,
      showTraces: true,
      showRoutePicker: true,
      showUntilLoop: true,
      showWorktreeChoice: true,
      showDevTools: true,
      autoOpenPreview: true,
      simpleLabels: false,
    };
  }
  if (normalized === "never_coded") {
    return {
      showDiffs: false,
      showTraces: false,
      showRoutePicker: false,
      showUntilLoop: false,
      showWorktreeChoice: false,
      showDevTools: false,
      autoOpenPreview: true,
      simpleLabels: true,
    };
  }
  return {
    showDiffs: false,
    showTraces: false,
    showRoutePicker: true,
    showUntilLoop: false,
    showWorktreeChoice: false,
    showDevTools: false,
    autoOpenPreview: true,
    simpleLabels: true,
  };
}

/**
 * Formats a tool step into either a plain-English label or a detailed label.
 * @param {{ tool?: string, target?: string, ok?: boolean }} step
 * @param {boolean} [simple=true]
 * @returns {string}
 */
export function friendlyStepLabel(step, simple = true) {
  const tool = String(step?.tool ?? "").trim();
  const target = String(step?.target ?? "").trim();
  const name = basenameOf(target);

  if (FILE_WRITE_TOOLS.has(tool)) {
    if (simple) return name ? `Updated ${name}` : "Updated a file";
    return target ? `Changed ${target}` : "Changed a file";
  }
  if (FILE_READ_TOOLS.has(tool)) {
    if (simple) return "Looked at your files";
    return target ? `Read ${target}` : "Read files";
  }
  if (SHELL_TOOLS.has(tool)) {
    if (simple) return "Ran a local check";
    return target ? `Ran ${target}` : "Ran a command";
  }
  if (tool === "check") {
    if (simple) return "Checked if everything passes";
    const outcome = step?.ok === true ? "passed" : step?.ok === false ? "did not pass" : "";
    const subject = target ? `: ${target}` : "";
    return `Checked${subject}${outcome ? ` (${outcome})` : ""}`;
  }
  if (WEB_TOOLS.has(tool)) {
    if (simple) return "Checked online docs";
    return target ? `Looked up ${target}` : "Looked something up online";
  }
  if (tool === "git_commit") {
    if (simple) return "Saved a checkpoint";
    return target ? `Committed ${target}` : "Made a commit";
  }
  if (tool === "quick_help") return quickHelpLabel(step);
  if (simple) return "Worked on your project";
  if (tool) return target ? `${tool}: ${target}` : tool;
  return "Took an action";
}

/**
 * Formats a quick_help step into a plain-English label.
 * @param {{ tool?: string, ok?: boolean, provider?: string, helperKind?: string, ms?: number }} step
 * @returns {string}
 */
export function quickHelpLabel(step) {
  const value = step && typeof step === "object" ? step : {};
  const ok = value.ok === true;
  const provider = String(value.provider ?? "").trim();
  const helperKind = String(value.helperKind ?? "").trim();
  const ms = Number(value.ms) || 0;
  const seconds = Math.max(1, Math.round(ms / 1000));

  // Capitalise the first word of the provider name.
  let displayName = "a helper";
  if (provider) {
    const firstWord = provider.split(/[\s-]+/)[0];
    displayName = firstWord.charAt(0).toUpperCase() + firstWord.slice(1);
  }

  if (ok) {
    return `Asked ${displayName} (${helperKind}) · ${seconds} s`;
  }
  return "Asked an outside helper, no answer";
}

/**
 * Returns plain-English or detailed approval card copy for a pending approval.
 * @param {Record<string, unknown>} approval
 * @param {boolean} [simple=true]
 * @returns {{ headline: string, detail: string, allowLabel: string, denyLabel: string }}
 */
export function friendlyApprovalCopy(approval, simple = true) {
  const value = approval && typeof approval === "object" ? approval : {};
  const tool = String(value.tool ?? "").trim();
  const kind = String(value.kind ?? "").trim();
  const target = String(value.target ?? "").trim();
  const reason = String(value.reason ?? value.waiting_note ?? "").trim();
  const name = basenameOf(target);
  const sites = (Array.isArray(value.sites) ? value.sites : []).map(String).filter(Boolean);

  if (tool === "git_commit") {
    return simple
      ? {
          headline: name ? `Faraday wants to save a checkpoint for ${name}` : "Faraday wants to save a checkpoint",
          detail: reason || "This saves your current progress as a restore point.",
          allowLabel: "Allow",
          denyLabel: "Not now",
        }
      : {
          headline: target ? `Faraday wants to commit ${target}` : "Faraday wants to make a git commit",
          detail: reason || "Creates a commit in your repository.",
          allowLabel: "Approve once",
          denyLabel: "Deny",
        };
  }

  if (kind === "write" || FILE_WRITE_TOOLS.has(tool)) {
    return simple
      ? {
          headline: name ? `Faraday wants to save changes to ${name}` : "Faraday wants to save changes to a file",
          detail: reason || (target && target !== name ? `Located at ${target}` : "Allow this to update the file in your project."),
          allowLabel: "Allow",
          denyLabel: "Not now",
        }
      : {
          headline: target ? `Faraday wants to write ${target}` : "Faraday wants to modify a file",
          detail: reason || (tool ? `Tool: ${tool}` : "Pending file write approval."),
          allowLabel: "Approve once",
          denyLabel: "Deny",
        };
  }

  if (kind === "gpu") {
    return simple
      ? {
          headline: "Out of today's computer time",
          detail: reason || "Add a bit more computer time so Faraday can keep going.",
          allowLabel: "Add time",
          denyLabel: "Not now",
        }
      : {
          headline: "Daily compute quota reached",
          detail: reason || "Add compute minutes to resume this run.",
          allowLabel: "Add time",
          denyLabel: "Stop",
        };
  }

  if (kind === "network") {
    return simple
      ? {
          headline: "Faraday wants to look something up online",
          detail: reason || (sites.length ? `It will only visit: ${sites.join(", ")}` : target || "Allows a one-time web lookup."),
          allowLabel: "Allow",
          denyLabel: "Not now",
        }
      : {
          headline: sites.length ? `Network access: ${sites.join(", ")}` : "Faraday wants network access",
          detail: reason || target || "Allows outbound network access for this step.",
          allowLabel: "Approve once",
          denyLabel: "Deny",
        };
  }

  if (kind === "delegate") {
    return simple
      ? {
          headline: "Faraday wants to ask a connected AI helper",
          detail: reason || (target ? `Helper: ${target}` : "Faraday would like a hand from one of your connected assistants."),
          allowLabel: "Allow",
          denyLabel: "Not now",
        }
      : {
          headline: target ? `Delegate task to ${target}` : "Faraday wants to delegate to a connected helper",
          detail: reason || "Dispatches a sub-task to a configured assistant.",
          allowLabel: "Approve once",
          denyLabel: "Deny",
        };
  }

  if (kind === "shell" || SHELL_TOOLS.has(tool)) {
    return simple
      ? {
          headline: "Faraday wants to test or run something on your computer",
          detail: reason || (target ? `Command: ${target}` : "Runs a local check or preview command."),
          allowLabel: "Allow",
          denyLabel: "Not now",
        }
      : {
          headline: target ? `Run command: ${target}` : "Faraday wants to run a shell command",
          detail: reason || (value.sandbox === "off" || value.sandbox_note ? "Runs outside the sandbox." : "Single-use shell execution approval."),
          allowLabel: "Approve once",
          denyLabel: "Deny",
        };
  }

  if (kind === "screen") {
    return simple
      ? {
          headline: "Faraday wants to interact with your screen",
          detail: reason || target || "One-time permission for a single screen action.",
          allowLabel: "Allow once",
          denyLabel: "Not now",
        }
      : {
          headline: target ? `Screen action: ${target}` : "Screen approval required",
          detail: reason || "Single-use screen action approval.",
          allowLabel: "Allow once",
          denyLabel: "Deny",
        };
  }

  if (kind === "question") {
    return {
      headline: target || "Faraday has a question",
      detail: reason,
      allowLabel: "Answer",
      denyLabel: "Let Faraday decide",
    };
  }

  return simple
    ? {
        headline: name ? `Faraday needs your okay for ${name}` : "Faraday needs your okay to continue",
        detail: reason || target || "Review this request before Faraday continues.",
        allowLabel: "Allow",
        denyLabel: "Not now",
      }
    : {
        headline: target ? `Approval required: ${target}` : `Approval required (${tool || kind || "action"})`,
        detail: reason || "Single-use approval required before proceeding.",
        allowLabel: "Approve once",
        denyLabel: "Deny",
      };
}

/**
 * Returns 4 starter prompt chips tailored to the user's experience level.
 * @param {unknown} level
 * @param {string} [projectName=""]
 * @returns {Array<{ label: string, prompt: string, icon: string }>}
 */
export function starterPromptsForLevel(level, projectName = "") {
  const normalized = normalizeExperience(level);
  const name = String(projectName ?? "").trim();
  const projectRef = name || "this project";

  if (normalized === "never_coded") {
    return [
      {
        label: "Build a clean personal website",
        prompt: "Build a clean, welcoming personal website with an about section, highlights, and contact info.",
        icon: "globe",
      },
      {
        label: "Make a simple to-do tracker",
        prompt: "Make a simple, friendly to-do tracker where I can add tasks, check them off, and see what's left.",
        icon: "check",
      },
      {
        label: "Explain what's in this project",
        prompt: `Explain what's in ${projectRef} in plain English, without technical jargon.`,
        icon: "circle-info",
      },
      {
        label: "Help me design something",
        prompt: "Help me design something from scratch — ask me a few simple questions about what I want to make first.",
        icon: "sparkles",
      },
    ];
  }

  if (normalized === "developer") {
    return [
      {
        label: "Map entrypoints & tests",
        prompt: `Inspect ${projectRef}, map out the entrypoints, dependencies, and test setup, and flag any gaps.`,
        icon: "code",
      },
      {
        label: "Implement feature with tests",
        prompt: "Help me implement a new feature with clean modular changes and automated tests.",
        icon: "terminal",
      },
      {
        label: "Run checks & diagnose issues",
        prompt: `Run the existing checks in ${projectRef}, diagnose any failures, and propose minimal fixes.`,
        icon: "gauge-high",
      },
      {
        label: "Review edge cases & structure",
        prompt: `Review ${projectRef} for edge cases, error handling, and unnecessary complexity.`,
        icon: "sliders",
      },
    ];
  }

  return [
    {
      label: "Build an interactive web page",
      prompt: `Build a clean interactive web page in ${projectRef} with responsive layout and clear controls.`,
      icon: "palette",
    },
    {
      label: "Walk me through the files",
      prompt: `Summarize how ${projectRef} is organized and what the main files do.`,
      icon: "file-lines",
    },
    {
      label: "Polish the look & feel",
      prompt: `Improve the visual styling, spacing, and mobile layout of ${projectRef}.`,
      icon: "sparkles",
    },
    {
      label: "Plan & add a feature",
      prompt: "Help me add a new feature — suggest a short plan first, then build it step by step.",
      icon: "bolt",
    },
  ];
}

/**
 * Returns 2-3 helpful clickable follow-up chips for a finished turn.
 * @param {Record<string, unknown>} turn
 * @param {boolean} [hasPreview=false]
 * @returns {Array<{ label: string, prompt: string }>}
 */
export function followUpChipsForTurn(turn, hasPreview = false) {
  const status = String(turn?.status ?? "").trim();
  if (status && IN_PROGRESS_STATUSES.has(status)) return [];

  if (status === "failed" || status === "cancelled") {
    const chips = [
      {
        label: "Try a simpler approach",
        prompt: "Try a simpler approach to finish this step by step.",
      },
      {
        label: "Explain what stopped it",
        prompt: "Explain in plain English what stopped this and what we should try next.",
      },
    ];
    if (hasPreview) {
      chips.push({
        label: "Fix the preview",
        prompt: "Check why the preview had an issue and fix it cleanly.",
      });
    }
    return chips;
  }

  if (hasPreview) {
    return [
      {
        label: "Make the colors brighter",
        prompt: "Make the colors brighter and give the page a fresher palette.",
      },
      {
        label: "Add a contact section",
        prompt: "Add a clean contact section at the bottom of the page.",
      },
      {
        label: "Make it mobile friendly",
        prompt: "Adjust the layout and spacing so it looks great on mobile screens too.",
      },
    ];
  }

  const changedFiles = Array.isArray(turn?.files) ? turn.files.filter(Boolean) : [];
  if (changedFiles.length > 0) {
    return [
      {
        label: "Explain what changed",
        prompt: "Explain in plain English what files you updated and why.",
      },
      {
        label: "Check everything works",
        prompt: "Double-check your changes and run a quick check to make sure everything works.",
      },
      {
        label: "Suggest next improvements",
        prompt: "Suggest 2 or 3 useful next improvements we could make.",
      },
    ];
  }

  return [
    {
      label: "Give a shorter summary",
      prompt: "Summarize that in 3 short, plain-English bullet points.",
    },
    {
      label: "Build an example",
      prompt: "Turn that into a clean working example in this project.",
    },
    {
      label: "What should we do next?",
      prompt: "What's the best next step we should take from here?",
    },
  ];
}
