import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { keepInView } from "../keepInView.ts";
import type { KeyboardEvent as ReactKeyboardEvent } from "react";
import type { Workspace } from "@faraday/protocol";
import { Badge, Icon } from "../ui.tsx";
import { movePaletteIndex, isPaletteKey } from "../palette.ts";
import { filterWorkspaces, isSampleWorkspace, orderChipWorkspaces, readRecents, touchRecent, writeRecents } from "../workspaceChips.ts";
import type { RecentMap } from "../workspaceChips.ts";

const SEARCH_PROMPT = "Search workspaces…";

// The workspace row on the Work landing. At most four chips; the rest sit behind "+N more".
export function WorkspaceChips({
  workspaces,
  selectedId,
  onSelect,
  onAdd,
}: {
  workspaces: Workspace[];
  selectedId: string;
  onSelect: (id: string) => void;
  onAdd: () => void;
}) {
  const [recents, setRecents] = useState<RecentMap>(() => readRecents(workspaces.map((w) => w.id)));
  const [moreOpen, setMoreOpen] = useState(false);
  const moreRef = useRef<HTMLButtonElement>(null);
  const previousSelected = useRef(selectedId);
  const { visible, hidden } = orderChipWorkspaces(workspaces, selectedId, recents);

  // Every change of selection (chip, menu or sidebar) counts as a use.
  useEffect(() => {
    if (previousSelected.current === selectedId) return;
    previousSelected.current = selectedId;
    setRecents((current) => {
      const next = touchRecent(current, selectedId, Date.now());
      writeRecents(next);
      return next;
    });
  }, [selectedId]);

  return (
    <div className="fa-ws-row">
      <div className="fa-landing-workspaces" role="group" aria-label="Choose a workspace">
        {visible.map((ws) => (
          <button type="button" key={ws.id} className={`fa-ws-chip ${selectedId === ws.id ? "is-active" : ""}`} onClick={() => onSelect(ws.id)}>
            <Icon name="folder" size={15} />
            <span>{ws.name}</span>
            {ws.private && <Badge tone="info">private</Badge>}
            {isSampleWorkspace(ws) && <Badge tone="gold">demo</Badge>}
          </button>
        ))}
        {hidden.length > 0 && (
          <button ref={moreRef} type="button" className="fa-ws-chip fa-ws-chip-more" aria-haspopup="listbox" aria-expanded={moreOpen} onClick={() => setMoreOpen((open) => !open)}>
            +{hidden.length} more
          </button>
        )}
        <button type="button" className="fa-ws-chip fa-ws-chip-add" onClick={onAdd}>
          <Icon name="plus" size={15} /> Add workspace
        </button>
      </div>
      {moreOpen && (
        <WorkspaceMenu
          workspaces={workspaces}
          selectedId={selectedId}
          onPick={(id) => {
            setMoreOpen(false);
            onSelect(id);
          }}
          onAdd={() => {
            setMoreOpen(false);
            onAdd();
          }}
          onClose={() => {
            setMoreOpen(false);
            moreRef.current?.focus();
          }}
        />
      )}
    </div>
  );
}

// Searchable list of every workspace, with "Add workspace" at the bottom. Arrows move, Enter picks, Esc closes.
function WorkspaceMenu({
  workspaces,
  selectedId,
  onPick,
  onAdd,
  onClose,
}: {
  workspaces: Workspace[];
  selectedId: string;
  onPick: (id: string) => void;
  onAdd: () => void;
  onClose: () => void;
}) {
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const menuRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  useEffect(() => inputRef.current?.focus(), []);
  const setMenu = useCallback((element: HTMLDivElement | null) => {
    menuRef.current = element;
    return keepInView(element);
  }, []);

  const matches = useMemo(() => filterWorkspaces(workspaces, query), [workspaces, query]);
  // Rows are the matching workspaces, then the Add row.
  const rowCount = matches.length + 1;
  useEffect(() => setIndex(0), [query]);

  useEffect(() => {
    const onDown = (event: MouseEvent) => {
      if (!menuRef.current?.contains(event.target as Node)) onClose();
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [onClose]);

  const choose = (row: number) => {
    if (row === matches.length) onAdd();
    else if (matches[row]) onPick(matches[row].id);
  };

  const onKeyDown = (event: ReactKeyboardEvent<HTMLInputElement>) => {
    const key = event.key;
    if (isPaletteKey(key)) {
      event.preventDefault();
      setIndex((current) => movePaletteIndex(current, rowCount, key));
    } else if (key === "Enter") {
      event.preventDefault();
      choose(index);
    } else if (key === "Escape") {
      event.preventDefault();
      onClose();
    }
  };

  return (
    <div className="fa-ws-menu" ref={setMenu} role="presentation">
      <input
        ref={inputRef}
        className="fa-ws-menu-search"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        onKeyDown={onKeyDown}
        placeholder={SEARCH_PROMPT} // placeholder-ok: visible input hint
        aria-label="Search workspaces"
        aria-controls="fa-ws-menu-list"
        aria-activedescendant={`fa-ws-row-${index}`}
      />
      <div className="fa-ws-menu-list" id="fa-ws-menu-list" role="listbox" aria-label="All workspaces">
        {matches.length === 0 && <p className="fa-muted fa-small fa-ws-menu-empty">No workspace matches.</p>}
        {matches.map((ws, i) => (
          <div
            key={ws.id}
            id={`fa-ws-row-${i}`}
            role="option"
            aria-selected={selectedId === ws.id}
            className={`fa-ws-menu-item ${i === index ? "is-active" : ""}`}
            title={ws.path}
            onMouseEnter={() => setIndex(i)}
            onClick={() => choose(i)}
          >
            <Icon name="folder" size={14} />
            <span className="fa-ws-menu-name">{ws.name}</span>
            {ws.private && <span className="fa-muted fa-small">Private</span>}
          </div>
        ))}
      </div>
      <div
        id={`fa-ws-row-${matches.length}`}
        role="option"
        aria-selected={false}
        className={`fa-ws-menu-item fa-ws-menu-add ${index === matches.length ? "is-active" : ""}`}
        onMouseEnter={() => setIndex(matches.length)}
        onClick={() => choose(matches.length)}
      >
        <Icon name="plus" size={14} />
        <span className="fa-ws-menu-name">Add workspace</span>
      </div>
    </div>
  );
}
