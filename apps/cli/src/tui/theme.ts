// Terminal palette and ANSI helpers for the Faraday console. The colours match
// the old Textual console: black backdrop, cyan accent, amber warning, blue and
// orange eye.

export type ColorDepth = "truecolor" | "256" | "16" | "plain";

export const PALETTE = {
  ink: "#000000",
  panel: "#0B132B",
  panelRaised: "#101B35",
  border: "#24405F",
  muted: "#A9BDD8",
  text: "#F1F7FF",
  bright: "#FFFFFF",
  accent: "#63E6FF",
  accentLight: "#B8F2FF",
  warning: "#FFD08F",
  danger: "#FF97A8",
  success: "#86F0C6",
  violet: "#C4B5FD",
  ember: "#FFB066",
  eyeBlue: "#4FC3F7",
  eyeOrange: "#FF8A65",
  blueElectric: "#3B9EFF",
  orangeHot: "#FF7A1A",
} as const;

export function hexToRgb(hex: string): [number, number, number] {
  const value = hex.replace("#", "");
  return [parseInt(value.slice(0, 2), 16), parseInt(value.slice(2, 4), 16), parseInt(value.slice(4, 6), 16)];
}

export function detectColorDepth(env: NodeJS.ProcessEnv = process.env, isTty = Boolean(process.stdout.isTTY)): ColorDepth {
  if (env.NO_COLOR !== undefined && env.NO_COLOR !== "") return "plain";
  if (env.FARADAY_COLOR === "plain" || env.FARADAY_COLOR === "16" || env.FARADAY_COLOR === "256" || env.FARADAY_COLOR === "truecolor") {
    return env.FARADAY_COLOR;
  }
  if (!isTty) return "plain";
  const colorterm = (env.COLORTERM ?? "").toLowerCase();
  if (colorterm.includes("truecolor") || colorterm.includes("24bit")) return "truecolor";
  const term = (env.TERM ?? "").toLowerCase();
  if (term.includes("direct") || term.includes("kitty") || term.includes("wezterm") || term.includes("alacritty")) return "truecolor";
  if (term.includes("256")) return "256";
  if (env.FORCE_COLOR === "3") return "truecolor";
  if (env.FORCE_COLOR === "2") return "256";
  if (env.FORCE_COLOR === "1") return "16";
  return "truecolor";
}

function ansi256(rgb: readonly [number, number, number]): number {
  const r = Math.round((rgb[0] / 255) * 5);
  const g = Math.round((rgb[1] / 255) * 5);
  const b = Math.round((rgb[2] / 255) * 5);
  return 16 + 36 * r + 6 * g + b;
}

function ansi16(rgb: readonly [number, number, number]): number {
  const bright = Math.max(rgb[0], rgb[1], rgb[2]) > 150;
  const r = rgb[0] > 110 ? 1 : 0;
  const g = rgb[1] > 110 ? 1 : 0;
  const b = rgb[2] > 110 ? 1 : 0;
  return (bright ? 90 : 30) + r + 2 * g + 4 * b;
}

export function fgCode(hex: string, depth: ColorDepth): string {
  if (depth === "plain") return "";
  const rgb = hexToRgb(hex);
  if (depth === "16") return `\x1b[${ansi16(rgb)}m`;
  if (depth === "256") return `\x1b[38;5;${ansi256(rgb)}m`;
  return `\x1b[38;2;${rgb[0]};${rgb[1]};${rgb[2]}m`;
}

export function bgCode(hex: string, depth: ColorDepth): string {
  if (depth === "plain") return "";
  const rgb = hexToRgb(hex);
  if (depth === "16") return `\x1b[${ansi16(rgb) + 10}m`;
  if (depth === "256") return `\x1b[48;5;${ansi256(rgb)}m`;
  return `\x1b[48;2;${rgb[0]};${rgb[1]};${rgb[2]}m`;
}

export function paint(text: string, hex: string, depth: ColorDepth, options: { bold?: boolean; dim?: boolean; underline?: boolean } = {}): string {
  if (depth === "plain") return text;
  const codes = [fgCode(hex, depth)];
  if (options.bold) codes.push("\x1b[1m");
  if (options.dim) codes.push("\x1b[2m");
  if (options.underline) codes.push("\x1b[4m");
  return `${codes.join("")}${text}\x1b[0m`;
}

export function paintBg(text: string, fgHex: string, bgHex: string, depth: ColorDepth, bold = false): string {
  if (depth === "plain") return text;
  return `${fgCode(fgHex, depth)}${bgCode(bgHex, depth)}${bold ? "\x1b[1m" : ""}${text}\x1b[0m`;
}

export function stripAnsi(text: string): string {
  // eslint-disable-next-line no-control-regex
  return text.replace(/\x1b\[[0-9;?]*[ -/]*[@-~]/g, "");
}

export function visibleWidth(text: string): number {
  return [...stripAnsi(text)].length;
}

export function padAnsi(text: string, width: number, align: "left" | "right" | "center" = "left"): string {
  const clean = stripAnsi(text);
  const len = [...clean].length;
  if (len >= width) return truncateAnsi(text, width);
  const gap = width - len;
  if (align === "right") return `${" ".repeat(gap)}${text}`;
  if (align === "center") {
    const left = Math.floor(gap / 2);
    return `${" ".repeat(left)}${text}${" ".repeat(gap - left)}`;
  }
  return `${text}${" ".repeat(gap)}`;
}

export function truncateAnsi(text: string, width: number, ellipsis = "…"): string {
  if (width <= 0) return "";
  if (visibleWidth(text) <= width) return text;
  // Keep ANSI styling simple: truncate the plain text and re-apply no partial
  // escape sequences. Callers style after truncation when colour matters.
  const clean = stripAnsi(text);
  const chars = [...clean];
  if (width <= 1) return chars.slice(0, width).join("");
  return `${chars.slice(0, width - 1).join("")}${ellipsis}`;
}

export function wrapPlain(text: string, width: number): string[] {
  const max = Math.max(4, width);
  const out: string[] = [];
  for (const rawLine of text.replace(/\r\n/g, "\n").split("\n")) {
    if (rawLine.length === 0) {
      out.push("");
      continue;
    }
    const words = rawLine.split(/(\s+)/);
    let line = "";
    for (const word of words) {
      if (!word) continue;
      if (line.length + word.length <= max) {
        line += word;
        continue;
      }
      if (line.trim().length > 0) {
        out.push(line.trimEnd());
        line = "";
      }
      if (word.length > max) {
        let rest = word;
        while (rest.length > max) {
          out.push(rest.slice(0, max));
          rest = rest.slice(max);
        }
        line = rest;
      } else {
        line = word.trimStart();
      }
    }
    out.push(line.trimEnd());
  }
  return out.length > 0 ? out : [""];
}

export function sideBySide(left: string[], right: string[], leftWidth: number, gap = 2): string[] {
  const rows = Math.max(left.length, right.length);
  const out: string[] = [];
  for (let i = 0; i < rows; i++) {
    const l = padAnsi(left[i] ?? "", leftWidth);
    const r = right[i] ?? "";
    out.push(`${l}${" ".repeat(gap)}${r}`);
  }
  return out;
}
