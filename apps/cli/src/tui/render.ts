// Pure console renderer: state in, ANSI lines out. Kept separate from the
// interactive loop so layout and colour can be tested without a terminal.

import type { Approval, OwnerQuestion, RunMode, AccessMode, RouteName } from "@faraday/protocol";
import type { NebulaMood } from "@faraday/nebula";
import { PALETTE, paint, paintBg, padAnsi, truncateAnsi, visibleWidth, wrapPlain, sideBySide } from "./theme.ts";
import type { ColorDepth } from "./theme.ts";
import { renderFace } from "./emblem.ts";
import type { FaceName } from "./emblem.ts";
import { COMPACT_MIN_WIDTH, renderCompactBrand, renderWordmark } from "./wordmark.ts";

export interface TranscriptItem {
  id: string;
  role: "you" | "faraday" | "tool" | "system" | "plan";
  text: string;
  name?: string;
  status?: "running" | "ok" | "failed" | "denied";
  meta?: string;
}

export interface OverlayItem {
  label: string;
  hint?: string;
  active?: boolean;
}

export interface OverlayState {
  kind: "nav" | "inspector" | "palette" | "history" | "settings" | "help" | "approval" | "question" | "plan" | "view";
  title: string;
  lines?: string[];
  items?: OverlayItem[];
  selected?: number;
  footer?: string;
  approval?: Approval;
  question?: OwnerQuestion;
  input?: string;
  tab?: string;
}

export interface ConsoleRenderState {
  width: number;
  height: number;
  depth: ColorDepth;
  reducedMotion: boolean;
  time: number;
  face?: FaceName;
  mood: NebulaMood;
  sessionId: string;
  sessionTitle: string;
  workspaceName: string;
  mode: RunMode;
  access: AccessMode;
  route: RouteName;
  model: string;
  busy: boolean;
  liveText: string;
  items: TranscriptItem[];
  composer: string;
  overlay: OverlayState | null;
  planGoal?: string;
  planSteps?: Array<{ title: string; status: string }>;
  message?: string;
  stopped?: boolean;
  viewLabel?: string;
}

function faceLines(state: ConsoleRenderState): string[] {
  return renderFace(state.face ?? "eye", state.time, state.depth, state.reducedMotion);
}

function topbar(state: ConsoleRenderState): string[] {
  const width = state.width;
  if (width < 34) {
    return [
      paint("FARADAY", PALETTE.accentLight, state.depth, { bold: true }),
      paint("// Local Command Center", PALETTE.muted, state.depth),
      "",
      "",
    ];
  }
  const emblem = faceLines(state);
  const brand = width >= COMPACT_MIN_WIDTH ? renderWordmark(state.depth) : renderCompactBrand(state.depth);
  return sideBySide(emblem, brand, 12, 2).slice(0, 4);
}

function headerLine(state: ConsoleRenderState): string {
  const view = state.viewLabel ?? "CHAT";
  const title = state.sessionTitle || "New session";
  const text = `// ${view}  session ${state.sessionId.slice(-8)}  ${title}`;
  return paint(truncateAnsi(text, state.width), PALETTE.accent, state.depth, { bold: true });
}

function statusLine(state: ConsoleRenderState): string {
  const mode = `[${state.mode.toUpperCase()}]`;
  const access = `[${state.access.toUpperCase()}]`;
  const left = `${mode} ${access} ${state.route} · ${state.model}  ◉ ${state.mood}`;
  const right = state.stopped ? "STOP on" : state.busy ? "working…" : "";
  const room = Math.max(0, state.width - visibleWidth(right) - 1);
  const leftText = truncateAnsi(left, room);
  const styled = [
    paint(mode, PALETTE.accent, state.depth, { bold: true }),
    paint(` ${access}`, PALETTE.muted, state.depth),
    paint(` ${state.route} · ${state.model}`, PALETTE.muted, state.depth),
    paint(`  ◉ ${state.mood}`, state.mood === "alert" ? PALETTE.danger : PALETTE.ember, state.depth),
  ].join("");
  const cleanLeft = truncateAnsi(leftText, room);
  const gap = Math.max(0, state.width - visibleWidth(cleanLeft) - visibleWidth(right));
  return `${styled}${" ".repeat(gap)}${right ? paint(right, state.stopped ? PALETTE.danger : PALETTE.warning, state.depth) : ""}`;
}

function composerLines(state: ConsoleRenderState): string[] {
  const width = Math.max(20, state.width);
  const inner = width - 4;
  const border = state.overlay ? PALETTE.border : PALETTE.accent;
  const top = paint(`╭${"─".repeat(width - 2)}╮`, border, state.depth);
  const bottom = paint(`╰${"─".repeat(width - 2)}╯`, border, state.depth);
  const prompt = "> ";
  const room = Math.max(1, inner - prompt.length);
  const shown = state.composer.length > room ? `…${state.composer.slice(-(room - 1))}` : state.composer;
  const cursor = state.overlay ? "" : "▌";
  const content = `${prompt}${shown}${cursor}`;
  const padded = padAnsi(content, inner);
  const middle = `${paint("│", border, state.depth)} ${paint(padded, PALETTE.bright, state.depth)} ${paint("│", border, state.depth)}`;
  return [top, middle, bottom];
}

