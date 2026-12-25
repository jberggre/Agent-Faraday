// make_picture in a real chat with a stand-in model: offered only when set up, and the list never changes within a run.
import assert from "node:assert/strict";
import { test } from "node:test";
import { DEFAULT_PICTURE_SETTINGS, writePictureSettings } from "../packages/kernel/src/pictureComfy.ts";
import { startFakeComfy } from "./helpers/fakeComfy.ts";
import { scriptedRun, type Reply, type Sent } from "./helpers/scriptedRun.ts";

const names = (sent: Sent): string[] => (sent.tools ?? []).map((tool) => (tool as { function: { name: string } }).function.name);
const draw: Reply = { calls: [{ name: "make_picture", arguments: { prompt: "a red bicycle" } }] };

for (const mode of ["build", "ask"] as const) {
  test(`${mode}: a chat makes a picture once pictures are set up, with one tool list for the whole run`, async (t) => {
    const comfy = await startFakeComfy();
    t.after(() => comfy.close());
    const chat = await scriptedRun(t);
    const configDir = chat.service.config.configDir;
    writePictureSettings(configDir, { ...DEFAULT_PICTURE_SETTINGS, enabled: true, confirmed: true, url: comfy.url });
    let turn = 0;
    const out = await chat.run(
      () => {
        turn += 1;
        if (turn === 1) return draw;
        // Switching it off in the middle of a run must not change what the model is shown.
        writePictureSettings(configDir, { ...DEFAULT_PICTURE_SETTINGS });
        return { text: "Here is your picture." };
      },
      { mode, access: "auto" },
    );
    assert.equal(comfy.submitted.length, 1, out.answers.join(" | "));
    assert.ok(out.events.some((event) => event.type === "artifact.created"), "the picture is shown in the chat");
    assert.ok(out.requests.length >= 2);
    assert.ok(names(out.requests[0]!).includes("make_picture"));
    for (const sent of out.requests) assert.deepEqual(sent.tools, out.requests[0]!.tools);
  });
}

test("until pictures are set up the model is not offered the tool, and neither is a review", async (t) => {
  const chat = await scriptedRun(t);
  const off = await chat.run([{ text: "Hello." }], { mode: "build" });
  assert.ok(!names(off.requests[0]!).includes("make_picture"));
  writePictureSettings(chat.service.config.configDir, { ...DEFAULT_PICTURE_SETTINGS, enabled: true, confirmed: true });
  const review = await chat.run([{ text: "Looks fine." }], { mode: "review" });
  assert.ok(!names(review.requests[0]!).includes("make_picture"));
});
