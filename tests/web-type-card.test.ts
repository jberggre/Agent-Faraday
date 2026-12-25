// The card for typing on a website says what will happen to Enter, and nothing it will not do.
import test from "node:test";
import assert from "node:assert/strict";
import { judgeType } from "../packages/kernel/src/webBrowser/rules.ts";

const box = {
  kind: "box", label: "Your name", value: "", href: "", checked: false, secret: false, submits: false, file: false, search: false,
  form: { method: "post", action: "http://other.test/order", fields: [], more: 0 },
};
const card = (submit: boolean, kind = "box") => judgeType({ ...box, kind }, "http://shop.test/", "Sam", submit).card;

test("typing without sending says Enter is not pressed", () => {
  assert.match(card(false), /Type into “Your name”\. Enter is not pressed:\n  Sam/);
  assert.doesNotMatch(card(false), /and press Enter|Goes to another site/);
});

test("typing and sending says Enter is pressed and where it goes", () => {
  assert.match(card(true), /Type into “Your name” and press Enter:\n  Sam/);
  assert.match(card(true), /Goes to another site: other\.test/);
});

test("a list is picked from, and Enter is never pressed there", () => {
  assert.match(card(false, "list"), /Pick from the list “Your name”\. Enter is not pressed:\n  Sam/);
  const sending = card(true, "list");
  assert.match(sending, /Enter is not pressed/);
  assert.match(sending, /the page may send the form when the choice changes/);
  assert.match(sending, /Goes to another site: other\.test/);
});
