// Block check for windows the virtual desktop driver may see. Pure: it looks at the
// window facts it is given and nothing else. Terminals, Faraday's own windows, banking,
// password managers, keyrings, polkit and pinentry are always blocked. Freebuff and
// DeepAI Code are not blocked (the owner runs them by hand), but get a strike warning.

export type WindowInfo = { wmClass: string; title: string; exe: string; pidTree: string[] };

export type WindowCheck =
  | { blocked: true; reason: string }
  | { blocked: false; extraWarning?: string };

/** Title text that marks a window as one of Faraday's own. */
export const FARADAY_WINDOW_MARKER = "Faraday";

export const STRIKE_WARNING =
  "Automated requests to Freebuff or DeepAI Code can earn strikes against the account. Only the owner should use this window.";

interface BlockRule {
  reason: string;
  pattern: RegExp;
}

const BLOCK_RULES: BlockRule[] = [
  {
    reason: "terminal windows are never driven",
    pattern: /\b(gnome-terminal|xterm|konsole|kitty|alacritty|terminator|tilix|xfce4-terminal|wezterm|foot|urxvt|rxvt|lxterminal|mate-terminal|terminology|qterminal)\b/,
  },
  {
    reason: "password managers are never driven",
    pattern: /\b(keepassxc|keepass|bitwarden|1password|lastpass|enpass|dashlane)\b/,
  },
  {
    reason: "keyring windows are never driven",
    pattern: /\b(gnome-keyring|seahorse|kwallet|kwalletmanager|ksecrets)\b/,
  },
  {
    reason: "polkit authentication windows are never driven",
    pattern: /polkit/,
  },
  {
    reason: "pinentry passphrase windows are never driven",
    pattern: /pinentry/,
  },
  {
    reason: "banking windows are never driven",
    pattern: /\b(bank|banking|chase|wells fargo|hsbc|barclays|santander|monzo|revolut|citibank|capital one)\b/,
  },
];

const STRIKE_PATTERN = /\b(freebuff|deepai)/;

function fields(w: WindowInfo): string[] {
  return [w.wmClass, w.title, w.exe, ...w.pidTree].map((s) => s.toLowerCase());
}

export function checkWindow(w: WindowInfo): WindowCheck {
  const values = fields(w);
  const lowerTitle = w.title.toLowerCase();

  if (w.title.includes(FARADAY_WINDOW_MARKER) || w.wmClass.toLowerCase().startsWith("faraday")) {
    return { blocked: true, reason: "Faraday's own windows are never driven" };
  }
  for (const rule of BLOCK_RULES) {
    if (values.some((v) => rule.pattern.test(v))) {
      return { blocked: true, reason: rule.reason };
    }
  }
  if (values.some((v) => STRIKE_PATTERN.test(v)) || STRIKE_PATTERN.test(lowerTitle)) {
    return { blocked: false, extraWarning: STRIKE_WARNING };
  }
  return { blocked: false };
}
