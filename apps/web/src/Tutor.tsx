import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import type { BootstrapState } from "@faraday/protocol";
import type { Page } from "./types.ts";
import { NebulaMark, usePageVisible } from "./NebulaMark.tsx";
import { CompanionMenu } from "./CompanionMenu.tsx";
import { isPageBackdrop, readCompanionLayout, readObstacles } from "./companionDom.ts";
import { pointInRect, pointOverCompanion, shouldCheckHover } from "./companionHit.ts";
import {
  COMPANION_EDGE,
  HANDLE_SIZE,
  NUDGE_STEP,
  clampToBounds,
  handleBox,
  nudgeSpot,
  peekSpot,
  perchSpot,
  roamBounds,
} from "./companionLayout.ts";
import type { BodySize, Bounds, CompanionLayout, PerchAnchor, PeekSide, Spot } from "./companionLayout.ts";
import { buildOccupancy, chooseRoamSpot, hasArrived, isFreeSpot, layerAt, leastCoveredSpot, nearestFreeSpot } from "./companionSpace.ts";
import type { Layer, Occupancy } from "./companionSpace.ts";
import { nextPeekAt, peekEndsAt, peekIsDue, peekSideAt } from "./companionPeek.ts";
import { PERCH_EVENT, parsePerch, perchAnchorOf, readPerch, writePerch } from "./companionPerch.ts";
import type { PerchChoice } from "./companionPerch.ts";
import "./companion.css";

// The companion is a living nebula body that floats freely over the page: no
// card, no box. It drifts between spots on screen, notices the cursor (leaning
// toward it, and following at a friendly distance when it comes close),
// dozes off when the tab has been untouched for a while, and now and then
// offers a short piece of advice in a speech wisp beside it. Advice cycles
// Off -> App tips -> Code tips from the small pill that rides with it.

const ADVICE_KEY = "faraday.companion.advice";
// A dropped companion holds its place this long, then goes back to roaming. The place is not saved across reloads.
const DROP_HOLD_MS = 90000;

// Grid of the roaming body: a ~202 px square of studio ASCII art. The nebula
// eye uses dense glyphs (56x30 cells at 6px); Sparky and Vesper use braille
// sub-cells (45x25 cells). Glyph defaults live in avatarDefaults.ts.
const FONT_PX = 6;
function companionGrid(persona: string): { width: number; height: number } {
  return persona === "nebula" ? { width: 56, height: 30 } : { width: 45, height: 25 };
}
const BODY_W = 203;
const BODY_H = 203;
const BODY: BodySize = { width: BODY_W, height: BODY_H };
const EDGE = COMPANION_EDGE;
// A parked companion looks again for free space this often.
const PARKED_RECHECK_MS = 1500;
// While it glides, the page is read again this often to decide the layer.
const READ_EVERY_MS = 250;
const PARK_ANCHORS: readonly PerchAnchor[] = ["bottom-left", "bottom-right", "top-right"];

/** The page as the companion sees it right now: layout, roam bounds, and the text and controls it must not cover. */
interface Space {
  layout: CompanionLayout;
  bounds: Bounds;
  content: Occupancy;
}

/**
 * A roam spot: the preferred one while it is still free of text and controls,
 * else a random free spot, else null. Panes and card padding are not obstacles.
 */
function freeRoamSpot(space: Space, preferred: Spot | null, from?: Spot): Spot | null {
  if (preferred && isFreeSpot(space.content, preferred, BODY)) return preferred;
  return chooseRoamSpot(space.content, space.bounds, BODY, Math.random, from);
}

/** With no free spot on the page, the companion waits at the edge corner with the least text behind it, drawn behind the page. */
function parkSpot(space: Space): Spot {
  const corners = PARK_ANCHORS.map((anchor) => perchSpot(anchor, space.layout, BODY));
  return leastCoveredSpot(space.content, corners, BODY) ?? corners[0];
}

export type CompanionAdvice = "off" | "app" | "code";

