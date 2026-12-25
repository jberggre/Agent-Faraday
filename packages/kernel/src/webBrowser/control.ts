// The browser as the service sees it: its tools, the owner's switches and the window for signing in.

import type { FarConfig } from "@faraday/protocol";
import type { ToolDefinition } from "../tools.ts";
import { findBrowser, WebBrowser, type BrowserOptions } from "./session.ts";
import { readBrowserSettings, writeBrowserSettings, type BrowserSettings } from "./settings.ts";
import { createBrowserTools } from "./tools.ts";

export type BrowserStatus = BrowserSettings & { found: string | null };

export interface BrowserHost {
  dataDir: string;
  config: { config: FarConfig };
  audit: (kind: string, summary: string, options: Record<string, never>) => unknown;
}

export class BrowserControl {
  /** Faraday's own port, set by the server. No preview opens on it, or where the models answer. */
  listenPort = 3210;
  private readonly host: BrowserHost;
  private readonly browser: WebBrowser;

  constructor(host: BrowserHost, tools: Map<string, ToolDefinition>, options: Partial<BrowserOptions> = {}) {
    this.host = host;
    this.browser = new WebBrowser({ ...options, dataDir: host.dataDir, blockedPorts: () => this.ownPorts() });
    for (const tool of createBrowserTools(this.browser, host.dataDir)) tools.set(tool.name, tool);
  }

  private ownPorts(): number[] {
    const used = JSON.stringify(this.host.config.config.models).matchAll(/(?:127\.0\.0\.1|localhost|\[::1\]):(\d+)/g);
    return [this.listenPort, 3210, 11434, 1234, 8080, 8188, ...[...used].map((match) => Number(match[1]))];
  }

  status(): BrowserStatus {
    return { ...readBrowserSettings(this.host.dataDir), found: findBrowser() ?? null };
  }

  async set(patch: Partial<BrowserSettings>): Promise<BrowserStatus> {
    const next = writeBrowserSettings(this.host.dataDir, patch);
    if (!next.enabled) await this.browser.close();
    this.host.audit("preferences.update", `Browser ${next.enabled ? "on" : "off"}, previews ${next.preview ? "allowed" : "not allowed"}`, {});
    return this.status();
  }

  /** The window, for the owner to sign in to sites ahead of time. */
  async openWindow(): Promise<void> {
    if (!readBrowserSettings(this.host.dataDir).enabled) throw new Error("Switch the browser on first.");
    await this.browser.openForOwner();
  }

  close(): void {
    void this.browser.close();
  }
}
