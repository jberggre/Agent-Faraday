import type { ReactNode } from "react";
import type { JobSchedule } from "@faraday/protocol";

export type Tone = "neutral" | "ok" | "warn" | "bad" | "accent" | "gold" | "info";

const ICONS: Record<string, string> = {
  today: "M3 10.5 12 3l9 7.5M5 9.5V21h14V9.5M9 21v-6h6v6",
  work: "M4 6h16M4 12h16M4 18h10",
  fleet: "M12 3a4 4 0 1 0 0 8 4 4 0 0 0 0-8ZM4 21a8 8 0 0 1 16 0",
  library: "M4 5h6v15H4zM14 5h6v15h-6zM7 9h0M17 9h0",
  automate: "M12 7v5l3 2M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z",
  connect: "M9 3v6M15 3v6M7 9h10v4a5 5 0 0 1-10 0V9ZM12 18v3",
  control: "M12 3 4 6v6c0 5 3.5 8 8 9 4.5-1 8-4 8-9V6l-8-3ZM9 12l2 2 4-4",
  pencil: "M4 20h4L19 9l-4-4L4 16v4ZM14 6l4 4",
  gear: "M12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6ZM19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1Z",
  live: "M12 3a9 9 0 1 0 9 9M12 7a5 5 0 1 0 5 5M12 12l7-7",
  plus: "M12 5v14M5 12h14",
  clip: "m20 11-8.5 8.5a5 5 0 0 1-7-7L13 4a3.3 3.3 0 0 1 4.700 4.700L9.200 17.200a1.700 1.700 0 0 1-2.400-2.400L14 7.500",
  send: "m4 12 16-8-6 16-3-7-7-1Z",
  check: "m5 12 4 4 10-10",
  x: "M6 6l12 12M18 6 6 18",
  alert: "M12 3 2 21h20L12 3ZM12 10v5M12 18h.01",
  shield: "M12 3 4 6v6c0 5 3.5 8 8 9 4.5-1 8-4 8-9V6l-8-3Z",
  chevron: "m9 6 6 6-6 6",
  down: "m6 9 6 6 6-6",
  search: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14ZM20 20l-4-4",
  command: "M9 6V4a2 2 0 1 0-2 2h10a2 2 0 1 0-2-2v12a2 2 0 1 0 2-2H7a2 2 0 1 0 2 2V6Z",
  trash: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5M14 11v5",
  refresh: "M20 11a8 8 0 1 0-2.3 5.7M20 5v6h-6",
  folder: "M3 7h7l2 2h9v10H3V7Z",
  terminal: "m5 8 4 4-4 4M12 16h7",
  clock: "M12 7v5l3 2M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z",
  mail: "M3 6h18v12H3zM3 7l9 6 9-6",
  plug: "M9 3v6M15 3v6M7 9h10v4a5 5 0 0 1-10 0V9ZM12 18v3",
  book: "M4 5a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2V5ZM8 7h7M8 11h7",
  download: "M12 4v11M8 11l4 4 4-4M5 20h14",
  eye: "M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12ZM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6Z",
  mic: "M12 3a3 3 0 0 1 3 3v5a3 3 0 0 1-6 0V6a3 3 0 0 1 3-3ZM5 11a7 7 0 0 0 14 0M12 18v3M8 21h8",
  play: "M7 5v14l12-7L7 5Z",
  cpu: "M7 7h10v10H7zM9 3v4M15 3v4M9 17v4M15 17v4M3 9h4M3 15h4M17 9h4M17 15h4",
  spark: "m12 3 1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8L12 3Z",
  key: "M14 10a4 4 0 1 0-8 0 4 4 0 0 0 8 0ZM13 13l7 7M16 16l2-2M19 19l2-2",
  arrow: "M5 12h14M13 6l6 6-6 6",
  sun: "M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8ZM12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4",
};

export function Icon({ name, size = 18 }: { name: string; size?: number }) {
  const path = ICONS[name] ?? ICONS.spark;
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className="fa-icon"
    >
      <path d={path} />
    </svg>
  );
}

export function Badge({ tone = "neutral", children, title }: { tone?: Tone; children: ReactNode; title?: string }) {
  return (
    <span className={`fa-badge fa-badge-${tone}`} title={title}>
      {children}
    </span>
  );
}

