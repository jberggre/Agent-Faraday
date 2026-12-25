// Design packs: the print checks catch what would fail on the printer, the model gets the reasons back,
// and a finished pack holds separate parts per color. OpenSCAD cases are skipped where it is not installed.
import test from "node:test";
import assert from "node:assert/strict";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { probeSandbox } from "@faraday/sys";
import { kindProblems, makeDesignPack, parseIdeas } from "../packages/kernel/src/suggestions/designPack.ts";
import { EXAMPLES, SHAPE_NAMES } from "../packages/kernel/src/suggestions/shapes.ts";
import { buildDesign, sourceProblems, stlBounds, wrapSource } from "../packages/kernel/src/suggestions/scadCheck.ts";
import type { ChatMessage } from "../packages/kernel/src/suggestions/types.ts";
import { tempDir } from "./helpers.ts";

const canRun = existsSync("/usr/bin/openscad") && (await probeSandbox()).proven;
const skip = canRun ? false : "needs OpenSCAD and the sandbox";
const HEX = ["#C62828", "#FFFFFF"];
const GOOD = `module color1() { cylinder(h = 3, d = 60, $fn = 48); }
module color2() { translate([0, 0, 2.5]) linear_extrude(1.5) text("LOVE", size = 10, halign = "center", valign = "center"); }`;
const BRIEF = { subject: "Valentine's Day gifts", details: "" };
const IDEAS = JSON.stringify([{ name: "Love Coaster", what: "A coaster.", shape: "60 mm disc", colors: [{ name: "Red", hex: HEX[0] }, { name: "White", hex: HEX[1] }], listing: "A small coaster." }]);

test("reading outside files and missing colors are refused before anything runs", () => {
  assert.equal(sourceProblems(GOOD, 2).length, 0);
  assert.match(sourceProblems('module color1() { import("/etc/passwd"); }', 1).join(), /import/);
  assert.match(sourceProblems("include <x.scad>\nmodule color1() {}", 1).join(), /include/);
  assert.match(sourceProblems("module color1() {}", 2).join(), /color2/);
});

test("ideas without a name, shape or valid color are dropped, and at most three are kept", () => {
  assert.equal(parseIdeas(`Here you go: ${IDEAS}`).length, 1);
  assert.deepEqual(parseIdeas("no list here"), []);
  assert.deepEqual(parseIdeas('[{"name":"x","shape":"y","colors":[{"hex":"red\\");"}]}, null]'), []);
  const one = JSON.parse(IDEAS)[0];
  assert.equal(parseIdeas(JSON.stringify([one, one, one, one])).length, 3);
});

test("a good two-color design exports parts that do not share space", { skip }, async () => {
  const tmp = tempDir();
  try {
    const check = await buildDesign(tmp.dir, GOOD, HEX);
    assert.deepEqual(check.problems, []);
    assert.deepEqual(check.files, ["print-color-1.stl", "print-color-2.stl"]);
    assert.equal(check.size?.[0], 60);
    assert.equal(check.size?.[2], 4);
    assert.ok(stlBounds(readFileSync(join(tmp.dir, "print-color-2.stl"), "utf8")).min[2] >= 2.49);
    assert.match(wrapSource(GOOD, HEX), /difference\(\) \{ color1\(\); union\(\) \{ color2\(\); \} \}/);
  } finally {
    tmp.cleanup();
  }
});

test("designs that would fail on the printer are named in plain words", { skip }, async () => {
  const tmp = tempDir();
  const problems = async (source: string) => (await buildDesign(tmp.dir, source, [HEX[0]])).problems.join(" ");
  try {
    assert.match(await problems("module color1() { translate([0,0,5]) cube(30); }"), /sit flat/);
    assert.match(await problems("module color1() { cube(300); }"), /under 200 mm/);
    assert.match(await problems("module color1() { cube(2); }"), /at least 15 mm/);
    assert.match(await problems("module color1() { cube(20); translate([50,0,0]) cube(20); }"), /2 separate pieces/);
    assert.match(await problems("module color1() { cube(20); }\ncolor1();"), /outside the color modules/);
    assert.match(await problems("module color1() { cube(20) }"), /OpenSCAD reported/);
    assert.match(await problems("module color1() { hart(20); cube(20); }"), /hart/);
  } finally {
    tmp.cleanup();
  }
});

test("a failed check goes back to the model, and the pack is finished on the next try", { skip }, async () => {
  const tmp = tempDir();
  const asked: ChatMessage[][] = [];
  const replies = [IDEAS, "```scad\nmodule color1() { translate([0,0,9]) cube(30); }\nmodule color2() { cube(1); }\n```", `\`\`\`scad\n${GOOD}\n\`\`\``];
  try {
    const pack = await makeDesignPack(
      { dir: tmp.dir, search: async () => { throw new Error("offline"); }, chat: async (m) => { asked.push(structuredClone(m)); return replies[asked.length - 1]; } },
      BRIEF,
      [],
    );
    assert.match(asked[2].at(-1)?.content ?? "", /cannot be used yet/);
    assert.deepEqual(pack.designs.map((d) => d.ok), [true]);
    const files = readdirSync(join(pack.dir, "1-love-coaster")).sort();
    for (const file of ["design.scad", "listing.md", "preview.png", "print-color-1.stl", "print-color-2.stl"]) assert.ok(files.includes(file), `${file} in ${files}`);
    const png = readFileSync(join(pack.dir, "1-love-coaster", "preview.png"));
    assert.equal(png.subarray(1, 4).toString(), "PNG");
    assert.ok(png.length > 3000, "the preview is not blank");
    assert.match(readFileSync(join(pack.dir, "1-love-coaster", "listing.md"), "utf8"), /Not on the website/);
  } finally {
    tmp.cleanup();
  }
});

