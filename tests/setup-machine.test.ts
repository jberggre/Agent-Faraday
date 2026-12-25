import test from "node:test";
import assert from "node:assert/strict";
import { createMachineProbe, parseNvidiaSmi, readMachine } from "../packages/kernel/src/setup/machine.ts";

test("parseNvidiaSmi reads one GPU", () => {
  assert.deepEqual(parseNvidiaSmi("NVIDIA GeForce RTX 3090, 24576\n"), { name: "NVIDIA GeForce RTX 3090", vendor: "nvidia", vramMb: 24576 });
});

test("parseNvidiaSmi picks the GPU with the most VRAM and skips junk lines", () => {
  const out = "NVIDIA T400, 2048\nnonsense line\nNVIDIA RTX 4090, 24564\n, 100\nNVIDIA X, [N/A]\n";
  assert.equal(parseNvidiaSmi(out)?.name, "NVIDIA RTX 4090");
  assert.equal(parseNvidiaSmi(out)?.vramMb, 24564);
});

test("parseNvidiaSmi returns null for empty or unusable output", () => {
  assert.equal(parseNvidiaSmi(""), null);
  assert.equal(parseNvidiaSmi("No devices were found"), null);
});

test("readMachine reports no GPU when nvidia-smi is missing", async () => {
  const machine = await readMachine({
    queryGpu: async () => {
      throw new Error("ENOENT");
    },
    totalMemBytes: () => 16 * 1024 * 1024 * 1024,
    diskPath: process.cwd(),
    drmPath: "/nonexistent",
    now: () => 1234,
  });
  assert.equal(machine.gpu, null);
  assert.equal(machine.ramMb, 16384);
  assert.equal(machine.checkedAt, 1234);
  assert.ok(machine.freeDiskMb > 0);
});

test("readMachine reads the GPU from injected output", async () => {
  const machine = await readMachine({ queryGpu: async () => "AMD-free?, 8192\n", totalMemBytes: () => 1024 * 1024 * 1024, diskPath: process.cwd() });
  assert.equal(machine.gpu?.vramMb, 8192);
  assert.equal(machine.ramMb, 1024);
});

test("createMachineProbe caches the result until fresh is requested", async () => {
  let calls = 0;
  let clock = 0;
  const probe = createMachineProbe({
    queryGpu: async () => {
      calls += 1;
      return "";
    },
    diskPath: process.cwd(),
    now: () => clock,
  });
  await probe();
  await probe();
  assert.equal(calls, 1);
  clock = 61_000;
  await probe();
  assert.equal(calls, 2);
  await probe({ fresh: true });
  assert.equal(calls, 3);
});

const GIB = 1024 * 1024 * 1024;
const fsWithFree = (free: Record<string, number>) => async (path: string) => {
  if (!(path in free)) throw Object.assign(new Error("ENOENT"), { code: "ENOENT" });
  return { bavail: free[path]! / 4096, bsize: 4096 };
};

test("free disk is the smaller of the home folder and Ollama's system models folder", async () => {
  const models = "/usr/share/ollama/.ollama/models";
  const machine = await readMachine({
    queryGpu: async () => "",
    totalMemBytes: () => GIB,
    diskPath: "/home/someone",
    ollamaModelsPath: models,
    existsFn: async (path) => path === models,
    statfsFn: fsWithFree({ "/home/someone": 100 * GIB, [models]: 20 * GIB }),
  });
  assert.equal(machine.freeDiskMb, 20 * 1024);
});

test("free disk ignores Ollama's models folder when it does not exist", async () => {
  const machine = await readMachine({
    queryGpu: async () => "",
    totalMemBytes: () => GIB,
    diskPath: "/home/someone",
    ollamaModelsPath: "/usr/share/ollama/.ollama/models",
    existsFn: async () => false,
    statfsFn: fsWithFree({ "/home/someone": 100 * GIB }),
  });
  assert.equal(machine.freeDiskMb, 100 * 1024);
});

test("free disk falls back to the nearest folder that can be measured", async () => {
  const machine = await readMachine({
    queryGpu: async () => "",
    totalMemBytes: () => GIB,
    diskPath: "/srv/models/deep",
    existsFn: async () => false,
    statfsFn: fsWithFree({ "/srv": 7 * GIB }),
  });
  assert.equal(machine.freeDiskMb, 7 * 1024);
});
