export function mergeDeltas(events = []) {
  const segments = [];
  let text = "";
  let hasDelta = false;
  for (const event of events || []) {
    if (event?.kind === "run.delta") {
      text += String(event.data?.text ?? "");
      hasDelta = true;
    } else if (event?.kind === "run.tool" || event?.kind === "run.approval") {
      if (hasDelta) segments.push(text);
      text = "";
      hasDelta = false;
    }
  }
  if (hasDelta) segments.push(text);
  return segments;
}

export function liveText(events = []) {
  let text = "";
  for (const event of events || []) {
    if (event?.kind === "run.delta") text += String(event.data?.text ?? "");
    else if (event?.kind === "run.tool" || event?.kind === "run.approval") text = "";
  }
  return text;
}

export function friendlyFailure(reason, steps) {
  const raw = String(reason ?? "").trim();
  if (!raw) return "It stopped without a reason being recorded.";
  if (raw === "model returned no text or tool call") {
    return "The model stopped without giving an answer.";
  }
  const spentSteps = raw.match(/step budget spent(?: \((\d+)\))?/i);
  if (spentSteps) {
    const count = spentSteps[1] || (Number.isFinite(Number(steps)) && Number(steps) > 0 ? Number(steps) : "");
    if (count) return `It used all ${count} steps before finishing.`;
  }
  if (/runtime budget spent/i.test(raw)) return "It ran out of time before finishing.";
  if (/tool_loop/i.test(raw)) return "It got stuck repeating the same action.";
  if (/^policy_refused/i.test(raw)) return "A safety rule refused what it tried.";
  if (/^run refused:/i.test(raw)) {
    return `${raw[0].toUpperCase()}${raw.slice(1).replace(/[.!?]*$/, "")}.`;
  }
  return `${raw[0].toUpperCase()}${raw.slice(1).replace(/[.!?]*$/, "")}.`;
}
