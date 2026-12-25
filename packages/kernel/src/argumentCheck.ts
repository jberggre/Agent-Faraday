// Checked before the owner is asked: a call with a missing or wrongly typed argument can only fail, so it should not
// cost an approval, and the model needs to hear exactly what to send.

interface Schema {
  required?: unknown;
  properties?: Record<string, { type?: unknown }>;
}

function fits(value: unknown, type: unknown): boolean {
  switch (type) {
    case "string":
      return typeof value === "string";
    case "number":
    case "integer":
      // Tools read a number written as text, so it passes.
      return typeof value === "number" || (typeof value === "string" && value.trim() !== "" && Number.isFinite(Number(value)));
    case "boolean":
      return typeof value === "boolean";
    case "array":
      return Array.isArray(value);
    case "object":
      return typeof value === "object" && !Array.isArray(value);
    default:
      return true;
  }
}

const kindOf = (value: unknown): string => (Array.isArray(value) ? "array" : typeof value);

/** What is wrong with a call's arguments, in words the model can act on, or null. */
export function argumentProblem(tool: string, parameters: Record<string, unknown>, args: Record<string, unknown>): string | null {
  const schema = parameters as Schema;
  const properties = schema.properties ?? {};
  const required = Array.isArray(schema.required) ? schema.required.filter((key): key is string => typeof key === "string") : [];
  const given = (key: string): boolean => args[key] !== undefined && args[key] !== null;
  const missing = required.filter((key) => !given(key));
  const wrong = Object.entries(properties).filter(([key, property]) => given(key) && !fits(args[key], property.type));
  if (missing.length === 0 && wrong.length === 0) return null;
  const faults = [
    ...(missing.length > 0 ? [`you left out ${missing.join(" and ")}`] : []),
    ...wrong.map(([key, property]) => `${key} must be of type ${String(property.type)}, not ${kindOf(args[key])}`),
  ];
  const named = (key: string): string => (typeof properties[key]?.type === "string" ? `${key} (${String(properties[key].type)})` : key);
  // What was missing goes first: a long value sent ahead of it is what tends to push it out.
  const order = [...new Set([...missing, ...required, ...wrong.map(([key]) => key)])].map(named);
  const [first, ...rest] = order;
  const send = first === undefined ? "" : ` with ${first}${rest.length > 0 ? ` first, then ${rest.join(", then ")}` : ""}`;
  return `Not done: ${faults.join("; ")}. Nothing was changed. Send ${tool} again${send}.`;
}