export function readAdvice(): CompanionAdvice {
  try {
    const v = window.localStorage.getItem(ADVICE_KEY);
    if (v === "off" || v === "app" || v === "code") return v;
  } catch {
    // storage may be blocked; the default below still works
  }
  return "app";
}

export function writeAdvice(value: CompanionAdvice): void {
  try {
    window.localStorage.setItem(ADVICE_KEY, value);
  } catch {
    // ignore
  }
}

const APP_TIPS: Record<Page, string[]> = {
  today: [
    "Today is the watchtower: running work sits at the top, approvals wait just under it.",
    "If a run is waiting on you, open Work and answer the card at the top of the thread.",
    "Press Ctrl K to jump anywhere, or to start a run without leaving the keyboard.",
  ],
  work: [
    "Each conversation keeps its own thread on the left; click one to carry on where you stopped.",
    "New runs start from the composer at the bottom. Give them a clear first sentence.",
    "The panel on the right shows files and checks for the open thread.",
    "You can attach files to a message. Only models on this computer read them.",
    "If your project has an AGENTS.md file, Faraday asks before it follows it.",
    "Faraday can read a public web page. It asks first.",
  ],
  fleet: [
    "Fleet lays out your roles and who reports to whom. Select a role to see its instructions.",
    "Tool connections live under Connect, not here.",
  ],
  library: [
    "Library holds skills, prompts and notes you can attach to a run.",
    "Keep prompts short and declarative: one skill, one job.",
  ],
  automate: [
    "Automations run on a schedule or a trigger. Check their last run before you trust them.",
    "A silent automation is not always a healthy one: look at its last run time.",
  ],
  connect: [
    "Connect lists every tool with its live status. Open a row to see its details.",
    "What a plugin returns stays with the models on this computer unless you mark it as public.",
    "Set up a helper here if you want Faraday to offer to hand it jobs that are too big for your model.",
    "A red connection means the tool cannot be reached right now; the rest keep working.",
    "Websites and pictures are off until you turn them on here. Each card says what it does and where its limits are.",
  ],
  control: [
    "Settings holds safety and harness settings. Change one thing at a time and watch the status beside it.",
    "Depth decides how much Faraday explains; Access decides what it may do without asking.",
  ],
};

const CODE_TIPS = [
  "Small commits, one idea each, make a bisect easy later.",
  "Name things after what they mean, not how they are built.",
  "If a function needs a comment to explain its flow, it may want a smaller function.",
  "Tests that only pass at one size are usually missing a case.",
  "Prefer pure functions for logic: same inputs, same outputs, no clock, no randomness.",
  "A bug fix without a failing test first is a guess that happened to work.",
  "Delete code you no longer call; dead code is a rumour about the past.",
  "Errors are part of the interface: make them say what to do next.",
  "Typecheck before you run; the cheapest failure is the one caught at compile time.",
  "Measure before you optimise, and write the number down.",
];

function pickTip(page: Page, kind: CompanionAdvice, last: string): string {
  const pool = kind === "code" ? CODE_TIPS : APP_TIPS[page];
  const options = pool.filter((tip) => tip !== last);
  return options[Math.floor(Math.random() * options.length)] ?? pool[0];
}

interface Bubble {
  text: string;
  side: "left" | "right";
  until: number;
}

// How many steps a keyboard nudge looks ahead for a free spot.
const NUDGE_LOOKAHEAD = 12;

const KEY_STEPS: Record<string, [number, number]> = {
  ArrowLeft: [-1, 0],
  ArrowRight: [1, 0],
  ArrowUp: [0, -1],
  ArrowDown: [0, 1],
};

