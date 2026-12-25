import { useState } from "react";
import type { BootstrapState, DeviceRecord } from "@faraday/protocol";
import { apiPost } from "../api.ts";
import { useConnections } from "../connections.ts";
import { isOffered, isHandOffHelper } from "../offered.ts";
import type { NotifyFn } from "../types.ts";
import { Badge, Button, Card, Icon, Modal, SectionHeader, Toggle, fmtDateTime, statusTone, EmptyState } from "../ui.tsx";
import { WrappedAppsPanel } from "../HarnessPanels.tsx";
import { ConnectToolsPanel } from "./ConnectTools.tsx";
import { ToolServersPanel } from "./ToolServers.tsx";
import { BrowserCard } from "./BrowserCard.tsx";
import { PictureSettingsCard } from "../pictures/PictureSettingsCard.tsx";
import { AccordionList, AccordionRow } from "../Accordion.tsx";
import { ConnectedList, MarketplaceGrid } from "./ConnectMarketplace.tsx";
import { AddProvider } from "../AddProvider.tsx";
import { HandoffSetup } from "../HandoffSetup.tsx";
import { LedgerAllowances } from "./LedgerAllowances.tsx";
import { DesktopPanel } from "../DesktopPanel.tsx";

const DEVICE_KINDS: DeviceRecord["kind"][] = ["phone", "browser", "node", "ide"];

type ConnectTab = "connected" | "marketplace";

