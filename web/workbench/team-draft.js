import { describeModel } from "./components/model-name.js";
/** Pure functions for building and applying a team-draft on a tree. */

/** @returns {{ changes: Array }} */
export function emptyDraft() {
  return { changes: [] };
}

/** Return a new draft with *change* applied (never mutates).

A change replaces an earlier change that has the same `op` and `position`.
For `add_position` the key is `{ op, id }` instead.
*/
export function applyChange(draft, change) {
  const idx = draft.changes.findIndex((c) => {
    if (c.op !== change.op) return false;
    if (change.op === "add_position") return c.id === change.id;
    return c.position === change.position;
  });

  const newChanges = idx >= 0
    ? draft.changes.map((c, i) => (i === idx ? change : c))
    : [...draft.changes, change];

  return { changes: newChanges };
}

/** Number of pending changes in a draft. */
export function draftSize(draft) {
  return draft.changes.length;
}

/** Deep-copy *tree* and apply every change in *draft*, returning the result. */
export function draftedTree(tree, draft) {
  const out = JSON.parse(JSON.stringify(tree));

  for (const c of draft.changes) {
    if (c.op === "model") {
      const pos = out.positions.find((p) => p.id === c.position);
      if (pos) pos.model = c.model;
    } else if (c.op === "hands_to") {
      const pos = out.positions.find((p) => p.id === c.position);
      if (pos) pos.hands_to = [...c.helpers];
    } else if (c.op === "reports_to") {
      // Move position *c.position* from its old parent to *c.to*.
      const target = out.positions.find((p) => p.id === c.position);
      if (!target) continue;

      // Remove from old parent's reports list.
      for (const p of out.positions) {
        p.reports = p.reports.filter((r) => r !== c.position);
      }

      // Set reports_to on the target. The front desk stays drawn under the
      // owner; any other seat is drawn where it reports.
      target.reports_to = c.to;
      if (!target.front_desk) target.shown_under = c.to;

      // Append to new parent's reports list.
      const parent = out.positions.find((p) => p.id === c.to);
      if (parent) {
        parent.reports.push(c.position);
      }
    } else if (c.op === "chat") {
      const pos = out.positions.find((p) => p.id === c.position);
      if (pos) pos.chat = [...c.chat];
    } else if (c.op === "add_position") {
      const newPos = {
        id: c.id,
        name: c.name,
        model: c.model ?? null,
        reports_to: c.reports_to ?? null,
        shown_under: c.reports_to ?? null,
        front_desk: false,
        reports: [],
        chat: [],
        hands_to: [],
        tasks: [c.task_id],
        vision: false,
      };

      // Add to parent's reports list.
      const parent = out.positions.find((p) => p.id === c.reports_to);
      if (parent) {
        parent.reports.push(c.id);
      }

      out.positions.push(newPos);
    }
  }

  return out;
}

/** The seats the Team page draws under *parentId*, the front desk first.

A position is drawn under its `shown_under` seat. The front desk is drawn under
the owner while its `reports_to` (who gets the requests it cannot place) stays
where it is. A tree without `shown_under` is drawn by `reports_to`, as before.
*/
export function shownChildren(tree, parentId) {
  const kids = (tree.positions || []).filter((p) => (p.shown_under ?? p.reports_to) === parentId);
  return [...kids.filter((p) => p.front_desk), ...kids.filter((p) => !p.front_desk)];
}

/** Return *id* plus every id under it in the tree. */
export function subtreeIds(tree, id) {
  const ids = [id];
  const pos = tree.positions.find((p) => p.id === id);
  if (!pos) return ids;

  for (const childId of pos.reports) {
    ids.push(...subtreeIds(tree, childId));
  }
  return ids;
}

/** Return `["owner", ...position ids]` that *id* can report to, excluding its own subtree. */
export function reportsToOptions(tree, id) {
  const excluded = new Set(subtreeIds(tree, id));
  const opts = ["owner"];

  for (const p of tree.positions) {
    if (p.id === tree.root) continue; // skip the root position itself
    if (!excluded.has(p.id)) {
      opts.push(p.id);
    }
  }

  // Remove "owner" when the id IS the owner position.
  if (id === "owner") {
    return opts.filter((o) => o !== "owner");
  }

  return opts;
}

/** Return helper options for a position: helpers not already in hands_to,
with `disabled: true` when state is `"blocked"`.

For an images position (`kind === "images"`) the source of options is
`position.options` (an array of provider-id strings) rather than
`tree.helpers`.  Each option is emitted as `{ name, state: "available", disabled: false }`
so the UI can reuse the same chip/button rendering.
*/
export function helperOptions(tree, positionId) {
  const pos = tree.positions.find((p) => p.id === positionId);
  if (!pos) return [];

  // Images positions use provider ids from options, not helpers.
  if (pos.kind === "images") {
    const taken = new Set(pos.hands_to || []);
    const opts = pos.options || [];
    return opts
      .filter((id) => !taken.has(id))
      .map((id) => ({
        name: id,
        state: "available",
        disabled: false,
        reason: null,
      }));
  }

  const taken = new Set(pos.hands_to);
  return tree.helpers
    .filter((h) => !taken.has(h.name))
    .map((h) => ({
      name: h.name,
      state: h.state,
      disabled: h.state === "blocked",
      reason: h.reason ?? null,
    }));
}