export function Button({
  children,
  onClick,
  variant = "ghost",
  size = "md",
  disabled,
  type = "button",
  title,
  className = "",
}: {
  children: ReactNode;
  onClick?: () => void;
  variant?: "primary" | "ghost" | "subtle" | "danger" | "gold";
  size?: "sm" | "md" | "lg";
  disabled?: boolean;
  type?: "button" | "submit";
  title?: string;
  className?: string;
}) {
  return (
    <button
      type={type}
      className={`fa-button fa-button-${variant} fa-button-${size} ${className}`}
      onClick={onClick}
      disabled={disabled}
      title={title}
    >
      {children}
    </button>
  );
}

export function Card({
  children,
  title,
  subtitle,
  actions,
  className = "",
  tone,
}: {
  children?: ReactNode;
  title?: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
  className?: string;
  tone?: "accent" | "warn" | "bad" | "ok";
}) {
  return (
    <section className={`fa-card ${tone ? `fa-card-${tone}` : ""} ${className}`}>
      {(title || actions) && (
        <header className="fa-card-head">
          <div>
            {title && <h3 className="fa-card-title">{title}</h3>}
            {subtitle && <p className="fa-card-subtitle">{subtitle}</p>}
          </div>
          {actions && <div className="fa-card-actions">{actions}</div>}
        </header>
      )}
      <div className="fa-card-body">{children}</div>
    </section>
  );
}

export function Toggle({
  checked,
  onChange,
  label,
  disabled,
}: {
  checked: boolean;
  onChange: (next: boolean) => void;
  label?: string;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      className={`fa-toggle ${checked ? "is-on" : ""}`}
      onClick={() => onChange(!checked)}
      disabled={disabled}
    >
      <span className="fa-toggle-dot" />
    </button>
  );
}

export function Modal({
  title,
  children,
  onClose,
  wide,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
  wide?: boolean;
}) {
  return (
    <div className="fa-modal-scrim" role="presentation" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className={`fa-modal ${wide ? "fa-modal-wide" : ""}`} role="dialog" aria-modal="true" aria-label={title}>
        <header className="fa-modal-head">
          <h2>{title}</h2>
          <button type="button" className="fa-icon-button" onClick={onClose} aria-label="Close">
            <Icon name="x" />
          </button>
        </header>
        <div className="fa-modal-body">{children}</div>
      </div>
    </div>
  );
}

export function EmptyState({ icon = "spark", title, text, action }: { icon?: string; title: string; text?: string; action?: ReactNode }) {
  return (
    <div className="fa-empty">
      <div className="fa-empty-icon">
        <Icon name={icon} size={24} />
      </div>
      <h3>{title}</h3>
      {text && <p>{text}</p>}
      {action && <div className="fa-empty-action">{action}</div>}
    </div>
  );
}

export function SectionHeader({
  eyebrow,
  title,
  text,
  actions,
}: {
  eyebrow?: string;
  title: string;
  text?: string;
  actions?: ReactNode;
}) {
  return (
    <header className="fa-page-head">
      <div>
        {eyebrow && <p className="fa-eyebrow">{eyebrow}</p>}
        <h1>{title}</h1>
        {text && <p className="fa-page-text">{text}</p>}
      </div>
      {actions && <div className="fa-page-actions">{actions}</div>}
    </header>
  );
}

function renderInlineMd(line: string, keyPrefix: string): ReactNode[] {
  const tokens = line.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  return tokens.map((tok, i) => {
    const key = `${keyPrefix}-${i}`;
    if (tok.startsWith("**") && tok.endsWith("**") && tok.length > 4) {
      return <strong key={key}>{tok.slice(2, -2)}</strong>;
    }
    if (tok.startsWith("`") && tok.endsWith("`") && tok.length > 2) {
      return <code key={key} className="fa-inline-code">{tok.slice(1, -1)}</code>;
    }
    return <span key={key}>{tok}</span>;
  });
}

