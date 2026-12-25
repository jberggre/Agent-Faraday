import { useEffect, useState } from "react";

/** How far from the end still counts as reading the newest message. */
const NEAR_END_PX = 80;
const PENDING = ".fa-approval.is-pending";

/** Brings the approval that is waiting on screen. */
export function showPendingApproval(behavior: ScrollBehavior = "smooth"): void {
  document.querySelector(`.fa-timeline ${PENDING}`)?.scrollIntoView({ behavior, block: "nearest" });
}

/**
 * Keeps the chat at its newest content while the reader is at the end, and leaves them alone once they scroll up.
 * A new approval or a message they just sent is always brought on screen. Returns the ref for the timeline.
 */
export function useFollowChat(sessionId: string | undefined): (node: HTMLDivElement | null) => void {
  const [timeline, setTimeline] = useState<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!timeline) return;
    // On narrow screens the timeline does not scroll by itself: the page does.
    const scroller = () => (getComputedStyle(timeline).overflowY === "visible" ? (document.scrollingElement as HTMLElement) : timeline);
    const atEnd = () => {
      const box = scroller();
      return box.scrollHeight - box.scrollTop - box.clientHeight <= NEAR_END_PX;
    };
    const toEnd = () => {
      const box = scroller();
      box.scrollTop = box.scrollHeight;
    };
    let follow = true;
    let lastSent = timeline.querySelectorAll(".fa-msg-user").length;
    const seen = new WeakSet<Element>();
    const update = () => {
      const sent = timeline.querySelectorAll(".fa-msg-user").length;
      if (sent > lastSent) follow = true;
      lastSent = sent;
      if (follow) toEnd();
      const card = timeline.querySelector(PENDING);
      if (card && !seen.has(card)) {
        seen.add(card);
        card.scrollIntoView({ block: "nearest" });
      }
    };
    const onScroll = () => {
      follow = atEnd();
    };
    const content = new MutationObserver(update);
    content.observe(timeline, { childList: true, subtree: true, characterData: true });
    const size = new ResizeObserver(() => {
      if (follow) toEnd();
    });
    size.observe(timeline);
    timeline.addEventListener("scroll", onScroll, { passive: true });
    window.addEventListener("scroll", onScroll, { passive: true });
    update();
    return () => {
      content.disconnect();
      size.disconnect();
      timeline.removeEventListener("scroll", onScroll);
      window.removeEventListener("scroll", onScroll);
    };
  }, [timeline, sessionId]);

  return setTimeline;
}
