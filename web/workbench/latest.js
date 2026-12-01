// Small guards for answers that arrive late, presses that repeat, and the keyboard's place in a re-drawn page.

/** Only the newest of several requests may use its answer: `const mine = turn.begin(); … if (!mine()) return;` */
export function latest() {
  let newest = 0;
  return {
    begin() {
      newest += 1;
      const own = newest;
      return () => own === newest;
    },
    cancel() {
      newest += 1;
    },
  };
}

/** One request per key at a time; a press that comes while it runs does nothing. */
export function once() {
  const running = new Set();
  return async (key, run) => {
    if (running.has(key)) return undefined;
    running.add(key);
    try {
      return await run();
    } finally {
      running.delete(key);
    }
  };
}

const describe = (element) =>
  JSON.stringify([
    element.tagName,
    Object.entries(element.dataset || {}).sort(),
    element.getAttribute?.("aria-label") || "",
    element.getAttribute?.("href") || "",
    String(element.textContent || "").trim().slice(0, 80),
  ]);

/** What to look for again after the page is drawn anew. */
export function focusMark(root, element) {
  const key = describe(element);
  const same = [...root.querySelectorAll(element.tagName)].filter((item) => describe(item) === key);
  return { element, key, tag: element.tagName, place: Math.max(0, same.indexOf(element)), id: element.id || "", name: element.name || "" };
}

/** The same control after the redraw, or null. An embedded panel keeps its own nodes, so those come first. */
export function findMark(root, mark, escape = (value) => value) {
  if (root.contains(mark.element)) return mark.element;
  const named = (mark.id && root.querySelector(`#${escape(mark.id)}`)) || (mark.name && root.querySelector(`[name="${escape(mark.name)}"]`));
  if (named) return named;
  const same = [...root.querySelectorAll(mark.tag)].filter((item) => describe(item) === mark.key);
  return same[mark.place] || same[0] || null;
}