export function Companion({ state, page, advice }: { state: BootstrapState; page: Page; advice: CompanionAdvice }) {
  const persona = state.preferences.companion;
  const reduced = state.preferences.reducedMotion;
  const visible = usePageVisible();
  const active = state.runs.some((run) => !["done", "failed", "cancelled"].includes(run.status));
  const pending = state.approvals.some((approval) => approval.status === "pending");

  const [perch, setPerch] = useState<PerchChoice>(() => readPerch());
  const [menu, setMenu] = useState<{ x: number; y: number } | null>(null);
  const [pos, setPos] = useState<Spot>({ x: 0, y: 0 });
  const [facing, setFacing] = useState<"left" | "right">("right");
  const [awake, setAwake] = useState(true);
  const [hovering, setHovering] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [bubble, setBubble] = useState<Bubble | null>(null);
  const holderRef = useRef<HTMLDivElement>(null);
  const bodyRef = useRef<HTMLDivElement>(null);
  const handleRef = useRef<HTMLDivElement>(null);
  const lastMoveAt = useRef(0);
  const hoverAt = useRef<number | null>(null);
  const spaceRef = useRef<Space | null>(null);
  const perchRef = useRef(perch);
  perchRef.current = perch;
  const posRef = useRef(pos);
  posRef.current = pos;

  // Mutable behaviour state lived in one ref so the animation loop stays light.
  const sim = useRef({
    x: 0,
    y: 0,
    vx: 0,
    vy: 0,
    targetX: 0,
    targetY: 0,
    placed: false,
    nextWander: 0,
    pointerX: -1,
    pointerY: -1,
    pointerSeen: 0,
    now: 0,
    lastInput: 0,
    nextAdvice: 0,
    lastTip: "",
    dragging: false,
    pressing: false,
    dragOffX: 0,
    dragOffY: 0,
    moved: false,
    peeking: false,
    peekUntil: 0,
    nextPeek: 0,
    parked: false,
    layer: "behind" as Layer,
    arrivalChecked: false,
    holdUntil: 0,
    lastRead: 0,
  });

  const mood = useMemo(() => {
    if (pending) return "alert";
    if (active) return "thinking";
    if (state.live.status === "speaking" || state.live.status === "listening" || state.live.status === "coding") {
      return state.live.status;
    }
    if (!awake) return "sleeping";
    if (hovering) return "listening";
    return "idle";
  }, [pending, active, state.live.status, awake, hovering]);

  const say = useCallback((text: string, ms = 9000) => {
    const p = posRef.current;
    const side: "left" | "right" = p.x + BODY_W / 2 > window.innerWidth / 2 ? "left" : "right";
    setBubble({ text, side, until: performance.now() + ms });
  }, []);

  // Read the page once per decision: the layout, the roam bounds and the text and controls that a roam spot must avoid.
  const refreshSpace = useCallback((): Space => {
    const layout = readCompanionLayout();
    const view = { width: layout.viewportWidth, height: layout.viewportHeight };
    const space: Space = { layout, bounds: roamBounds(layout, BODY), content: buildOccupancy(readObstacles(), view) };
    spaceRef.current = space;
    return space;
  }, []);

  // "front" draws the body over the page (only ever on a spot free of text and controls); "behind" tucks it under panes.
  const setLayer = useCallback((layer: Layer) => {
    const s = sim.current;
    if (s.layer === layer) return;
    s.layer = layer;
    holderRef.current?.setAttribute("data-layer", layer);
  }, []);

  // A new target restarts the arrival check that decides the body's layer.
  const aimAt = useCallback((spot: Spot) => {
    const s = sim.current;
    s.targetX = spot.x;
    s.targetY = spot.y;
    s.arrivalChecked = false;
  }, []);

  // Puts the body at a spot straight away, with its layer.
  const placeAt = useCallback(
    (spot: Spot, layer: Layer) => {
      const s = sim.current;
      s.x = spot.x;
      s.y = spot.y;
      s.vx = 0;
      s.vy = 0;
      aimAt(spot);
      setLayer(layer);
      setPos((prev) => (Math.abs(prev.x - spot.x) < 0.1 && Math.abs(prev.y - spot.y) < 0.1 ? prev : spot));
    },
    [aimAt, setLayer],
  );

  // Put the companion where its choice says. A perch parks at its anchor. Roaming keeps the
  // current spot while it is still free, and glides to a free one when content has covered it.
  const settle = useCallback(
    (choice: PerchChoice) => {
      const space = refreshSpace();
      const s = sim.current;
      const anchor = perchAnchorOf(choice);
      if (anchor) {
        s.placed = true;
        s.parked = false;
        placeAt(perchSpot(anchor, space.layout, BODY), "behind");
        return;
      }
      if (!s.placed) {
        const free = freeRoamSpot(space, null);
        s.placed = true;
        s.parked = free === null;
        placeAt(free ?? parkSpot(space), free ? "front" : "behind");
        return;
      }
      const current = clampToBounds({ x: s.x, y: s.y }, space.bounds);
      const free = freeRoamSpot(space, current);
      s.parked = free === null;
      s.x = current.x;
      s.y = current.y;
      aimAt(free ?? parkSpot(space));
      setLayer(layerAt(space.content, current, BODY));
    },
    [refreshSpace, placeAt, aimAt, setLayer],
  );

  // Initial spot. Re-run on a perch change and a page change.
  useLayoutEffect(() => {
    settle(perch);
  }, [perch, page, settle]);

  // Resize: re-settle after the window stops changing (trailing, so a drag costs one pass).
  useEffect(() => {
    let timer = 0;
    const onResize = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => settle(perchRef.current), 150);
    };
    window.addEventListener("resize", onResize);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("resize", onResize);
    };
  }, [settle]);

  useEffect(() => {
    const onPerch = (event: Event) => setPerch(parsePerch((event as CustomEvent).detail));
    window.addEventListener(PERCH_EVENT, onPerch);
    return () => window.removeEventListener(PERCH_EVENT, onPerch);
  }, []);

  const choose = useCallback((choice: PerchChoice) => {
    writePerch(choice);
    setPerch(choice);
    setMenu(null);
    handleRef.current?.focus();
  }, []);

  const closeMenu = useCallback(() => {
    setMenu(null);
    handleRef.current?.focus();
  }, []);

  // The body is click-through, so right-clicks reach the page beneath it. This one
  // document listener opens the perch menu only when the pointer is over the body's
  // box and the element under the pointer is page background, not a card or control.
  useEffect(() => {
    const onDocumentContextMenu = (event: MouseEvent) => {
      const body = bodyRef.current;
      if (!body || !pointInRect(event.clientX, event.clientY, body.getBoundingClientRect())) return;
      if (!isPageBackdrop(document.elementFromPoint(event.clientX, event.clientY))) return;
      event.preventDefault();
      setMenu({ x: event.clientX, y: event.clientY });
    };
    document.addEventListener("contextmenu", onDocumentContextMenu);
    return () => document.removeEventListener("contextmenu", onDocumentContextMenu);
  }, []);

  // Advice: at most every ~45-85 s, only while the user has been active.
  useEffect(() => {
    if (advice === "off" || reduced) {
      setBubble(null);
      return;
    }
    const s = sim.current;
    s.nextAdvice = performance.now() + 16000;
    const timer = window.setInterval(() => {
      const now = performance.now();
      if (now < s.nextAdvice || document.visibilityState === "hidden") return;
      if (now - s.lastInput > 45000) return; // user is away; let them read in peace
      const text = pickTip(page, advice, s.lastTip);
      s.lastTip = text;
      s.nextAdvice = now + 45000 + Math.random() * 40000;
      say(text);
    }, 2000);
    return () => window.clearInterval(timer);
  }, [advice, reduced, page, say]);

  // Dismiss a bubble when its time is up.
  useEffect(() => {
    if (!bubble) return;
    const timer = window.setTimeout(() => setBubble(null), Math.max(0, bubble.until - performance.now()));
    return () => window.clearTimeout(timer);
  }, [bubble]);

  // Whether the pointer is over the companion (body or handle), from its simulated box, so it is O(1) per check.
  const hoverCheck = useCallback((x: number, y: number) => {
    const s = sim.current;
    const boxes = [
      { left: s.x, top: s.y, right: s.x + BODY_W, bottom: s.y + BODY_H },
      handleBox({ x: s.x, y: s.y }, BODY),
    ];
    const over = pointOverCompanion(x, y, boxes);
    setHovering((prev) => (prev === over ? prev : over));
  }, []);

  // Pointer tracking: the creature notices the cursor as it moves around, and fades while the cursor is over it.
  useEffect(() => {
    const onMove = (event: PointerEvent) => {
      const s = sim.current;
      const t = performance.now();
      s.pointerX = event.clientX;
      s.pointerY = event.clientY;
      s.pointerSeen = t;
      s.lastInput = t;
      if (t - lastMoveAt.current > 120) {
        lastMoveAt.current = t;
        setAwake(true);
      }
      if (shouldCheckHover(t, hoverAt.current)) {
        hoverAt.current = t;
        hoverCheck(event.clientX, event.clientY);
      }
    };
    const onLeave = () => {
      sim.current.pointerSeen = 0;
      setHovering(false);
    };
    const onUp = () => {
      sim.current.pressing = false;
    };
    window.addEventListener("pointermove", onMove, { passive: true });
    window.addEventListener("pointerdown", onMove, { passive: true });
    window.addEventListener("pointerup", onUp, { passive: true });
    document.documentElement.addEventListener("pointerleave", onLeave);
    return () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerdown", onMove);
      window.removeEventListener("pointerup", onUp);
      document.documentElement.removeEventListener("pointerleave", onLeave);
    };
  }, [hoverCheck]);

  // Content can scroll under a companion drawn in front of the page: drop it behind once its spot is no longer free.
  useEffect(() => {
    let last = 0;
    let timer = 0;
    const check = () => {
      timer = 0;
      last = performance.now();
      const s = sim.current;
      if (s.layer !== "front" || s.dragging) return;
      const space = refreshSpace();
      if (!isFreeSpot(space.content, { x: s.x, y: s.y }, BODY)) setLayer("behind");
    };
    const onScroll = () => {
      if (timer) return;
      timer = window.setTimeout(check, Math.max(0, last + 150 - performance.now()));
    };
    document.addEventListener("scroll", onScroll, { capture: true, passive: true });
    return () => {
      document.removeEventListener("scroll", onScroll, { capture: true });
      window.clearTimeout(timer);
    };
  }, [refreshSpace, setLayer]);

  // Doze off after 45 s without input.
  useEffect(() => {
    const timer = window.setInterval(() => {
      const s = sim.current;
      if (!s.dragging && performance.now() - s.lastInput > 45000) setAwake(false);
    }, 4000);
    return () => window.clearInterval(timer);
  }, []);

  // The roaming brain: a small spring simulation at display rate. Every 6-12 s it
  // glides to a free spot (one free of text and controls), passing behind panes on the
  // way, and is drawn in front of the page only once it has arrived there. When the
  // cursor comes within ~280 px it leans toward it. Roaming stops while the companion
  // is perched or parked, and while a dropped companion holds its place.
  useEffect(() => {
    if (reduced || !visible || perch !== "roam") return;
    const s = sim.current;
    s.now = performance.now();
    s.nextWander = s.now + 3000;
    let raf = 0;
    let last = s.now;
    const wander = () => {
      s.nextWander = s.now + 6000 + Math.random() * 6000;
      const space = refreshSpace();
      const free = freeRoamSpot(space, null, { x: s.x, y: s.y });
      s.parked = free === null;
      aimAt(free ?? parkSpot(space));
    };
    const step = (t: number) => {
      const dt = Math.min(0.05, (t - last) / 1000);
      last = t;
      s.now = t;
      if (!s.dragging) {
        const pointerFresh = s.pointerSeen > 0 && t - s.pointerSeen < 6000;
        const dx = s.pointerX - (s.x + BODY_W / 2);
        const dy = s.pointerY - (s.y + BODY_H / 2);
        if (pointerFresh) hoverCheck(s.pointerX, s.pointerY);
        if (pointerFresh && Math.hypot(dx, dy) < 280) {
          setFacing(dx >= 0 ? "right" : "left");
        } else if (!s.peeking && !s.parked && t > s.nextWander && t > s.holdUntil) {
          wander();
        }
        if (s.peeking && t > s.peekUntil) {
          s.peeking = false;
          wander();
        }
        const ax = (s.targetX - s.x) * 0.8;
        const ay = (s.targetY - s.y) * 0.8;
        s.vx = (s.vx + ax * dt) * Math.exp(-1.8 * dt);
        s.vy = (s.vy + ay * dt) * Math.exp(-1.8 * dt);
        s.x += s.vx * dt;
        s.y += s.vy * dt;
        // Only a peek may leave the viewport edge; everything else stays inside the roam bounds.
        const bounds = spaceRef.current?.bounds;
        if (!s.peeking && bounds) {
          const clamped = clampToBounds({ x: s.x, y: s.y }, bounds);
          if (clamped.x !== s.x) {
            s.x = clamped.x;
            s.vx = 0;
          }
          if (clamped.y !== s.y) {
            s.y = clamped.y;
            s.vy = 0;
          }
        }
        const next = { x: s.x, y: s.y };
        setPos((prev) => (Math.abs(prev.x - s.x) < 0.1 && Math.abs(prev.y - s.y) < 0.1 ? prev : next));
        const want = s.targetX + BODY_W / 2 >= s.x + BODY_W / 2 ? "right" : "left";
        setFacing((f) => (f === want ? f : want));
        // Moving: in front while the body is over free space, behind text and controls. The page is read again
        // every quarter second on the way, so the check follows content that has changed. On arrival the spot is checked once.
        if (!hasArrived(Math.hypot(s.targetX - s.x, s.targetY - s.y), Math.hypot(s.vx, s.vy))) {
          if (t - s.lastRead > READ_EVERY_MS) {
            s.lastRead = t;
            refreshSpace();
          }
          const known = spaceRef.current;
          setLayer(known && isFreeSpot(known.content, { x: s.x, y: s.y }, BODY) ? "front" : "behind");
        } else if (!s.arrivalChecked) {
          s.arrivalChecked = true;
          setLayer(layerAt(refreshSpace().content, { x: s.targetX, y: s.targetY }, BODY));
        }
      }
      raf = window.requestAnimationFrame(step);
    };
    raf = window.requestAnimationFrame(step);
    return () => {
      window.cancelAnimationFrame(raf);
      s.peeking = false;
    };
  }, [reduced, visible, perch, refreshSpace, aimAt, setLayer, hoverCheck]);

  // Parked (no free spot on the page): look again now and then, and roam as soon as space appears.
  useEffect(() => {
    if (reduced || !visible || perch !== "roam") return;
    const s = sim.current;
    const timer = window.setInterval(() => {
      if (!s.parked || s.dragging || performance.now() < s.holdUntil) return;
      const space = refreshSpace();
      const free = freeRoamSpot(space, null);
      if (!free) return;
      s.parked = false;
      s.nextWander = performance.now();
      aimAt(free);
    }, PARKED_RECHECK_MS);
    return () => window.clearInterval(timer);
  }, [reduced, visible, perch, refreshSpace, aimAt]);

  // Peeks: every 20-40 s the roaming companion slides partly out from behind a pane edge for a few seconds.
  useEffect(() => {
    if (reduced || !visible || perch !== "roam") return;
    const s = sim.current;
    s.nextPeek = nextPeekAt(performance.now(), Math.random);
    const timer = window.setInterval(() => {
      const now = performance.now();
      if (s.peeking || s.dragging || s.pressing || s.parked || now < s.holdUntil || !peekIsDue(now, s.nextPeek)) return;
      if (document.visibilityState === "hidden") return;
      s.nextPeek = nextPeekAt(now, Math.random);
      const space = refreshSpace();
      const side: PeekSide = peekSideAt(Math.random);
      const spot = peekSpot(side, space.layout, BODY, s.y);
      s.peeking = true;
      s.peekUntil = peekEndsAt(now);
      aimAt(spot);
    }, 1000);
    return () => {
      window.clearInterval(timer);
      s.peeking = false;
    };
  }, [reduced, visible, perch, refreshSpace, aimAt]);

  // Drop: the companion stops where it was let go (clamped to the window), holds there for a while, then roams again.
  const dropAt = useCallback(
    (spot: Spot) => {
      const space = refreshSpace();
      const clamped = clampToBounds(spot, space.bounds);
      // Let go over text, it would be hidden for the whole hold: it settles on the nearest free spot instead.
      const dropped = nearestFreeSpot(space.content, space.bounds, BODY, clamped) ?? clamped;
      const s = sim.current;
      s.parked = false;
      s.holdUntil = performance.now() + DROP_HOLD_MS;
      placeAt(dropped, layerAt(space.content, dropped, BODY));
    },
    [refreshSpace, placeAt],
  );

  // Only the grab handle takes the pointer. The rest of the body stays click-through.
  const onHandlePointerDown = (event: React.PointerEvent<HTMLDivElement>) => {
    if (event.button !== 0) return;
    const s = sim.current;
    s.pressing = true;
    s.moved = false;
    s.lastInput = performance.now();
    setAwake(true);
    if (perch !== "roam") return; // a perched companion is a poke, not a drag
    refreshSpace();
    s.dragging = true;
    setDragging(true);
    s.dragOffX = event.clientX - s.x;
    s.dragOffY = event.clientY - s.y;
    s.vx = 0;
    s.vy = 0;
    setLayer("front");
    event.currentTarget.setPointerCapture(event.pointerId);
  };

  const onHandlePointerMove = (event: React.PointerEvent<HTMLDivElement>) => {
    const s = sim.current;
    if (!s.dragging) return;
    s.moved = true;
    const raw = { x: event.clientX - s.dragOffX, y: event.clientY - s.dragOffY };
    const bounds = spaceRef.current?.bounds;
    const p = bounds ? clampToBounds(raw, bounds) : raw;
    s.x = p.x;
    s.y = p.y;
    aimAt(p);
    setPos(p);
    hoverCheck(event.clientX, event.clientY);
  };

  const onHandlePointerUp = (event: React.PointerEvent<HTMLDivElement>) => {
    const s = sim.current;
    if (!s.pressing) return;
    s.pressing = false;
    const wasDragging = s.dragging;
    const moved = s.moved;
    s.dragging = false;
    if (wasDragging) {
      setDragging(false);
      try {
        event.currentTarget.releasePointerCapture(event.pointerId);
      } catch {
        // pointer capture can already be released
      }
      if (moved) {
        dropAt({ x: s.x, y: s.y });
      } else {
        const space = refreshSpace();
        setLayer(layerAt(space.content, { x: s.x, y: s.y }, BODY));
      }
    }
    if (wasDragging && moved) {
      say("I'll stay here for a while. Drag me again any time.", 3500);
    } else if (!moved) {
      // a poke greets the user with a tip
      say(pickTip(page, advice === "off" ? "app" : advice, s.lastTip), 6000);
    }
  };

  const onHandleKey = (event: React.KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "ContextMenu" || (event.key === "F10" && event.shiftKey)) {
      event.preventDefault();
      const rect = event.currentTarget.getBoundingClientRect();
      setMenu({ x: rect.left + rect.width / 2 - 100, y: rect.top + rect.height / 2 });
      return;
    }
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      say(pickTip(page, advice === "off" ? "app" : advice, sim.current.lastTip), 6000);
      return;
    }
    const direction = KEY_STEPS[event.key];
    if (!direction || perch !== "roam") return;
    event.preventDefault();
    const step = event.shiftKey ? NUDGE_STEP * 4 : NUDGE_STEP;
    const space = refreshSpace();
    const s = sim.current;
    s.lastInput = performance.now();
    // Move to the first free spot along the direction (a nudge that lands on text would otherwise snap back).
    const here = { x: s.x, y: s.y };
    let target = nudgeSpot(here, direction[0] * step, direction[1] * step, space.bounds);
    for (let k = 1; k <= NUDGE_LOOKAHEAD; k++) {
      const ahead = nudgeSpot(here, direction[0] * step * k, direction[1] * step * k, space.bounds);
      if (isFreeSpot(space.content, ahead, BODY)) {
        target = ahead;
        break;
      }
    }
    dropAt(target);
  };

  if (perch === "hidden") return null;

  const personaName = persona === "sparky" ? "Sparky" : persona === "vesper" ? "Vesper" : "Faraday";
  const grid = companionGrid(persona);
  const bubbleStyle: React.CSSProperties | undefined = bubble
    ? bubble.side === "left"
      ? { right: `calc(100vw - ${Math.max(EDGE, pos.x - 8)}px)`, top: `${Math.max(EDGE, pos.y + 8)}px` }
      : { left: `${pos.x + BODY_W + 8}px`, top: `${Math.max(EDGE, pos.y + 8)}px` }
    : undefined;

  return (
    <>
      <div
        ref={holderRef}
        className={`fa-companion ${reduced ? "is-reduced" : ""} ${awake ? "" : "is-asleep"} ${perch === "roam" ? "" : "is-perched"}`}
        data-mood={mood}
        data-perch={perch}
      >
        <div
          ref={bodyRef}
          className={`fa-companion-body ${hovering && !dragging ? "is-faded" : ""} ${awake ? "" : "is-asleep"}`}
          style={{ transform: `translate3d(${Math.round(pos.x)}px, ${Math.round(pos.y)}px, 0)` }}
          role="img"
          aria-label={`${personaName} companion, ${mood}`}
          data-facing={facing}
        >
          <NebulaMark
            width={grid.width}
            height={grid.height}
            fontPx={FONT_PX}
            transparent
            view="companion"
            interactive
            mood={mood}
            persona={persona}
            reducedMotion={reduced}
            label={`${personaName} companion`}
            className="fa-companion-nebula"
          />
        </div>
        <div
          ref={handleRef}
          className={`fa-companion-handle ${hovering || dragging ? "is-shown" : ""} ${dragging ? "is-dragging" : ""}`}
          style={{
            transform: `translate3d(${Math.round(pos.x + (BODY_W - HANDLE_SIZE) / 2)}px, ${Math.round(pos.y)}px, 0)`,
          }}
          role="button"
          tabIndex={0}
          title="Drag to move"
          aria-haspopup="menu"
          aria-label={`Move the ${personaName} companion. Arrow keys nudge it. Right-click for placement options.`}
          onPointerDown={onHandlePointerDown}
          onPointerMove={onHandlePointerMove}
          onPointerUp={onHandlePointerUp}
          onPointerCancel={onHandlePointerUp}
          onKeyDown={onHandleKey}
        >
          <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true" focusable="false">
            <g fill="currentColor">
              <circle cx="4.5" cy="3.5" r="1.2" />
              <circle cx="9.5" cy="3.5" r="1.2" />
              <circle cx="4.5" cy="7" r="1.2" />
              <circle cx="9.5" cy="7" r="1.2" />
              <circle cx="4.5" cy="10.5" r="1.2" />
              <circle cx="9.5" cy="10.5" r="1.2" />
            </g>
          </svg>
        </div>
        {bubble && (
          <div className={`fa-companion-bubble is-${bubble.side}`} style={bubbleStyle} role="status">
            {bubble.text}
          </div>
        )}
      </div>
      {/* The menu is a page-level layer, so it sits above every pane, not inside the body's layer behind them. */}
      {menu && createPortal(<CompanionMenu x={menu.x} y={menu.y} current={perch} onChoose={choose} onClose={closeMenu} />, document.body)}
    </>
  );
}
