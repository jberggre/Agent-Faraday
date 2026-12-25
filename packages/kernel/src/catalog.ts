// First-party packs, connectors, agents and the Today brief.
// Every status here is honest: experimental or unavailable until proven.

import type { ConnectorRecord, PackRecord, Passport } from "@faraday/protocol";
import type { Store } from "./store.ts";

export function defaultPacks(): PackRecord[] {
  return [
    {
      id: "operations",
      name: "Operations",
      description: "Health checks, local backup copies, watchman secret scans and config inspection. Restore drills are not built yet.",
      enabled: true,
      permissions: ["read workspace", "run approved checks", "write local backups"],
      status: "experimental",
      tools: ["ops_check", "ops_backup", "ops_watchman"],
    },
    {
      id: "accounts-outbox",
      name: "Accounts & Outbox",
      description: "Mail drafts stored locally. Outbound email is not available yet because no mail transport is configured; account connections are not built.",
      enabled: true,
      permissions: ["read accounts (not built)", "create local drafts"],
      status: "experimental",
      tools: ["accounts_list", "mail_draft"],
    },
    {
      id: "web-helpers",
      name: "Web Helpers",
      description: "Experimental browser drivers for Gemini and Copilot image requests.",
      enabled: false,
      permissions: ["browser profile", "network"],
      status: "experimental",
      tools: ["web_helper_image"],
    },
    {
      id: "desktop-control",
      name: "Desktop Control",
      description: "Screen, pointer and keyboard behind an expiring owner grant. X11 only.",
      enabled: false,
      permissions: ["screen", "pointer", "keyboard"],
      status: "unavailable",
      tools: [],
    },
    {
      id: "voice-live",
      name: "Voice & Live",
      description: "Nebula presence layer and captions. Local speech sidecars are not built yet.",
      enabled: true,
      permissions: ["microphone (optional)", "speaker (optional)"],
      status: "experimental",
      tools: ["live_view"],
    },
    {
      id: "site-builder",
      name: "Site Builder",
      description: "Scaffold, preview and publish a small static site. Publishing stays an owner act.",
      enabled: false,
      permissions: ["write workspace", "preview"],
      status: "experimental",
      tools: ["site_scaffold", "site_preview"],
    },
  ];
}

export function defaultConnectors(store: Store): ConnectorRecord[] {
  const customRaw = store.getMeta("connectors");
  const custom: ConnectorRecord[] = [];
  if (customRaw) {
    try {
      const parsed = JSON.parse(customRaw) as ConnectorRecord[];
      if (Array.isArray(parsed)) custom.push(...parsed);
    } catch {
      // ignore
    }
  }
  const builtin: ConnectorRecord[] = [
    {
      id: "google-accounts",
      name: "Google Calendar, Tasks and unread mail",
      kind: "account",
      enabled: false,
      status: "not-configured",
      scopes: ["calendar.read", "tasks.read", "mail.read"],
      note: "Read-only. Connect OAuth credentials to enable.",
      sharedWith: [],
    },
    {
      id: "microsoft-accounts",
      name: "Microsoft 365 accounts",
      kind: "account",
      enabled: false,
      status: "not-configured",
      scopes: ["calendar.read", "tasks.read", "mail.read"],
      note: "Read-only. Connect OAuth credentials to enable.",
      sharedWith: [],
    },
    {
      id: "imap-mail",
      name: "IMAP mail headers",
      kind: "account",
      enabled: false,
      status: "not-configured",
      scopes: ["mail.headers"],
      note: "Read-only unread sender headers. Credentials stay in the secrets broker.",
      sharedWith: [],
    },
    {
      id: "caldav",
      name: "CalDAV calendar",
      kind: "account",
      enabled: false,
      status: "not-configured",
      scopes: ["calendar.read"],
      note: "Read-only private calendar address.",
      sharedWith: [],
    },
    {
      id: "telegram",
      name: "Telegram channel",
      kind: "channel",
      enabled: false,
      status: "not-configured",
      scopes: ["notifications", "approvals"],
      note: "Owner allowlist only. Token stays in the secrets broker.",
      sharedWith: [],
    },
    {
      id: "gemini-web",
      name: "Gemini web helper (experimental)",
      kind: "web-helper",
      enabled: false,
      status: "experimental",
      scopes: ["image requests"],
      note: "Browser driver. Off until a live proof passes and the owner enables it.",
      sharedWith: [],
    },
    {
      id: "copilot-web",
      name: "Copilot web helper (experimental)",
      kind: "web-helper",
      enabled: false,
      status: "experimental",
      scopes: ["image requests"],
      note: "Browser driver. Off until a live proof passes and the owner enables it.",
      sharedWith: [],
    },
    {
      id: "hermes-share",
      name: "Share memory and connectors with Hermes Agent",
      kind: "share",
      enabled: false,
      status: "not-configured",
      scopes: ["memory.export", "connectors.export"],
      note: "Writes a redacted export to a folder you choose. Nothing is sent automatically.",
      sharedWith: ["hermes"],
    },
    {
      id: "mcp-local",
      name: "Local MCP servers",
      kind: "mcp",
      enabled: false,
      status: "not-configured",
      scopes: ["tools"],
      note: "No MCP server is configured, and live MCP transport is not built in this version.",
      sharedWith: [],
    },
  ];
  const seen = new Set(builtin.map((c) => c.id));
  return [...builtin, ...custom.filter((c) => !seen.has(c.id))];
}

export interface DeviceShape {
  id: string;
  name: string;
  kind: "browser" | "phone" | "node" | "ide";
  scopes: string[];
  pairedAt: number;
  lastSeenAt?: number;
  revoked: boolean;
  tokenPreview: string;
  tokenHash?: string;
}

export function defaultDevices(store: Store): DeviceShape[] {
  const raw = store.getMeta("devices");
  if (raw) {
    try {
      const parsed = JSON.parse(raw) as DeviceShape[];
      if (Array.isArray(parsed) && parsed.length > 0) return parsed;
    } catch {
      // seed below
    }
  }
  const seed: DeviceShape[] = [
    {
      id: "device_local_browser",
      name: "This browser (local)",
      kind: "browser",
      scopes: ["view", "approve", "chat"],
      pairedAt: Math.floor(Date.now() / 1000),
      lastSeenAt: Math.floor(Date.now() / 1000),
      revoked: false,
      tokenPreview: "local-session",
    },
  ];
  store.setMeta("devices", JSON.stringify(seed));
  return seed;
}

export function packStatusFromPassports(packs: PackRecord[], passports: Passport[]): PackRecord[] {
  const byId = new Map(passports.map((p) => [`${p.subjectType}:${p.subjectId}`, p]));
  return packs.map((pack) => {
    const passport = byId.get(`pack:${pack.id}`);
    if (!passport) return pack;
    if (passport.status === "proven") return { ...pack, status: "proven" };
    if (passport.status === "unavailable") return { ...pack, status: "unavailable" };
    return { ...pack, status: "experimental" };
  });
}
