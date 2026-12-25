// Proposed per-kind fit order, as data only. Nothing here writes to a database:
// the owner reviews the order, then each row is proposed with proposeFitUpdate (source "owner-order") and applied with applyFitUpdate.
//
// Every number is judgement: the repo has no quality measurement for any cloud provider, so
// every evidence string starts "judgement:" and then names what the rank rests on:
//   basis owner statement      the owner's stated workflow; no numbers
//   basis registry declaration jobFit or strengths in helperRegistry.ts, not a measurement
//   basis official docs        a fact from the provider's own pages
// Measurements replace these; measured rows would carry another source label.
// Fit below DEFAULT_FIT_FLOOR (0.3) removes a provider from that kind; 0.25 and lower is used
// for "cannot do this kind as Faraday drives it", never 0.3 itself.
// Blocked helpers (gemini, freebuff) and the uninstalled codex get no rows.
import type { StepKind } from "@faraday/protocol";

export const EVIDENCE_SOURCES = ["repo-measurement", "official-docs", "public-benchmark", "judgement"] as const;

export type ProposedFitRow = { kind: StepKind; providerId: string; fit: number; evidence: string };

function r(kind: StepKind, providerId: string, fit: number, evidence: string): ProposedFitRow {
  return { kind, providerId, fit, evidence };
}

const OWNER_PLAN = "judgement: basis owner statement, agy or Claude plans and verifies";
const GUI = "judgement: gui steps are driven by Faraday's own desktop driver (plan 3), not by a helper CLI";
const NO_IMAGES = "judgement: no image generation through this provider as Faraday drives it";
const ZEN = "judgement: OpenCode Zen free models churn and are unrated by OpenCode";
const OR_FREE = "judgement: OpenRouter free model not chosen yet (catalog defaultModel is empty)";
const SN_MODELS = "judgement: basis official docs, SambaNova free tier is gpt-oss-120b and gemma-4-31B-it";
const QWEN_PAID = "judgement: Qwen Code works but its free tier ended; needs a subscription or key";

