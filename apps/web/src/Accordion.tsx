import { useId, useState } from "react";
import type { ReactNode } from "react";
import { Icon } from "./ui.tsx";
import type { Tone } from "./ui.tsx";

export interface AccordionStatus {
  label: string;
  tone: Tone;
  title?: string;
}

/**
 * One dense row: name, icon and a live status badge. Clicking expands the
 * body in place. The body is only mounted while open, so closed rows cost nothing.
 */
export function AccordionRow({
  title,
  icon,
  subtitle,
  status,
  statuses = [],
  defaultOpen = false,
  children,
}: {
  title: string;
  icon?: ReactNode;
  subtitle?: string;
  status?: AccordionStatus;
  statuses?: AccordionStatus[];
  defaultOpen?: boolean;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const bodyId = useId();
  const badges = [...(status ? [status] : []), ...statuses];
  return (
    <div className={`fa-acc ${open ? "is-open" : ""}`}>
      <button type="button" className="fa-acc-head" aria-expanded={open} aria-controls={bodyId} onClick={() => setOpen((v) => !v)}>
        {icon && <span className="fa-acc-icon" aria-hidden="true">{icon}</span>}
        <span className="fa-acc-title">{title}</span>
        {subtitle && <span className="fa-acc-sub">{subtitle}</span>}
        <span className="fa-acc-badges">
          {badges.map((b, i) => (
            <span key={`${b.label}-${i}`} className={`fa-badge fa-badge-${b.tone}`} title={b.title}>{b.label}</span>
          ))}
        </span>
        <span className={`fa-acc-chevron ${open ? "is-open" : ""}`} aria-hidden="true">
          <Icon name="chevron" size={14} />
        </span>
      </button>
      {open && (
        <div className="fa-acc-body" id={bodyId}>
          {children}
        </div>
      )}
    </div>
  );
}

/** A labelled list of accordion rows, dense by design. */
export function AccordionList({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="fa-acc-list" role="group" aria-label={label}>
      {children}
    </div>
  );
}
