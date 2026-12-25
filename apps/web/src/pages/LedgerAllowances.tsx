// Read-only Allowances table: connected and installed services with their limits, and a share left only where something was measured.
// Services that are not connected are folded away, with a way to connect and no bar.
import { useCallback, useEffect, useState } from "react";
import {
  applyFitUpdateRequest,
  dismissFitUpdateRequest,
  loadLedgerPools,
  loadPendingFitUpdates,
  type FitUpdate,
  type LedgerPool,
} from "../ledgerApi.ts";
import { allowanceText, barFraction, checkedLabel, resetLabel, splitPools } from "../ledgerModel.ts";
import { Badge, Button, Card } from "../ui.tsx";

export function LedgerAllowances({ onAddProvider, onMarketplace }: { onAddProvider: () => void; onMarketplace: () => void }) {
  const [pools, setPools] = useState<LedgerPool[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [updates, setUpdates] = useState<FitUpdate[]>([]);
  const [applyingId, setApplyingId] = useState<string | null>(null);
  const [dismissingId, setDismissingId] = useState<string | null>(null);
  const [applyError, setApplyError] = useState<string | null>(null);

  const load = useCallback((isMounted: () => boolean = () => true) => {
    setRefreshing(true);
    setError(null);
    setApplyError(null);
    loadLedgerPools()
      .then((list) => { if (isMounted()) setPools(list); })
      .catch((err: unknown) => { if (isMounted()) setError(err instanceof Error ? err.message : String(err)); })
      .finally(() => { if (isMounted()) setRefreshing(false); });
    loadPendingFitUpdates()
      .then((list) => { if (isMounted()) setUpdates(list); })
      .catch(() => { if (isMounted()) setUpdates([]); });
  }, []);

  const handleApply = useCallback((id: string) => {
    setApplyingId(id);
    setApplyError(null);
    applyFitUpdateRequest(id)
      .then(() => {
        setUpdates((prev) => prev.filter((u) => u.id !== id));
      })
      .catch(() => {
        setApplyError("Could not apply score update.");
      })
      .finally(() => {
        setApplyingId(null);
      });
  }, []);

  const handleDismiss = useCallback((id: string) => {
    setDismissingId(id);
    setApplyError(null);
    dismissFitUpdateRequest(id)
      .then(() => {
        setUpdates((prev) => prev.filter((u) => u.id !== id));
      })
      .catch(() => {
        setApplyError("Could not dismiss score update.");
      })
      .finally(() => {
        setDismissingId(null);
      });
  }, []);

  useEffect(() => {
    let alive = true;
    load(() => alive);
    return () => { alive = false; };
  }, [load]);

  const now = new Date().toISOString();
  const { shown, folded } = splitPools(pools ?? []);
  const connectButton = (pool: LedgerPool) =>
    pool.link.connect && (
      <Button size="sm" variant="ghost" onClick={pool.link.connect === "provider" ? onAddProvider : onMarketplace}>
        {pool.link.connect === "provider" ? "Connect" : "Open in Marketplace"}
      </Button>
    );

  return (
    <>
    <Card
      title="Allowances"
      subtitle="Free and subscription allowances of services that are connected or installed here. A share left is shown only when Faraday has counted use or the service reported it."
      actions={
        <Button size="sm" variant="ghost" disabled={refreshing} onClick={() => load()}>
          {refreshing ? "Refreshing..." : "Refresh"}
        </Button>
      }
    >
      {error && <p className="fa-small-note">Could not load allowances: {error}</p>}
      {!pools && !error && <p className="fa-muted fa-small">Loading allowances...</p>}
      {pools && shown.length === 0 && <p className="fa-muted fa-small">No service with an allowance is connected.</p>}
      {shown.length > 0 && (
        <div className="fa-table-wrap">
          <table className="fa-table">
            <caption className="fa-small-note">Allowances by service. Only those marked Connected or Key saved are connected.</caption>
            <thead>
              <tr>
                <th scope="col">Service</th>
                <th scope="col">Period</th>
                <th scope="col">Left</th>
                <th scope="col">Limit</th>
                <th scope="col">Resets</th>
                <th scope="col">Last counted</th>
              </tr>
            </thead>
            <tbody>
              {shown.flatMap((pool) => {
                const name = (
                  <td>
                    {pool.label} <Badge tone={pool.link.state === "ready" ? "ok" : "warn"}>{pool.link.label}</Badge> {connectButton(pool)}
                  </td>
                );
                if (pool.windows.length === 0) {
                  return [(
                    <tr key={pool.id}>
                      {name}
                      <td colSpan={5} className="fa-muted">The service publishes no number.</td>
                    </tr>
                  )];
                }
                return pool.windows.map((w) => {
                  const text = allowanceText(w);
                  return (
                    <tr key={`${pool.id}-${w.name}`}>
                      {name}
                      <td>{w.name}</td>
                      <td>
                        {w.remainingFraction !== null && (
                          <progress max={1} value={barFraction(w.remainingFraction)} aria-label={`${pool.label}, ${w.name}: ${text.left}`} />
                        )}{" "}
                        <span>{text.left}</span>
                      </td>
                      <td>{text.limit}</td>
                      <td>{resetLabel(w.resetAt)}</td>
                      <td>{pool.lastEventAt === null ? "Never" : checkedLabel(pool.lastEventAt, now).replace("Checked ", "")}</td>
                    </tr>
                  );
                });
              })}
            </tbody>
          </table>
        </div>
      )}
      {folded.length > 0 && (
        <details className="fa-allowance-off">
          <summary>Not connected ({folded.length})</summary>
          <ul className="fa-setup-list">
            {folded.map((pool) => (
              <li key={pool.id} className="fa-setup-row">
                <div className="fa-setup-row-main">
                  <strong>{pool.label}</strong>
                  <span className="fa-muted">{pool.link.label}</span>
                  {pool.windows.map((w) => (
                    <span key={w.name} className="fa-muted fa-setup-detail">{w.name}: {allowanceText(w).limit}</span>
                  ))}
                  {pool.link.hint && <span className="fa-muted fa-setup-detail">{pool.link.hint}</span>}
                </div>
                <div className="fa-setup-row-side">{connectButton(pool)}</div>
              </li>
            ))}
          </ul>
        </details>
      )}
    </Card>
    {updates.length > 0 && (
      <Card
        title="Suggested score updates"
        subtitle="Changes suggested from recent outcomes. Nothing changes until you click Apply."
      >
        {applyError && <p className="fa-small-note">{applyError}</p>}
        <div className="fa-table-wrap">
          <table className="fa-table">
            <caption className="fa-small-note">Pending score updates</caption>
            <thead>
              <tr>
                <th scope="col">Task</th>
                <th scope="col">Provider</th>
                <th scope="col">Suggested score</th>
                <th scope="col">Reason</th>
                <th scope="col">Action</th>
              </tr>
            </thead>
            <tbody>
              {updates.map((u) => (
                <tr key={u.id}>
                  <td>{u.stepKind}</td>
                  <td>{u.providerId}</td>
                  <td>{Math.round(u.newValue * 100)}%</td>
                  <td>{u.reason}</td>
                  <td>
                    <Button
                      size="sm"
                      variant="primary"
                      disabled={applyingId === u.id || dismissingId === u.id}
                      onClick={() => handleApply(u.id)}
                    >
                      {applyingId === u.id ? "Applying..." : "Apply"}
                    </Button>{" "}
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={applyingId === u.id || dismissingId === u.id}
                      onClick={() => handleDismiss(u.id)}
                    >
                      {dismissingId === u.id ? "Dismissing..." : "Dismiss"}
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    )}
    </>
  );
}
