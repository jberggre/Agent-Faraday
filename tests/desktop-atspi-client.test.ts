import test from "node:test";
import assert from "node:assert/strict";
import {
  createAtspiClient,
  parseTree,
  parseWindows,
  MAX_NODES,
  TEXT_CAP,
  NAME_CAP,
  type AtspiClientOptions,
  type HelperRun,
} from "../packages/kernel/src/desktop/atspiClient.ts";

type Call = { argv: string[]; env: Record<string, string>; stdin: string };

function fakeRun(stdout: string, code = 0) {
  const calls: Call[] = [];
  const run: HelperRun = async (argv, env, stdin) => {
    calls.push({ argv, env, stdin });
    return { code, stdout };
  };
  return { run, calls };
}

const OPTIONS = {
  helperPath: "/opt/faraday/atspi.py",
  python: "/usr/bin/python3",
  display: ":99",
  xauthority: "/var/tmp/faraday/Xauthority",
  home: "/var/tmp/faraday/home",
  path: "/usr/bin:/bin",
  driverPid: 4242,
};

function clientWith(run: HelperRun): ReturnType<typeof createAtspiClient> {
  const options: AtspiClientOptions = { ...OPTIONS, run };
  return createAtspiClient(options);
}

const PRIVATE_BUS = "unix:path=/run/faraday-test/private-bus";

function nodeLines(count: number, text = "x"): string {
  const nodes = Array.from({ length: count }, (_, i) => ({ role: "push button", name: `n${i}`, text, id: `0.${i}` }));
  return JSON.stringify({ ok: true, nodes });
}

test("malformed lines are skipped and the valid reply is used", () => {
  const stdout = [
    "not json at all",
    "[1, 2, 3]",
    '{"ok": true, "windows": [{"id": "0.1", "title": "Faraday Fixture", "app": "fixture"}]',
    JSON.stringify({ ok: true, windows: [{ id: "0.1", title: "Faraday Fixture", app: "fixture" }, 7, null] }),
  ].join("\n");
  assert.deepEqual(parseWindows(stdout), [{ id: "0.1", title: "Faraday Fixture", app: "fixture" }]);
});

test("a reply with ok:false throws the helper's error", () => {
  const stdout = JSON.stringify({ ok: false, error: "DISPLAY :1 is the owner's real desktop and is refused" });
  assert.throws(() => parseWindows(stdout, 2), /refused: DISPLAY :1/);
});

test("no reply at all throws and names the exit code", () => {
  assert.throws(() => parseWindows("garbage\n", 3), /gave no reply \(exit code 3\)/);
});

test("parseTree keeps at most maxNodes nodes even when the helper sends more", () => {
  const nodes = parseTree(nodeLines(10), 3);
  assert.equal(nodes.length, 3);
  assert.deepEqual(nodes.map((n) => n.name), ["n0", "n1", "n2"]);
});

test("every node text and name is capped to its limit", () => {
  const long = "y".repeat(5000);
  const [node] = parseTree(JSON.stringify({ ok: true, nodes: [{ role: "r".repeat(900), name: long, text: long, id: "0" }] }), 5);
  assert.equal(node.name.length, NAME_CAP);
  assert.equal(node.text.length, TEXT_CAP);
  assert.equal(node.role.length, 64);
});

test("readTree sends the clamped maxNodes and truncates the reply", async () => {
  const { run, calls } = fakeRun(nodeLines(20));
  const nodes = await clientWith(run).readTree(PRIVATE_BUS, "0.1", 4);
  assert.equal(nodes.length, 4);
  const sent = JSON.parse(calls[0].stdin.trim()) as { cmd: string; window: string; max_nodes: number };
  assert.deepEqual(sent, { cmd: "read_tree", window: "0.1", max_nodes: 4 });
});

test("readTree clamps a huge maxNodes to the ceiling", async () => {
  const { run, calls } = fakeRun(nodeLines(1));
  await clientWith(run).readTree(PRIVATE_BUS, "0.1", 1_000_000);
  const sent = JSON.parse(calls[0].stdin.trim()) as { max_nodes: number };
  assert.equal(sent.max_nodes, MAX_NODES);
});

test("readTree refuses a maxNodes that is not a positive integer, without spawning", async () => {
  for (const bad of [0, -1, 2.5, Number.NaN]) {
    const { run, calls } = fakeRun(nodeLines(1));
    await assert.rejects(clientWith(run).readTree(PRIVATE_BUS, "0.1", bad), RangeError);
    assert.equal(calls.length, 0);
  }
});

test("the owner's display or bus is refused before any process starts", async () => {
  const cases: Array<{ display: string; bus: string; why: RegExp }> = [
    { display: ":1", bus: PRIVATE_BUS, why: /DISPLAY :1/ },
    { display: ":1.0", bus: PRIVATE_BUS, why: /DISPLAY :1/ },
    { display: "1", bus: PRIVATE_BUS, why: /DISPLAY must look like/ },
    { display: ":99", bus: "unix:path=/run/user/1000/bus", why: /\/run\/user\// },
    { display: ":99", bus: "", why: /bus address is required/ },
  ];
  for (const c of cases) {
    const { run, calls } = fakeRun(nodeLines(1));
    const client = createAtspiClient({ ...OPTIONS, display: c.display, run });
    await assert.rejects(client.listWindows(c.bus), c.why);
    assert.equal(calls.length, 0, `spawned for display ${c.display} bus ${c.bus}`);
  }
});

test("the helper environment is built from scratch: exactly six keys, no inherited variable", async () => {
  process.env.FARADAY_TEST_CANARY = "must-not-leak";
  process.env.DBUS_SESSION_BUS_ADDRESS = "unix:path=/run/user/1000/bus";
  try {
    const { run, calls } = fakeRun(JSON.stringify({ ok: true, windows: [] }));
    await clientWith(run).listWindows(PRIVATE_BUS);
    const env = calls[0].env;
    assert.deepEqual(Object.keys(env).sort(), [
      "AT_SPI_BUS_ADDRESS",
      "DBUS_SESSION_BUS_ADDRESS",
      "DISPLAY",
      "HOME",
      "PATH",
      "XAUTHORITY",
    ]);
    assert.equal(env.DBUS_SESSION_BUS_ADDRESS, PRIVATE_BUS);
    assert.equal(env.AT_SPI_BUS_ADDRESS, PRIVATE_BUS);
    assert.equal(Object.values(env).includes("must-not-leak"), false);
  } finally {
    delete process.env.FARADAY_TEST_CANARY;
    delete process.env.DBUS_SESSION_BUS_ADDRESS;
  }
});

test("the helper runs with system Python in isolated mode and the driver pid argument", async () => {
  const { run, calls } = fakeRun(JSON.stringify({ ok: true, windows: [] }));
  await clientWith(run).listWindows(PRIVATE_BUS);
  assert.deepEqual(calls[0].argv, ["/usr/bin/python3", "-I", "/opt/faraday/atspi.py", "--driver-pid", "4242"]);
});
