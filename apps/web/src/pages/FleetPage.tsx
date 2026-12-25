import type { AgentRole, BootstrapState } from "@faraday/protocol";
import type { NotifyFn } from "../types.ts";
import { Badge, Card, EmptyState, Icon, SectionHeader } from "../ui.tsx";

const OWNER_ID = "owner";

interface OrgNode {
  agent: AgentRole;
  reports: OrgNode[];
}

/**
 * Builds the reporting tree from each role's escalation line. Work escalates
 * from a role to the role named in `escalation`; "owner" is the top of the
 * chain. A role whose escalation names nothing known sits at the top with a warning.
 */
export function buildOrgTree(agents: AgentRole[]): { top: OrgNode[]; orphans: AgentRole[]; cycles: AgentRole[] } {
  const nodes = new Map<string, OrgNode>(agents.map((agent) => [agent.id, { agent, reports: [] }]));
  const top: OrgNode[] = [];
  const orphans: AgentRole[] = [];
  for (const agent of agents) {
    const node = nodes.get(agent.id)!;
    if (agent.escalation === OWNER_ID) {
      top.push(node);
    } else if (nodes.has(agent.escalation) && agent.escalation !== agent.id) {
      nodes.get(agent.escalation)!.reports.push(node);
    } else {
      orphans.push(agent);
      top.push(node);
    }
  }
  // Anything not reachable from the owner sits in a loop (A escalates to B, B to A).
  const reached = new Set<string>();
  const walk = (node: OrgNode) => {
    if (reached.has(node.agent.id)) return;
    reached.add(node.agent.id);
    node.reports.forEach(walk);
  };
  top.forEach(walk);
  const cycles = agents.filter((agent) => !reached.has(agent.id));
  return { top, orphans, cycles };
}

/** The chain a role's work climbs through, e.g. Front Desk → Builder → Architect → Owner. */
function escalationPath(agent: AgentRole, byId: Map<string, AgentRole>): string[] {
  const path: string[] = [];
  const seen = new Set<string>([agent.id]);
  let next = agent.escalation;
  while (next && !seen.has(next)) {
    seen.add(next);
    if (next === OWNER_ID) {
      path.push("Owner");
      break;
    }
    const role = byId.get(next);
    if (!role) {
      path.push(`${next} (unknown)`);
      break;
    }
    path.push(role.name);
    next = role.escalation;
  }
  return path;
}

function OrgCard({ node, byId }: { node: OrgNode; byId: Map<string, AgentRole> }) {
  const { agent } = node;
  const path = escalationPath(agent, byId);
  return (
    <article className="fa-org-card">
      <div className="fa-org-card-head">
        <span className="fa-role-avatar"><Icon name="fleet" size={16} /></span>
        <div className="fa-org-card-title">
          <strong>{agent.name}</strong>
          <span className="fa-muted fa-small">{agent.id}</span>
        </div>
        <Badge tone="neutral">{agent.modelRoute}</Badge>
      </div>
      <p className="fa-org-mandate">{agent.mandate}</p>
      <div className="fa-org-assign">
        <span className="fa-kv-label">Assigned</span>
        <div className="fa-chip-row">
          {agent.jobs.length === 0 ? <span className="fa-muted fa-small">No jobs assigned</span> : agent.jobs.map((job) => <Badge key={job} tone="accent">{job}</Badge>)}
        </div>
      </div>
      <p className="fa-small-note">
        <strong>Reports to:</strong> {agent.escalation === OWNER_ID ? "Owner" : byId.get(agent.escalation)?.name ?? `${agent.escalation} (unknown)`}
        {" · "}
        <strong>Escalation:</strong> {path.join(" → ") || "none"}
      </p>
      <p className="fa-small-note">{agent.maxSteps} steps at most · {agent.tools.length} tool{agent.tools.length === 1 ? "" : "s"}</p>
    </article>
  );
}

function OrgBranch({ nodes, byId }: { nodes: OrgNode[]; byId: Map<string, AgentRole> }) {
  return (
    <ul className="fa-org-branch">
      {nodes.map((node) => (
        <li className="fa-org-item" key={node.agent.id}>
          <OrgCard node={node} byId={byId} />
          {node.reports.length > 0 && (
            <div className="fa-org-children">
              <OrgBranch nodes={node.reports} byId={byId} />
            </div>
          )}
        </li>
      ))}
    </ul>
  );
}

export function FleetPage({
  state,
}: {
  state: BootstrapState;
  refresh?: () => Promise<void>;
  notify?: NotifyFn;
}) {
  const byId = new Map(state.agents.map((agent) => [agent.id, agent]));
  const { top, orphans, cycles } = buildOrgTree(state.agents);

  return (
    <div className="fa-page">
      <SectionHeader
        eyebrow="Chain of command"
        title="Fleet"
        text="Company positions: who reports to whom, what each role is assigned and where work escalates. Helpers, models and connections are under Connect."
      />

      {orphans.length > 0 && (
        <div className="fa-note fa-note-warn">
          <Icon name="alert" size={14} />
          <span>{orphans.map((a) => a.name).join(", ")} escalate to a role that does not exist. They are shown at the top until fixed.</span>
        </div>
      )}
      {cycles.length > 0 && (
        <div className="fa-note fa-note-warn">
          <Icon name="alert" size={14} />
          <span>{cycles.map((a) => a.name).join(", ")} escalate in a loop and never reach the owner. Fix their escalation lines.</span>
        </div>
      )}

      <Card title="Org chart" subtitle="Each line runs from a role to the role its work escalates to. The owner sits at the top.">
        {state.agents.length === 0 ? (
          <EmptyState icon="fleet" title="No positions yet" text="Roles come from the team configuration. Add roles in the config files to see them here." />
        ) : (
          <div className="fa-org-root">
            <div className="fa-org-owner">
              <Icon name="shield" size={16} />
              <strong>Owner</strong>
              <span className="fa-muted fa-small">You approve what leaves the team</span>
            </div>
            <OrgBranch nodes={top} byId={byId} />
          </div>
        )}
      </Card>
    </div>
  );
}