function helpLine(state: ConsoleRenderState): string {
  const full = "Ctrl+B nav · Ctrl+R inspect · Ctrl+K palette · Ctrl+O history · Ctrl+E editor · Ctrl+X cancel · Ctrl+Q quit";
  const short = "Ctrl+B nav · Ctrl+K palette · Ctrl+Q quit";
  const text = state.width >= 96 ? full : state.width >= 64 ? full.slice(0, state.width - 1) : short;
  return paint(truncateAnsi(text, state.width), PALETTE.muted, state.depth);
}

function renderItem(item: TranscriptItem, width: number, depth: ColorDepth): string[] {
  const out: string[] = [];
  if (item.role === "tool") {
    const colour = item.status === "ok" ? PALETTE.success : item.status === "failed" || item.status === "denied" ? PALETTE.danger : PALETTE.accent;
    const label = `[tool] ${item.name ?? "tool"}${item.meta ? ` · ${item.meta}` : ""}`;
    const body = item.text.trim();
    const lines = body ? wrapPlain(body, Math.max(10, width - 4)) : [];
    out.push(`${paint("│", colour, depth)} ${paint(truncateAnsi(label, width - 2), colour, depth, { bold: true })}`);
    for (const line of lines.slice(0, 6)) out.push(`${paint("│", colour, depth)} ${paint(truncateAnsi(line, width - 2), PALETTE.muted, depth)}`);
    if (lines.length > 6) out.push(`${paint("│", colour, depth)} ${paint(`… ${lines.length - 6} more line(s)`, PALETTE.muted, depth)}`);
    out.push("");
    return out;
  }
  if (item.role === "plan") {
    out.push(paint(truncateAnsi(item.text, width), PALETTE.accent, depth, { bold: true }));
    out.push("");
    return out;
  }
  if (item.role === "system") {
    for (const line of wrapPlain(item.text, width)) out.push(paint(truncateAnsi(line, width), PALETTE.muted, depth));
    out.push("");
    return out;
  }
  const isYou = item.role === "you";
  const label = isYou ? "YOU" : "FARADAY";
  const colour = isYou ? PALETTE.accent : PALETTE.ember;
  out.push(paint(label, colour, depth, { bold: true }));
  for (const line of wrapPlain(item.text, Math.max(10, width - 2))) {
    out.push(paint(truncateAnsi(line, width), PALETTE.text, depth));
  }
  out.push("");
  return out;
}

function emptyHero(state: ConsoleRenderState, bodyHeight: number): string[] {
  const width = state.width;
  const hero = bodyHeight >= 8 ? faceLines(state) : [];
  const lines: string[] = [];
  for (let i = 0; i < Math.min(3, Math.floor((bodyHeight - hero.length - 3) / 2)); i++) lines.push("");
  const pad = Math.max(0, Math.floor((width - 11) / 2));
  for (const line of hero) lines.push(`${" ".repeat(pad)}${line}`);
  lines.push("");
  const title = "Ask Faraday to build, plan or review.";
  lines.push(paint(padAnsi(truncateAnsi(title, width), width, "center"), PALETTE.text, state.depth, { bold: true }));
  const hint = "Type a request, or /help for commands. Ctrl+K opens the palette.";
  lines.push(paint(padAnsi(truncateAnsi(hint, width), width, "center"), PALETTE.muted, state.depth));
  return lines;
}

function transcriptLines(state: ConsoleRenderState, bodyHeight: number): string[] {
  const width = state.width;
  const lines: string[] = [];
  if (state.items.length === 0 && !state.liveText && !state.busy) {
    lines.push(...emptyHero(state, bodyHeight));
  } else {
    for (const item of state.items) lines.push(...renderItem(item, width, state.depth));
    if (state.liveText || state.busy) {
      lines.push(paint("FARADAY", PALETTE.ember, state.depth, { bold: true }));
      const text = state.liveText || "…";
      for (const line of wrapPlain(text, Math.max(10, width - 2))) {
        lines.push(paint(truncateAnsi(line, width), PALETTE.text, state.depth));
      }
      if (state.busy) lines.push(paint("▌", PALETTE.accent, state.depth));
      lines.push("");
    }
  }
  if (state.message) {
    lines.push(paint(truncateAnsi(state.message, width), PALETTE.warning, state.depth));
  }
  if (lines.length > bodyHeight) {
    const visible = lines.slice(lines.length - bodyHeight);
    const hidden = lines.length - bodyHeight;
    if (visible.length > 0) visible[0] = paint(`… ${hidden} earlier line(s)`, PALETTE.muted, state.depth);
    return visible;
  }
  return lines;
}

