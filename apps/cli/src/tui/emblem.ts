// The three faces from the V1 console: the eye, Sparky and Vesper. Art, colour
// masks and idle-loop timings are V1's (faraday_ops/tui/widgets/emblem.py).

import { readFileSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { PALETTE, paint } from "./theme.ts";
import type { ColorDepth } from "./theme.ts";

export const FACES = ["eye", "sparky", "vesper"] as const;
export type FaceName = (typeof FACES)[number];

interface Frame {
  art: string[];
  mask: string[];
  seconds: number;
}

const COLOURS: Record<string, string> = {
  b: PALETTE.eyeBlue,
  o: PALETTE.eyeOrange,
  y: PALETTE.warning,
  v: PALETTE.violet,
  e: PALETTE.ember,
  d: "#8FA3BF",
};

const eye = (middle: string, mask: string, seconds: number): Frame => ({
  art: ["   .-=-.   ", middle, "   '-=-'   "],
  mask: ["   bbbbb   ", mask, "   bbbbb   "],
  seconds,
});
const sparky = (hand: string, seconds: number): Frame => ({
  art: ["  .-=~=-.  ", ` („• ֊ •„)${hand}`, "  '-=~=-'  "],
  mask: ["  bbbbbbb  ", " beo o oebo", "  bbbbbbb  "],
  seconds,
});
const owl = (ears: string, eyes: string, earMask: string, eyeMask: string, seconds: number): Frame => ({
  art: [ears, eyes, "   (   )   ", '  --"-"--  '],
  mask: [earMask, eyeMask, "   v   v   ", "  ddvdvdd  "],
  seconds,
});

const FRAMES: Record<FaceName, Frame[]> = {
  eye: [
    eye(" .' (O) '. ", " bb ooo bb ", 3.0),
    eye(" .'(O)  '. ", " bbooo  bb ", 1.0),
    eye(" .' (O) '. ", " bb ooo bb ", 0.6),
    eye(" .'  (O)'. ", " bb  ooobb ", 1.0),
  ],
  sparky: [sparky("੭", 2.5), sparky("ﾉ", 0.35), sparky("੭", 0.35), sparky("ﾉ", 0.35), sparky("੭", 0.35)],
  vesper: [
    owl("    ,_,    ", "   (O,O)   ", "    vvv    ", "   voyov   ", 3.0),
    owl("   ,_,     ", "  (O,O)    ", "   vvv     ", "  voyov    ", 1.2),
    owl("    ,_,    ", "   (O,O)   ", "    vvv    ", "   voyov   ", 0.5),
    owl("     ,_,   ", "    (O,O)  ", "     vvv   ", "    voyov  ", 1.2),
  ],
};

export function parseFace(value: string): FaceName | null {
  const word = value.trim().toLowerCase();
  if (word === "eye" || word === "nebula") return "eye";
  if (word === "sparky" || word === "buddy") return "sparky";
  if (word === "vesper" || word === "owl") return "vesper";
  return null;
}

function frameAt(face: FaceName, time: number): Frame {
  const frames = FRAMES[face];
  let t = time % frames.reduce((sum, frame) => sum + frame.seconds, 0);
  for (const frame of frames) {
    if (t < frame.seconds) return frame;
    t -= frame.seconds;
  }
  return frames[0];
}

export function renderFace(face: FaceName, time: number, depth: ColorDepth, reducedMotion: boolean): string[] {
  const frame = reducedMotion ? FRAMES[face][0] : frameAt(face, Math.max(0, time));
  return frame.art.map((line, row) => {
    const mask = [...frame.mask[row]];
    const chars = [...line];
    let out = "";
    let start = 0;
    for (let i = 1; i <= chars.length; i++) {
      if (i < chars.length && mask[i] === mask[start]) continue;
      const run = chars.slice(start, i).join("");
      const colour = COLOURS[mask[start] ?? " "];
      out += colour ? paint(run, colour, depth) : run;
      start = i;
    }
    return out;
  });
}

function faceFile(): string {
  return join(process.env.FARADAY_HOME || join(homedir(), ".local", "share", "faraday", "v2"), "console-face");
}

export function loadFace(): FaceName {
  try {
    return parseFace(readFileSync(faceFile(), "utf8")) ?? "eye";
  } catch {
    return "eye";
  }
}

export function saveFace(face: FaceName): boolean {
  try {
    writeFileSync(faceFile(), `${face}\n`);
    return true;
  } catch {
    return false;
  }
}
