import { useEffect, useRef } from "react";
import { PERCH_MENU, type PerchChoice } from "./companionPerch.ts";

const MENU_W = 230;
const MENU_H = 220;

// Right-click (or Shift+F10) menu for the companion. Arrow keys move, Enter
// chooses, Escape or a click outside closes it.
export function CompanionMenu({
  x,
  y,
  current,
  onChoose,
  onClose,
}: {
  x: number;
  y: number;
  current: PerchChoice;
  onChoose: (choice: PerchChoice) => void;
  onClose: () => void;
}) {
  const items = useRef<Array<HTMLButtonElement | null>>([]);
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    items.current[0]?.focus();
    const onDown = (event: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(event.target as Node)) onClose();
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose();
      }
    };
    window.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKey);
    };
  }, [onClose]);

  const focusItem = (index: number) => items.current[index]?.focus();
  const count = PERCH_MENU.length;
  const onItemKey = (event: React.KeyboardEvent<HTMLButtonElement>, index: number) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      focusItem((index + 1) % count);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      focusItem((index - 1 + count) % count);
    } else if (event.key === "Home") {
      event.preventDefault();
      focusItem(0);
    } else if (event.key === "End") {
      event.preventDefault();
      focusItem(count - 1);
    } else if (event.key === "Tab") {
      onClose();
    }
  };

  const left = Math.max(8, Math.min(x, window.innerWidth - MENU_W - 8));
  const top = Math.max(8, Math.min(y, window.innerHeight - MENU_H - 8));
  return (
    <div ref={menuRef} className="fa-companion-menu" role="menu" aria-label="Companion placement" style={{ left, top }}>
      {PERCH_MENU.map((item, index) => (
        <button
          key={item.choice}
          ref={(el) => {
            items.current[index] = el;
          }}
          type="button"
          role="menuitem"
          className={current === item.choice ? "is-current" : ""}
          aria-current={current === item.choice ? "true" : undefined}
          onClick={() => onChoose(item.choice)}
          onKeyDown={(event) => onItemKey(event, index)}
        >
          {item.label}
        </button>
      ))}
    </div>
  );
}
