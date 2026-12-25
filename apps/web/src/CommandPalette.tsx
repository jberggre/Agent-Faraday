import { useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent as ReactKeyboardEvent } from "react";
import type { Page } from "./types.ts";
import { Icon } from "./ui.tsx";
import { filterCommands, isPaletteKey, movePaletteIndex, paletteCommands } from "./palette.ts";
import type { PaletteNavItem } from "./palette.ts";

const PROMPT = "Jump to a page or action…";

export interface PaletteHandlers {
  onNavigate: (page: Page) => void;
  onOpenLive: () => void;
  onRefresh: () => void;
  onProveSandbox: () => void;
}

// Ctrl+K palette. Pages and actions only; the keyboard alone moves, runs and closes it.
export function CommandPalette({ nav, handlers, onClose }: { nav: PaletteNavItem[]; handlers: PaletteHandlers; onClose: () => void }) {
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  useEffect(() => inputRef.current?.focus(), []);

  const commands = useMemo(() => {
    const runners: Record<string, () => void> = {
      "open-work": () => handlers.onNavigate("work"),
      "go-control": () => handlers.onNavigate("control"),
      live: handlers.onOpenLive,
      refresh: handlers.onRefresh,
      sandbox: handlers.onProveSandbox,
    };
    for (const item of nav) runners[`go-${item.id}`] = () => handlers.onNavigate(item.id as Page);
    return paletteCommands(nav).map((command) => ({ ...command, run: runners[command.id] ?? onClose }));
  }, [nav, handlers, onClose]);

  const matches = useMemo(() => filterCommands(commands, query), [commands, query]);

  useEffect(() => setIndex(0), [query]);

  // Keep the highlighted row in view as the arrow keys move it.
  useEffect(() => {
    const active = listRef.current?.querySelector<HTMLElement>(".is-active");
    active?.scrollIntoView?.({ block: "nearest" });
  }, [index, matches]);

  const onKeyDown = (event: ReactKeyboardEvent<HTMLInputElement>) => {
    const key = event.key;
    if (isPaletteKey(key)) {
      event.preventDefault();
      setIndex((current) => movePaletteIndex(current, matches.length, key));
    } else if (key === "Enter") {
      event.preventDefault();
      matches[index]?.run();
    } else if (key === "Escape") {
      event.preventDefault();
      onClose();
    }
  };

  return (
    <div className="fa-modal-scrim" role="presentation" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="fa-palette" role="dialog" aria-modal="true" aria-label="Command palette">
        <div className="fa-palette-input">
          <Icon name="search" size={18} />
          <input
            ref={inputRef}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={PROMPT} // placeholder-ok: visible input hint
            aria-label="Search pages and actions"
            aria-controls="fa-palette-list"
            aria-activedescendant={matches[index] ? `fa-palette-${matches[index].id}` : undefined}
            onKeyDown={onKeyDown}
          />
          <kbd>Esc</kbd>
        </div>
        <div className="fa-palette-list" id="fa-palette-list" ref={listRef} role="listbox" aria-label="Commands">
          {matches.length === 0 && <p className="fa-palette-empty">No match.</p>}
          {matches.map((command, i) => (
            <div
              key={command.id}
              id={`fa-palette-${command.id}`}
              role="option"
              aria-selected={i === index}
              className={`fa-palette-item ${i === index ? "is-active" : ""}`}
              onMouseEnter={() => setIndex(i)}
              onClick={() => command.run()}
            >
              <span className="fa-palette-icon"><Icon name={command.icon} size={16} /></span>
              <span className="fa-palette-label">{command.label}</span>
              <span className="fa-palette-hint">{command.hint}</span>
            </div>
          ))}
        </div>
        <div className="fa-palette-foot">
          <span>↑↓ to move · Enter to choose · Esc to close</span>
        </div>
      </div>
    </div>
  );
}