export function MarkdownText({ text }: { text: string }) {
  const parts = text.split(/```/);
  return (
    <div className="fa-md">
      {parts.map((part, index) => {
        if (index % 2 === 1) {
          const lines = part.split("\n");
          const first = lines[0]?.trim();
          const hasLang = first && !first.includes(" ") && first.length < 16;
          const code = hasLang ? lines.slice(1).join("\n") : part;
          return (
            <pre key={index} className="fa-code">
              {hasLang && <span className="fa-code-lang">{first}</span>}
              <code>{code.trim()}</code>
            </pre>
          );
        }
        const lines = part.split("\n");
        const nodes: ReactNode[] = [];
        let i = 0;
        while (i < lines.length) {
          const line = lines[i] ?? "";
          const ulMatch = line.match(/^(\s*)[-*]\s+(.*)$/);
          if (ulMatch) {
            const items: Array<{ text: string; indent: number }> = [];
            while (i < lines.length) {
              const m = (lines[i] ?? "").match(/^(\s*)[-*]\s+(.*)$/);
              if (!m) break;
              items.push({ text: m[2] ?? "", indent: (m[1] ?? "").length });
              i += 1;
            }
            nodes.push(
              <ul key={`${index}-ul-${i}`} className="fa-md-list">
                {items.map((item, idx) => (
                  <li key={idx} style={item.indent >= 2 ? { marginLeft: Math.min(item.indent, 8) * 8 } : undefined}>
                    {renderInlineMd(item.text, `${index}-ul-${i}-${idx}`)}
                  </li>
                ))}
              </ul>,
            );
            continue;
          }
          const olMatch = line.match(/^(\s*)\d+\.\s+(.*)$/);
          if (olMatch) {
            const items: Array<{ text: string; indent: number }> = [];
            while (i < lines.length) {
              const m = (lines[i] ?? "").match(/^(\s*)\d+\.\s+(.*)$/);
              if (!m) break;
              items.push({ text: m[2] ?? "", indent: (m[1] ?? "").length });
              i += 1;
            }
            nodes.push(
              <ol key={`${index}-ol-${i}`} className="fa-md-list fa-md-ol">
                {items.map((item, idx) => (
                  <li key={idx} style={item.indent >= 2 ? { marginLeft: Math.min(item.indent, 8) * 8 } : undefined}>
                    {renderInlineMd(item.text, `${index}-ol-${i}-${idx}`)}
                  </li>
                ))}
              </ol>,
            );
            continue;
          }
          const heading = line.match(/^(#{1,4})\s+(.*)$/);
          if (heading) {
            nodes.push(
              <strong key={`${index}-h-${i}`} className="fa-md-heading" style={{ display: "block", marginTop: i > 0 ? 10 : 0, marginBottom: 4 }}>
                {renderInlineMd(heading[2], `${index}-${i}`)}
              </strong>,
            );
          } else {
            nodes.push(
              <div key={`${index}-l-${i}`}>
                {line.length > 0 ? renderInlineMd(line, `${index}-${i}`) : "\u00A0"}
              </div>,
            );
          }
          i += 1;
        }
        return (
          <div key={index} className="fa-md-text">
            {nodes}
          </div>
        );
      })}
    </div>
  );
}

export function timeAgo(seconds?: number): string {
  if (!seconds) return "—";
  const diff = Math.max(0, Math.floor(Date.now() / 1000) - seconds);
  if (diff < 60) return "just now";
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  return `${Math.floor(diff / 86400)}d ago`;
}

export function fmtDateTime(seconds?: number): string {
  if (!seconds) return "—";
  return new Date(seconds * 1000).toLocaleString();
}

export function fmtTime(seconds?: number): string {
  if (!seconds) return "—";
  return new Date(seconds * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

export function fmtSchedule(schedule: JobSchedule): string {
  if (schedule.kind === "once") return `Once at ${fmtDateTime(schedule.at)}`;
  if (schedule.kind === "every") return `Every ${schedule.minutes} min`;
  if (schedule.kind === "hourly") return "Every hour";
  if (schedule.kind === "daily") return `Daily at ${schedule.time}`;
  const days = schedule.days.join() === "1,2,3,4,5" ? "Weekdays" : schedule.days.map((day) => ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"][day]).join(", ");
  return `${days} at ${schedule.time}`;
}

export function statusTone(status: string): Tone {
  if (["done", "approved", "active", "proven", "available", "connected", "sent"].includes(status)) return "ok";
  if (["failed", "denied", "unavailable", "denied", "error", "revoked"].includes(status)) return "bad";
  if (["pending", "awaiting_approval", "experimental", "not-configured", "tested", "draft", "running", "acting", "planning", "reviewing", "checking", "queued"].includes(status)) return "warn";
  if (["local"].includes(status)) return "info";
  return "neutral";
}

const PLAIN_STATUS: Record<string, string> = {
  ready: "ready to start",
  done: "finished",
  failed: "did not finish",
  running: "working",
  denied: "blocked",
};

/** Plain-words label for a raw status value. Display only; the stored value is unchanged. */
export function statusLabel(status: string): string {
  return PLAIN_STATUS[status] ?? status;
}

export function prettyJson(value: unknown): string {
  return JSON.stringify(value, null, 2);
}
