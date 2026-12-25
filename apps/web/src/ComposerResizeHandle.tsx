import { useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { COMPOSER_MIN_HEIGHT, composerMaxHeight, dragComposerHeight, stepComposerHeight } from "./composerSize.ts";

// A thin strip on the top edge of the message box. Dragging up makes the box taller.
export function ComposerResizeHandle({
  currentHeight,
  valueNow,
  onResize,
  onReset,
}: {
  currentHeight: () => number;
  valueNow?: number;
  onResize: (height: number) => void;
  onReset: () => void;
}) {
  const drag = useRef<{ pointerId: number; startY: number; startHeight: number } | null>(null);
  const [dragging, setDragging] = useState(false);

  const onPointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    event.preventDefault();
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.current = { pointerId: event.pointerId, startY: event.clientY, startHeight: currentHeight() };
    setDragging(true);
  };

  const onPointerMove = (event: PointerEvent<HTMLDivElement>) => {
    const active = drag.current;
    if (!active || active.pointerId !== event.pointerId) return;
    onResize(dragComposerHeight(active.startHeight, active.startY, event.clientY, window.innerHeight));
  };

  const endDrag = (event: PointerEvent<HTMLDivElement>) => {
    const active = drag.current;
    if (!active || active.pointerId !== event.pointerId) return;
    drag.current = null;
    setDragging(false);
    if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
    event.preventDefault();
    const direction = event.key === "ArrowUp" ? "taller" : "shorter";
    onResize(stepComposerHeight(currentHeight(), direction, event.shiftKey, window.innerHeight));
  };

  return (
    <div
      role="separator"
      aria-orientation="horizontal"
      aria-label="Resize message box"
      aria-valuemin={COMPOSER_MIN_HEIGHT}
      aria-valuemax={composerMaxHeight(window.innerHeight)}
      aria-valuenow={valueNow}
      tabIndex={0}
      className={`fa-composer-handle ${dragging ? "is-dragging" : ""}`}
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={endDrag}
      onPointerCancel={endDrag}
      onDoubleClick={onReset}
      onKeyDown={onKeyDown}
    >
      <span className="fa-composer-grip" aria-hidden="true" />
    </div>
  );
}