/** Return a new list with the item at *index* moved by *delta* (up or down). */
export function moveItem(list, index, delta) {
  if (list.length === 0) return [];
  const from = Math.max(0, Math.min(index, list.length - 1));
  const to = Math.max(0, Math.min(from + delta, list.length - 1));
  if (from === to) return [...list];

  const item = list[from];
  const rest = list.filter((_, i) => i !== from);
  rest.splice(to, 0, item);
  return rest;
}

/** Return a new list with the item at *index* removed. */
export function removeItem(list, index) {
  if (list.length === 0) return [];
  const i = Math.max(0, Math.min(index, list.length - 1));
  return [...list.slice(0, i), ...list.slice(i + 1)];
}

/**
 * Change one position's helper chain, starting from the chain as it is on screen
 * (the tree with the draft applied), not from an earlier change.
 * action is {kind: "up" | "down" | "remove", index} or {kind: "add", helper}.
 */
export function editHands(tree, draft, position, action) {
  const pos = draftedTree(tree, draft).positions.find((p) => p.id === position);
  if (!pos) return draft;
  const current = [...(pos.hands_to || [])];
  let next = current;
  if (action.kind === "up") next = moveItem(current, action.index, -1);
  else if (action.kind === "down") next = moveItem(current, action.index, 1);
  else if (action.kind === "remove") next = removeItem(current, action.index);
  else if (action.kind === "add") {
    if (!action.helper || current.includes(action.helper)) return draft;
    next = [...current, action.helper];
  } else return draft;
  return applyChange(draft, { op: "hands_to", position, helpers: next });
}

/**
 * Change one position's chat provider chain, starting from the chain as it is on screen
 * (the tree with the draft applied), not from an earlier change.
 * action is {kind: "up" | "down" | "remove", index} or {kind: "add", provider}.
 */
export function editChat(tree, draft, position, action) {
  const pos = draftedTree(tree, draft).positions.find((p) => p.id === position);
  if (!pos) return draft;
  const current = [...(pos.chat || [])];
  let next = current;
  if (action.kind === "up") next = moveItem(current, action.index, -1);
  else if (action.kind === "down") next = moveItem(current, action.index, 1);
  else if (action.kind === "remove") next = removeItem(current, action.index);
  else if (action.kind === "add") {
    if (!action.provider || current.includes(action.provider)) return draft;
    next = [...current, action.provider];
  } else return draft;
  return applyChange(draft, { op: "chat", position, chat: next });
}

/** Return provider ids from *providers* that are not already in the position's chat list.
 * *providers* is an array of {id, model, hosted} objects (from GET /v1/workbench/models).
 */
export function chatOptions(tree, positionId, providers) {
  const pos = tree.positions.find((p) => p.id === positionId);
  if (!pos) return [];

  const taken = new Set(pos.chat || []);
  return providers.filter((p) => !taken.has(p.id)).map((p) => p.id);
}

/** Derive a human-readable label for *model* using the catalogue (providers array).
 *
 * - "Qwen 3.6 · 35B MoE (3B active) · local" — the family, size and dense/MoE
 *   kind from describeModel, then "local" when the model is found under a
 *   provider with hosted=false, or when it is not found in the catalogue at all.
 * - "... · cloud" — when the model is found under a provider with hosted=true.
 * - "no model" — for "" or "none".
 */
export function modelLabel(model, catalogue) {
  if (!model || model === "none") return "no model";

  const base = describeModel(model).text || model.split(":")[0];
  // The catalogue is either the server's providers (each holding models) or a flat list of model rows.
  const rows = (Array.isArray(catalogue) ? catalogue : []).flatMap((p) =>
    Array.isArray(p.models) ? p.models.map((m) => ({ ...m, hosted: p.hosted })) : [p],
  );
  const found = rows.find((p) => p.model === model);

  let suffix;
  if (found && found.hosted) {
    suffix = "cloud";
  } else {
    suffix = "local";
  }

  return `${base} · ${suffix}`;
}

/** Return advice items whose `position` equals *id*. */
export function adviceForPosition(advice, id) {
  return Array.isArray(advice) ? advice.filter((a) => a.position === id) : [];
}

/** The body for POST /workbench/team/apply, or null when there is nothing valid to send. */
export function applyRequest(preview, confirm) {
  const id = preview && typeof preview.preview_id === "string" ? preview.preview_id : "";
  const phrase = String(confirm || "").trim();
  if (!id || !phrase) return null;
  return { preview_id: id, confirm: phrase };
}

/**
 * Apply a suggestion's change to the draft.
 * Returns `{ ok, draft, error }`; when the change cannot be applied the draft comes back unchanged.
 */
export function useAdvice(tree, draft, advice) {
  const change = advice && typeof advice === "object" ? advice.change : null;
  if (!change || typeof change !== "object") {
    return { ok: false, draft, error: "This suggestion has no change to apply." };
  }
  const ids = new Set((tree?.positions || []).map((p) => p.id));
  if (change.op !== "add_position" && !ids.has(change.position)) {
    return { ok: false, draft, error: `The position ${String(change.position)} is not in the team.` };
  }
  try {
    return { ok: true, draft: applyChange(draft, change), error: "" };
  } catch (error) {
    return { ok: false, draft, error: `The change could not be applied: ${error?.message || error}` };
  }
}

/** The advice list without the item at *index* (a new list). */
export function withoutAdvice(advice, index) {
  return (Array.isArray(advice) ? advice : []).filter((_, i) => i !== index);
}
