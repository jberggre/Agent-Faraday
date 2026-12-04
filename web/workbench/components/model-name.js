/* A readable name for a model tag, with its size and whether it is dense or a
 * mixture of experts (MoE). Pure so every card, node and picker row can share
 * it. "gemma4:12b" and "gemma4:26b-a4b" are different models and must not both
 * read "Gemma 4".
 */

const PROVIDER_PREFIXES = new Set(["ollama", "local", "lmstudio", "llamacpp"]);

function prettyFamily(raw) {
  return String(raw || "")
    .split(/[-_]/)
    .filter(Boolean)
    .map((word) => {
      const match = word.match(/^([a-z]*)(\d[\d.]*)?([a-z]*)$/i);
      if (!match) return word;
      const [, letters, digits, rest] = match;
      if (!letters && digits) return `${digits}${rest}`.toUpperCase();
      if (letters.length <= 1 && digits) return `${letters.toUpperCase()}${digits}${rest}`;
      const head = letters.charAt(0).toUpperCase() + letters.slice(1);
      return [head, digits, rest].filter(Boolean).join(" ");
    })
    .join(" ");
}

function parseSize(tag) {
  const text = String(tag || "").toLowerCase();
  // "26b-a4b": 26 billion parameters, 4 billion active per token, so a mixture of experts.
  const moe = text.match(/(^|[^a-z0-9.])(\d+(?:\.\d+)?)b-a(\d+(?:\.\d+)?)b(?![a-z0-9])/);
  if (moe) return { size: `${moe[2]}B`, active: `${moe[3]}B`, kind: "moe" };
  const named = text.match(/(^|[^a-z0-9.])(\d+x\d+(?:\.\d+)?)b(?![a-z0-9])/);
  if (named) return { size: named[2].toUpperCase().replace("B", "B"), active: "", kind: "moe" };
  const dense = text.match(/(^|[^a-z0-9.])([e]?\d+(?:\.\d+)?)b(?![a-z0-9])/);
  if (dense) {
    const size = `${dense[2].toUpperCase()}B`.replace("BB", "B");
    return { size, active: "", kind: /moe/.test(text) ? "moe" : "dense" };
  }
  return { size: "", active: "", kind: /moe/.test(text) ? "moe" : "" };
}

/**
 * @param {string} id a model tag such as "gemma4:26b-a4b", optionally with a provider prefix
 * @returns {{ family: string, size: string, active: string, kind: "dense"|"moe"|"", text: string }}
 */
export function describeModel(id) {
  let value = String(id ?? "").trim();
  if (!value || value === "none") return { family: "", size: "", active: "", kind: "", text: "" };
  const parts = value.split(":");
  if (parts.length > 1 && PROVIDER_PREFIXES.has(parts[0].toLowerCase())) parts.shift();
  value = parts.join(":");
  if (!value.includes(":")) {
    // A hosted id such as "claude-sonnet-4" has no tag; a bare local family ("gemma4") does not either.
    const looksLocal = /^[a-z]+\d[\d.]*$/i.test(value);
    return looksLocal
      ? { family: prettyFamily(value), size: "", active: "", kind: "", text: prettyFamily(value) }
      : { family: value, size: "", active: "", kind: "", text: value };
  }
  const [rawName, ...rest] = value.split(":");
  const hfMatch = rawName.match(/^(?:hf\.co|huggingface\.co)\/[^/]+\/(.+)$/i);
  let name = rawName;
  let sizeSource = rest.join(":");
  if (hfMatch) {
    let repo = hfMatch[1].replace(/[-_](?:gguf|fp16|bf16|f16|q\d[^-_/]*|it|instruct|chat|base)$/gi, "");
    // Repeat once in case of stacked suffixes like "-it-GGUF".
    repo = repo.replace(/[-_](?:gguf|fp16|bf16|f16|q\d[^-_/]*|it|instruct|chat|base)$/gi, "");
    const sizeInRepo = parseSize(repo);
    if (sizeInRepo.size) {
      sizeSource = `${repo}:${sizeSource}`;
      repo = repo.replace(/[-_](?:\d+(?:\.\d+)?b-a\d+(?:\.\d+)?b|\d+x\d+(?:\.\d+)?b|[e]?\d+(?:\.\d+)?b)(?=$|[-_])/i, "");
    }
    name = repo;
  }
  const family = prettyFamily(name);
  const { size, active, kind } = parseSize(sizeSource);
  if (!size) return { family, size: "", active: "", kind, text: family };
  const detail = kind === "moe"
    ? `${size} MoE${active ? ` (${active} active)` : ""}`
    : `${size} dense`;
  return { family, size, active, kind, text: `${family} · ${detail}` };
}

/** The label for a place with room for one line. */
export function modelText(id) {
  return describeModel(id).text || String(id || "");
}