test("when nothing passes, the pack fails with a plain message and leaves no folder", { skip }, async () => {
  const tmp = tempDir();
  let calls = 0;
  try {
    await assert.rejects(
      makeDesignPack({ dir: tmp.dir, search: async () => "", chat: async () => (calls++ === 0 ? IDEAS : "sorry") }, BRIEF, []),
      /None of the designs passed/,
    );
    assert.equal(calls, 4);
    assert.equal(existsSync(tmp.dir), false);
  } finally {
    tmp.cleanup();
  }
});

test("the ready-made shapes cannot be replaced, and each kind of product has sensible sizes", () => {
  assert.match(sourceProblems("module heart(w) { square(w); }\nmodule color1() { heart(9); }", 1).join(), /heart.*already there/);
  assert.deepEqual(kindProblems("bookmark", [30, 140, 1.6]), []);
  assert.match(kindProblems("bookmark", [30, 140, 4.6]).join(), /4\.6 mm thick.*2\.4/);
  assert.match(kindProblems("coaster", [40, 40, 4]).join(), /40 mm wide/);
  assert.deepEqual(kindProblems("other", [40, 40, 40]), []);
});

test("every example made from the ready-made shapes prints, in a sensible size, and together they use every shape", { skip }, async () => {
  for (const name of SHAPE_NAMES) assert.ok(EXAMPLES.some((e) => new RegExp(`\\b${name}\\(`).test(e.source)), `an example uses ${name}`);
  await Promise.all(EXAMPLES.map(async (example) => {
    const tmp = tempDir();
    try {
      const check = await buildDesign(tmp.dir, example.source, HEX.slice(0, example.colors));
      assert.deepEqual(check.problems, [], example.name);
      assert.deepEqual(kindProblems(example.kind, check.size as [number, number, number]), [], example.name);
    } finally {
      tmp.cleanup();
    }
  }));
});

test("the heart is a real heart: even on both sides, a point at the bottom and a dip at the top", { skip }, async () => {
  const tmp = tempDir();
  try {
    const check = await buildDesign(tmp.dir, "module color1() { body(3) heart(50); }", [HEX[0]]);
    assert.deepEqual(check.problems, []);
    assert.ok(Math.abs((check.size?.[0] ?? 0) - 50) < 0.2, `${check.size}`);
    const points = [...readFileSync(join(tmp.dir, "print.stl"), "utf8").matchAll(/vertex (\S+) (\S+)/g)].map((m) => [Number(m[1]), Number(m[2])]);
    const bottom = Math.min(...points.map((p) => p[1]));
    const top = Math.max(...points.map((p) => p[1]));
    assert.ok(points.filter((p) => p[1] < bottom + 0.01).every((p) => Math.abs(p[0]) < 0.01), "one point at the bottom, in the middle");
    assert.ok(points.filter((p) => p[1] > top - 0.05).every((p) => Math.abs(p[0]) > 8), "the top is two humps");
    for (const [x, y] of points) assert.ok(points.some((p) => Math.abs(p[0] + x) < 0.02 && Math.abs(p[1] - y) < 0.02), `even at ${x}, ${y}`);
  } finally {
    tmp.cleanup();
  }
});

test("the picture is compared with the listing: a mismatch goes back to the model, and is left out if it stays", { skip }, async () => {
  const run = async (verdicts: string[], look: () => Promise<string>) => {
    const tmp = tempDir();
    const asked: string[] = [];
    const looked: string[] = [];
    const replies = { idea: IDEAS, scad: `\`\`\`scad\n${GOOD}\n\`\`\`` };
    try {
      const pack = await makeDesignPack({
        dir: tmp.dir,
        search: async () => "",
        look: async (path, question) => { assert.ok(existsSync(path)); looked.push(question); return look(); },
        chat: async (m) => { const text = m.at(-1)?.content ?? ""; asked.push(text); return text.includes("What someone sees") ? (verdicts.shift() ?? "") : text.includes("Think of") ? replies.idea : replies.scad; },
      }, BRIEF, []);
      return { asked, looked, designs: pack.designs, listing: readFileSync(join(pack.dir, "1-love-coaster", "listing.md"), "utf8") };
    } finally {
      tmp.cleanup();
    }
  };
  const seen = async () => "A red disc with the word LOVE.";
  const good = await run(['{"match": true, "wrong": ""}'], seen);
  assert.doesNotMatch(good.looked[0], /LOVE|Love|coaster/i, "the first look is not told what to see");
  assert.match(good.asked[2], /A red disc with the word LOVE/);
  assert.match(good.listing, /picture was compared/);
  const mended = await run(['{"match": false, "wrong": "There is no heart."}', '{"match": true, "wrong": ""}'], seen);
  assert.ok(mended.asked.some((a) => a.includes("There is no heart.")));
  assert.equal(mended.designs[0].ok, true);
  await assert.rejects(run(Array(3).fill('{"match": false, "wrong": "There is no heart."}'), seen), /There is no heart/);
  // Without a model that can see, the design is kept and says so.
  const blind = await run([], async () => { throw new Error("not installed"); });
  assert.match(blind.listing, /Nobody has compared the picture/);
});