function overlayLines(overlay: OverlayState, width: number, height: number, depth: ColorDepth): string[] {
  const inner = Math.max(10, width - 4);
  const lines: string[] = [];
  lines.push(paint(`╭─ ${overlay.title} ${"─".repeat(Math.max(0, width - visibleWidth(overlay.title) - 5))}╮`, PALETTE.accent, depth, { bold: true }));
  const body: string[] = [];
  if (overlay.kind === "approval" && overlay.approval) {
    const action = overlay.approval.action;
    body.push(paint(`[approval] ${action.summary}`, PALETTE.warning, depth, { bold: true }));
    body.push(paint(`risk: ${action.risk}${action.ownerAct ? " · owner act (never covered by a grant)" : ""}`, PALETTE.muted, depth));
    body.push(paint(`tool: ${action.tool} · kind: ${action.kind}`, PALETTE.muted, depth));
    body.push("");
    body.push(paint(`${action.preview.kind}:`, PALETTE.accent, depth));
    for (const line of wrapPlain(action.preview.body || "(no preview)", inner)) body.push(paint(truncateAnsi(line, inner), PALETTE.text, depth));
    body.push("");
    body.push(paint("[y] allow once   [s] allow session   [p] allow project   [n] deny", PALETTE.accentLight, depth, { bold: true }));
  } else if (overlay.kind === "question" && overlay.question) {
    body.push(paint(overlay.question.question, PALETTE.text, depth, { bold: true }));
    if (overlay.question.options && overlay.question.options.length > 0) {
      body.push("");
      overlay.question.options.forEach((option, index) => body.push(paint(`${index + 1}. ${option}`, PALETTE.accentLight, depth)));
    }
    body.push("");
    body.push(paint(`Answer: ${overlay.input ?? ""}▌`, PALETTE.bright, depth));
    body.push(paint("Enter sends · Esc cancels", PALETTE.muted, depth));
  } else if (overlay.items && overlay.items.length > 0) {
    if (overlay.kind === "palette") {
      body.push(paint(`filter: ${overlay.input ?? ""}▌`, PALETTE.accentLight, depth));
      body.push("");
    }
    overlay.items.forEach((item, index) => {
      const selected = index === (overlay.selected ?? 0);
      const label = `${selected ? "› " : "  "}${item.label}${item.hint ? `  ${item.hint}` : ""}`;
      const clean = truncateAnsi(label, inner);
      body.push(selected ? paintBg(padAnsi(clean, inner), PALETTE.ink, PALETTE.accent, depth, true) : paint(clean, item.active ? PALETTE.accentLight : PALETTE.text, depth));
    });
  } else {
    for (const raw of overlay.lines ?? []) {
      for (const line of wrapPlain(raw, inner)) body.push(paint(truncateAnsi(line, inner), PALETTE.text, depth));
    }
  }
  const maxBody = Math.max(1, height - 4);
  // An approval must never look complete when part of it is cut off.
  const shown = body.length > maxBody ? [...body.slice(0, maxBody - 1), paint(truncateAnsi(`… ${body.length - maxBody + 1} more lines not shown. Make the window taller.`, inner), PALETTE.warning, depth)] : body;
  for (const line of shown) lines.push(`${paint("│", PALETTE.border, depth)} ${padAnsi(line, inner)} ${paint("│", PALETTE.border, depth)}`);
  while (lines.length < height - 1) lines.push(`${paint("│", PALETTE.border, depth)} ${" ".repeat(inner)} ${paint("│", PALETTE.border, depth)}`);
  const footer = overlay.footer ?? "Esc closes";
  lines.push(paint(`╰─ ${truncateAnsi(footer, Math.max(4, width - 6))} ${"─".repeat(Math.max(0, width - visibleWidth(footer) - 6))}╯`, PALETTE.border, depth));
  return lines.slice(0, height);
}

export function renderConsole(state: ConsoleRenderState): string[] {
  const width = Math.max(20, state.width);
  const height = Math.max(10, state.height);
  const normalized = { ...state, width, height };
  const top = topbar(normalized);
  const header = headerLine(normalized);
  const status = statusLine(normalized);
  const composer = composerLines(normalized);
  const help = helpLine(normalized);
  const fixed = top.length + 1 + 1 + composer.length + 1;
  const bodyHeight = Math.max(1, height - fixed);
  let body: string[];
  if (normalized.overlay) {
    body = overlayLines(normalized.overlay, width, bodyHeight, normalized.depth);
  } else {
    body = transcriptLines(normalized, bodyHeight);
  }
  while (body.length < bodyHeight) body.push("");
  body = body.slice(0, bodyHeight);
  const all = [...top, header, ...body, status, ...composer, help];
  while (all.length < height) all.push("");
  return all.slice(0, height);
}