export function ConnectPage({
  state,
  refresh,
  notify,
}: {
  state: BootstrapState;
  refresh: () => Promise<void>;
  notify: NotifyFn;
}) {
  const { connections, error, reload } = useConnections();
  const [tab, setTab] = useState<ConnectTab>("connected");
  const [deviceName, setDeviceName] = useState("");
  const [deviceKind, setDeviceKind] = useState<DeviceRecord["kind"]>("phone");
  const [pairing, setPairing] = useState<{ device: DeviceRecord; token: string; note: string } | null>(null);
  const [addOpen, setAddOpen] = useState(false);

  const togglePack = async (id: string, enabled: boolean) => {
    try {
      await apiPost(`/packs/${id}/toggle`, { enabled });
      await refresh();
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err), "error");
    }
  };

  // Toggle only: the declared connector records can be switched on or off. There is no add form here.
  const toggleConnector = async (id: string, enabled: boolean) => {
    try {
      await apiPost(`/connectors/${id}/toggle`, { enabled });
      await refresh();
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err), "error");
    }
  };

  const pairDevice = async () => {
    try {
      const result = await apiPost<{ device: DeviceRecord; token: string; note: string }>("/devices/pair", { name: deviceName.trim() || "Paired device", kind: deviceKind });
      setPairing(result);
      setDeviceName("");
      await refresh();
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err), "error");
    }
  };

  const revokeDevice = async (id: string) => {
    try {
      await apiPost(`/devices/${id}/revoke`);
      await refresh();
      notify("Device pairing revoked.", "ok");
    } catch (err) {
      notify(err instanceof Error ? err.message : String(err), "error");
    }
  };

  const openMarketplace = () => {
    setTab("marketplace");
    document.querySelector(".fa-connect-tabs")?.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  const onChanged = async () => {
    await reload();
    await refresh();
  };

  const connected = (connections ?? []).filter((c) => c.state === "connected");
  const notConnected = (connections ?? []).filter((c) => c.state !== "connected" && isOffered(c) && !isHandOffHelper(c));

  return (
    <div className="fa-page fa-page-connect">
      <SectionHeader
        eyebrow="Tools and sign-ins"
        title="Connect"
        text="A tool counts as connected only when it is installed, you have signed in, and Faraday's check passes."
      />

      <div className="fa-form-actions">
        <Button variant="primary" size="sm" onClick={() => setAddOpen(true)}>
          Add provider
        </Button>
      </div>
      {addOpen && <AddProvider onClose={() => setAddOpen(false)} onChanged={onChanged} notify={notify} />}
      <LedgerAllowances onAddProvider={() => setAddOpen(true)} onMarketplace={openMarketplace} />
      <DesktopPanel notify={notify} />

      <HandoffSetup refresh={onChanged} />

      <div className="fa-connect-tabs" role="tablist" aria-label="Connect sections">
        <button
          type="button"
          role="tab"
          aria-selected={tab === "connected"}
          className={`fa-connect-tab ${tab === "connected" ? "is-active" : ""}`}
          onClick={() => setTab("connected")}
        >
          Connected <span className="fa-muted">({connected.length})</span>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "marketplace"}
          className={`fa-connect-tab ${tab === "marketplace" ? "is-active" : ""}`}
          onClick={() => setTab("marketplace")}
        >
          Marketplace <span className="fa-muted">({notConnected.length})</span>
        </button>
      </div>

      {error && <p className="fa-small-note">Could not load the tool list: {error}</p>}
      {!connections && !error && <p className="fa-muted fa-small">Scanning this machine for tools...</p>}

      {connections && tab === "connected" && (
        <ConnectedList items={connected} onChanged={onChanged} onAddMore={() => setTab("marketplace")} notify={notify} />
      )}

      {connections && tab === "marketplace" && (
        <>
          <p className="fa-small-note">Tools marked Best results worked best in Faraday's tests. Install shows a command for you to copy and run; Faraday never runs it itself.</p>
          <MarketplaceGrid items={notConnected} onChanged={onChanged} notify={notify} />
        </>
      )}

      <h2 className="fa-connect-group">Websites and pictures</h2>
      <p className="fa-small-note">Both are off until you turn them on.</p>
      <BrowserCard notify={notify} />
      <PictureSettingsCard notify={notify} />

      <details className="fa-connect-advanced">
        <summary>Advanced</summary>

        <h2 className="fa-connect-group">Tools and connections</h2>
        <WrappedAppsPanel state={state} refresh={refresh} notify={notify} />
        <ConnectToolsPanel state={state} refresh={refresh} notify={notify} onAddMore={openMarketplace} />
        <ToolServersPanel notify={notify} />

        <h2 className="fa-connect-group">Connectors</h2>
        <Card title="Declared connectors" subtitle="Accounts and services Faraday knows about. Turning one on needs a live connection. One that cannot connect stays off.">
          <AccordionList label="Connector records">
            {state.connectors.map((connector) => (
              <AccordionRow
                key={connector.id}
                title={connector.name}
                subtitle={`${connector.kind} · ${connector.id}`}
                icon={<Icon name="connect" size={15} />}
                status={{ label: connector.enabled ? "on" : "off", tone: connector.enabled ? "ok" : "neutral" }}
                statuses={[{ label: connector.status, tone: statusTone(connector.status) }]}
              >
                <div className="fa-acc-detail">
                  <div className="fa-acc-detail-row">
                    <p className="fa-muted">{connector.note}</p>
                    <Toggle
                      checked={connector.enabled}
                      label={`Toggle ${connector.name}`}
                      disabled={!connector.enabled && connector.status !== "connected"}
                      onChange={(next) => void toggleConnector(connector.id, next)}
                    />
                  </div>
                  {connector.scopes.length > 0 && (
                    <div className="fa-chip-row">
                      {connector.scopes.map((scope) => (
                        <Badge key={scope} tone="neutral">{scope}</Badge>
                      ))}
                    </div>
                  )}
                </div>
              </AccordionRow>
            ))}
          </AccordionList>
        </Card>

        <h2 className="fa-connect-group">Optional features, devices and privacy</h2>
        <div className="fa-two-col">
          <Card title="Packs" subtitle="Optional features, with the permissions and tools each one uses. Experimental ones may include actions not built yet. Unavailable ones cannot be switched on.">
            <AccordionList label="Feature packs">
              {state.packs.map((pack) => (
                <AccordionRow
                  key={pack.id}
                  title={pack.name}
                  subtitle={pack.id}
                  icon={<Icon name="spark" size={15} />}
                  status={{ label: pack.enabled ? "on" : "off", tone: pack.enabled ? "ok" : "neutral" }}
                  statuses={[{ label: pack.status, tone: statusTone(pack.status) }]}
                >
                  <div className="fa-acc-detail">
                    <div className="fa-acc-detail-row">
                      <p className="fa-muted">{pack.description}</p>
                      <Toggle
                        checked={pack.enabled}
                        label={`Toggle ${pack.name}`}
                        disabled={pack.status === "unavailable"}
                        onChange={(next) => void togglePack(pack.id, next)}
                      />
                    </div>
                    <div className="fa-chip-row">
                      {pack.tools.map((tool) => (
                        <Badge key={tool} tone="neutral">{tool}</Badge>
                      ))}
                    </div>
                    <p className="fa-small-note">Permissions: {pack.permissions.join(", ") || "none"}</p>
                    {pack.status === "unavailable" && <p className="fa-small-note">Not available in this version. The switch is locked off.</p>}
                    {pack.status === "experimental" && <p className="fa-small-note">Switch only: some actions in this feature are not built yet.</p>}
                  </div>
                </AccordionRow>
              ))}
            </AccordionList>
          </Card>

          <div className="fa-side-stack">
            <AccordionList label="Devices and privacy">
              <AccordionRow
                title="Paired devices"
                subtitle="Pairing records for phones, browsers, nodes and IDEs."
                icon={<Icon name="connect" size={15} />}
                status={{ label: `${state.devices.filter((d) => !d.revoked).length} paired`, tone: "neutral" }}
              >
                {state.devices.length === 0 ? (
                  <EmptyState icon="connect" title="No devices paired" text="Pair a phone, browser, laptop, or IDE to create a token you can revoke. Reaching Faraday from another device is set up separately, for example with Tailscale Serve. Faraday has not checked it." />
                ) : (
                  <div className="fa-stack-sm">
                    {state.devices.map((device) => (
                      <div className={`fa-device-row ${device.revoked ? "is-revoked" : ""}`} key={device.id}>
                        <span className="fa-device-icon"><Icon name="connect" size={16} /></span>
                        <div className="fa-row-main">
                          <strong>{device.name}</strong>
                          <span className="fa-muted fa-small">
                            {device.kind} · code {device.tokenPreview} · paired {fmtDateTime(device.pairedAt)} {device.revoked ? "· revoked" : ""}
                          </span>
                        </div>
                        {!device.revoked && (
                          <Button variant="ghost" size="sm" onClick={() => void revokeDevice(device.id)}>
                            Revoke
                          </Button>
                        )}
                      </div>
                    ))}
                  </div>
                )}
                <div className="fa-add-form fa-add-form-inline">
                  <input placeholder="Device name" value={deviceName} onChange={(e) => setDeviceName(e.target.value)} aria-label="Device name" />
                  <select value={deviceKind} onChange={(e) => setDeviceKind(e.target.value as DeviceRecord["kind"])} aria-label="Device kind">
                    {DEVICE_KINDS.map((kind) => (
                      <option key={kind} value={kind}>{kind}</option>
                    ))}
                  </select>
                  <Button variant="subtle" size="sm" onClick={() => void pairDevice()} title="Creates a device token you can revoke. Only its SHA-256 hash is stored.">
                    Pair device
                  </Button>
                </div>
                <p className="fa-small-note">Tokens are stored as a SHA-256 hash. They work from anywhere that can reach Faraday, so set up Tailscale Serve, never Funnel. Faraday does not enforce this. A paired device can do nearly everything this computer can, including approving actions. Revoke stops its key at once, but does not undo what it already did.</p>
              </AccordionRow>

              <AccordionRow
                title="Privacy checks"
                subtitle="Faraday checks text for secrets and private notes before it is sent to an online model or helper."
                icon={<Icon name="shield" size={15} />}
                status={{ label: `${state.fenceReceipts.length} records`, tone: "neutral" }}
              >
                <div className="fa-kv-list">
                  <div><span className="fa-kv-label">Private projects</span><span>{state.config.privacy.privateProjects.length}</span></div>
                  <div><span className="fa-kv-label">Private keywords</span><span>{state.config.privacy.keywords.length}</span></div>
                  <div><span className="fa-kv-label">Privacy check records</span><span>{state.fenceReceipts.length}</span></div>
                </div>
                <p className="fa-small-note">Edit privacy keywords and private projects in Settings → Safety → Privacy checks.</p>
              </AccordionRow>
            </AccordionList>
          </div>
        </div>
      </details>

      {pairing && (
        <Modal title="Device paired — save this code" onClose={() => setPairing(null)}>
          <p>{pairing.note}</p>
          <p className="fa-small-note">Only the SHA-256 hash is stored on this computer. Revoke on this device stops the key at once, but does not undo what it already did.</p>
          <div className="fa-secret-box">
            <span className="fa-eyebrow">Pairing code — shown once</span>
            <code>{pairing.token}</code>
          </div>
          <dl className="fa-kv-list">
            <div><dt className="fa-kv-label">Device</dt><dd>{pairing.device.name} ({pairing.device.kind})</dd></div>
            <div><dt className="fa-kv-label">Preview</dt><dd>{pairing.device.tokenPreview}</dd></div>
          </dl>
          <Button variant="primary" size="sm" onClick={() => setPairing(null)}>
            Close
          </Button>
        </Modal>
      )}
    </div>
  );
}