const ROWS: ProposedFitRow[] = [
  // research (workspace research: read a copy, report file paths)
  r("research", "claude", 0.85, "judgement: basis registry declaration, strengths include research"),
  r("research", "agy", 0.8, "judgement: basis registry declaration, strengths include research"),
  r("research", "qwen", 0.5, QWEN_PAID),
  r("research", "sambanova", 0.5, `${SN_MODELS}; gpt-oss-120b listed for reasoning`),
  r("research", "hermes", 0.45, "judgement: general agent, research not in its jobFit"),
  r("research", "copilot", 0.45, "judgement: basis registry declaration, jobFit is build and review only"),
  r("research", "opencode", 0.45, ZEN),
  r("research", "openrouter", 0.4, OR_FREE),
  // plan
  r("plan", "claude", 0.85, OWNER_PLAN),
  r("plan", "agy", 0.8, OWNER_PLAN),
  r("plan", "qwen", 0.5, QWEN_PAID),
  r("plan", "copilot", 0.45, "judgement: coding assistant, plan mode maps to review in lanes"),
  r("plan", "sambanova", 0.45, `${SN_MODELS}; text only, cannot read the workspace`),
  r("plan", "hermes", 0.45, "judgement: general agent, no plan evidence"),
  r("plan", "opencode", 0.45, ZEN),
  r("plan", "openrouter", 0.4, OR_FREE),
  // build
  r("build", "claude", 0.85, "judgement: basis registry declaration, build jobFit, checkpointed edits"),
  r("build", "agy", 0.7, "judgement: basis registry declaration, build jobFit; judgement that it trails Claude on code edits"),
  r("build", "copilot", 0.6, "judgement: basis registry declaration, strengths implement"),
  r("build", "qwen", 0.55, QWEN_PAID),
  r("build", "opencode", 0.5, "judgement: basis registry declaration, strengths implement and mechanical; Zen free models churn"),
  r("build", "hermes", 0.45, "judgement: basis registry declaration, build in jobFit; judgement, no coding evidence"),
  r("build", "sambanova", 0.35, `${SN_MODELS}; API path has no file-editing loop of its own`),
  r("build", "openrouter", 0.35, `${OR_FREE}; API path has no file-editing loop of its own`),
  // review
  r("review", "claude", 0.85, OWNER_PLAN),
  r("review", "agy", 0.8, OWNER_PLAN),
  r("review", "copilot", 0.6, "judgement: basis registry declaration, strengths review"),
  r("review", "qwen", 0.55, "judgement: basis registry declaration, strengths review; free tier ended, needs a subscription or key"),
  r("review", "opencode", 0.45, ZEN),
  r("review", "sambanova", 0.45, `${SN_MODELS}; can review pasted diffs, not the workspace`),
  r("review", "hermes", 0.4, "judgement: basis registry declaration, review not in jobFit"),
  r("review", "openrouter", 0.4, OR_FREE),
  // vision (read an image or screenshot)
  r("vision", "agy", 0.75, "judgement: basis registry declaration, strengths include visual; Gemini models are multimodal per Google docs"),
  r("vision", "claude", 0.7, "judgement: Claude reads images; not tested through the helper path"),
  r("vision", "copilot", 0.4, "judgement: image input through the CLI not confirmed"),
  r("vision", "qwen", 0.35, "judgement: image input through Qwen Code not confirmed"),
  r("vision", "opencode", 0.25, `${ZEN}; only some free models take images`),
  r("vision", "hermes", 0.25, "judgement: free-model list unknown, image input not confirmed"),
  r("vision", "sambanova", 0.25, `${SN_MODELS}; vision not stated for either`),
  r("vision", "openrouter", 0.25, OR_FREE),
  // art (generate an image)
  r("art", "agy", 0.25, "judgement: Google family, but image output through agy CLI not confirmed"),
  r("art", "claude", 0.2, "judgement: can write SVG, cannot generate raster images"),
  r("art", "copilot", 0.1, NO_IMAGES),
  r("art", "qwen", 0.1, NO_IMAGES),
  r("art", "opencode", 0.1, NO_IMAGES),
  r("art", "hermes", 0.1, NO_IMAGES),
  r("art", "sambanova", 0.1, `${SN_MODELS}; both are text models`),
  r("art", "openrouter", 0.1, NO_IMAGES),
  // web (fetch or search the open web)
  r("web", "claude", 0.75, "judgement: Claude Code has web fetch and search tools"),
  r("web", "agy", 0.7, "judgement: Google search grounding likely; not tested through agy"),
  r("web", "hermes", 0.45, "judgement: basis registry declaration, jobFit includes automation"),
  r("web", "copilot", 0.4, "judgement: web tools through the CLI not confirmed"),
  r("web", "opencode", 0.4, "judgement: has a fetch tool; model quality varies"),
  r("web", "qwen", 0.4, "judgement: web tools through Qwen Code not confirmed"),
  r("web", "sambanova", 0.25, "judgement: plain chat API, no browsing"),
  r("web", "openrouter", 0.25, "judgement: plain chat API, no browsing"),
  // email (draft or summarize email text; sending stays with the owner)
  r("email", "claude", 0.75, "judgement: strongest writing of the connected set"),
  r("email", "agy", 0.65, "judgement: good writing; coding-focused harness"),
  r("email", "hermes", 0.55, "judgement: basis registry declaration, jobFit includes chat and automation"),
  r("email", "sambanova", 0.5, `${SN_MODELS}; plain text drafting fits an API model`),
  r("email", "openrouter", 0.45, OR_FREE),
  r("email", "qwen", 0.45, QWEN_PAID),
  r("email", "copilot", 0.35, "judgement: coding assistant"),
  r("email", "opencode", 0.35, "judgement: coding harness"),
  // gui (virtual desktop step)
  r("gui", "claude", 0.2, GUI),
  r("gui", "agy", 0.2, GUI),
  r("gui", "copilot", 0.1, GUI),
  r("gui", "qwen", 0.1, GUI),
  r("gui", "opencode", 0.1, GUI),
  r("gui", "hermes", 0.1, GUI),
  r("gui", "sambanova", 0.1, GUI),
  r("gui", "openrouter", 0.1, GUI),
  // chat (non-private chat; private chat is local only)
  r("chat", "claude", 0.8, "judgement: strongest general model of the connected set"),
  r("chat", "agy", 0.7, "judgement: strong general model, coding-focused harness"),
  r("chat", "hermes", 0.65, "judgement: basis registry declaration, the only helper with chat in its jobFit"),
  r("chat", "sambanova", 0.55, `${SN_MODELS}; general chat`),
  r("chat", "openrouter", 0.5, OR_FREE),
  r("chat", "qwen", 0.5, QWEN_PAID),
  r("chat", "copilot", 0.4, "judgement: coding assistant"),
  r("chat", "opencode", 0.4, ZEN),
];

/** The proposed rows, highest fit first within each kind. A fresh copy each call. */
export function proposedFitRows(): ProposedFitRow[] {
  return ROWS.map((row) => ({ ...row }));
}
