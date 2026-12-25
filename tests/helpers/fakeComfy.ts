// A stand-in ComfyUI server for the picture tests. It answers the same routes and shapes as ComfyUI 0.49
// (/system_stats, /object_info, /queue, /prompt, /history, /view, /interrupt, /free). Each call to /queue or
// /history moves the simulated queue on by one step, so a job "renders" over several polls.
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";
import { writeFileSync } from "node:fs";
import { join } from "node:path";

// A 1x1 PNG.
export const PNG_BYTES = Buffer.from("89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da63f8cfc000000301010018dd8db00000000049454e44ae426082", "hex");

export interface FakeJob {
  id: string;
  /** Written by the test for jobs that belong to someone else (the website). */
  owner: "faraday" | "other";
  ticks: number;
  outcome: "success" | "error";
  images: boolean;
  text?: string;
}

export interface FakeComfyOptions {
  checkpoints?: string[];
  /** Polls a job takes to finish once it is running. */
  ticksPerJob?: number;
  /** Jobs already in the queue when the server starts: [[id, "running"|"pending", owner], ...]. */
  initial?: Array<[string, "running" | "pending", "faraday" | "other"]>;
  /** Fail the next job with an error, as ComfyUI does for a bad model. */
  failNext?: boolean;
  omitSamplerChoices?: boolean;
  /** More nodes for /object_info, such as added or online ones. */
  extraNodes?: Record<string, unknown>;
  /** What /system_stats reports. Before 0.3.57 /interrupt ignores prompt_id and stops whatever runs. */
  version?: string;
  /** ComfyUI's own command line, and the folder list of its internal route. */
  argv?: string[];
  customNodes?: string;
  /** Writes a finished preview into this temporary folder, as ComfyUI does. */
  tempDir?: string;
  /** The running job ends and the next one starts just before /interrupt arrives. */
  swapBeforeInterrupt?: boolean;
}

export interface FakeComfy {
  url: string;
  server: Server;
  submitted: Array<{ id: string; workflow: Record<string, unknown>; clientId: string }>;
  log: string[];
  queueState(): { running: string | null; pending: string[] };
  close(): Promise<void>;
}

function objectInfo(checkpoints: string[], omitSamplers: boolean): Record<string, unknown> {
  const samplers = omitSamplers ? ["ddim"] : ["euler", "dpmpp_2m", "ddim"];
  const core: Record<string, object> = {
    CheckpointLoaderSimple: { input: { required: { ckpt_name: [checkpoints, {}] } }, output: ["MODEL", "CLIP", "VAE"] },
    CLIPTextEncode: { input: { required: { text: ["STRING", {}], clip: ["CLIP"] } }, output: ["CONDITIONING"] },
    EmptyLatentImage: { input: { required: { width: ["INT", {}], height: ["INT", {}], batch_size: ["INT", {}] } } },
    KSampler: {
      input: {
        required: {
          seed: ["INT", {}],
          steps: ["INT", {}],
          cfg: ["FLOAT", {}],
          sampler_name: [samplers, {}],
          scheduler: [["normal", "karras", "simple"], {}],
          denoise: ["FLOAT", {}],
        },
      },
    },
    VAEDecode: { input: { required: { samples: ["LATENT"], vae: ["VAE"] } } },
    SaveImage: { input: { required: { filename_prefix: ["STRING", {}], images: ["IMAGE"] } }, output_node: true },
    PreviewImage: { input: { required: { images: ["IMAGE"] } }, output_node: true },
  };
  return Object.fromEntries(Object.entries(core).map(([name, node]) => [name, { ...node, python_module: "nodes" }]));
}

export async function startFakeComfy(options: FakeComfyOptions = {}): Promise<FakeComfy> {
  const checkpoints = options.checkpoints ?? ["sd15-basic.safetensors", "other.safetensors"];
  const ticksPerJob = options.ticksPerJob ?? 2;
  const submitted: FakeComfy["submitted"] = [];
  const log: string[] = [];
  let running: FakeJob | null = null;
  let pending: FakeJob[] = [];
  const history = new Map<string, { outcome: "success" | "error"; images: boolean }>();
  let counter = 0;
  let failNext = options.failNext === true;

  for (const [id, state, owner] of options.initial ?? []) {
    const job: FakeJob = { id, owner, ticks: 0, outcome: "success", images: true };
    if (state === "running") running = job;
    else pending.push(job);
  }

  // One step of the simulated queue. Runs on each queue or history read, like a real ComfyUI that is busy.
  const step = (): void => {
    if (running) {
      running.ticks += 1;
      if (running.ticks >= ticksPerJob) {
        history.set(running.id, { outcome: running.outcome, images: running.images });
        running = null;
      }
    }
    if (!running && pending.length > 0) {
      running = pending.shift() ?? null;
    }
  };

  const json = (res: ServerResponse, status: number, body: unknown): void => {
    res.writeHead(status, { "content-type": "application/json" });
    res.end(JSON.stringify(body));
  };
  const readBody = async (req: IncomingMessage): Promise<string> => {
    const chunks: Buffer[] = [];
    for await (const chunk of req) chunks.push(Buffer.from(chunk));
    return Buffer.concat(chunks).toString("utf8");
  };
  const queueView = (): { queue_running: unknown[][]; queue_pending: unknown[][] } => ({
    queue_running: running ? [[counter, running.id, {}, {}, []]] : [],
    queue_pending: pending.map((job, index) => [counter + index + 1, job.id, {}, {}, []]),
  });

  const server = createServer(async (req, res) => {
    const url = new URL(req.url ?? "/", "http://127.0.0.1");
    const path = url.pathname;
    if (req.method === "GET" && path === "/system_stats") return json(res, 200, { system: { comfyui_version: options.version ?? "0.49.0", argv: options.argv ?? ["main.py"] }, devices: [{ name: "cuda:0" }] });
    if (req.method === "GET" && path === "/internal/folder_paths") return json(res, 200, options.customNodes ? { custom_nodes: [options.customNodes] } : {});
    if (req.method === "GET" && path === "/object_info") return json(res, 200, { ...objectInfo(checkpoints, options.omitSamplerChoices === true), ...options.extraNodes });
    if (req.method === "GET" && path === "/queue") {
      step();
      return json(res, 200, queueView());
    }
    if (req.method === "POST" && path === "/prompt") {
      const body = JSON.parse(await readBody(req)) as { prompt: Record<string, unknown>; client_id: string };
      counter += 1;
      const id = `job-${counter}-${Math.random().toString(16).slice(2, 8)}`;
      submitted.push({ id, workflow: body.prompt, clientId: body.client_id });
      const job: FakeJob = { id, owner: "faraday", ticks: 0, outcome: failNext ? "error" : "success", images: !failNext, text: undefined };
      failNext = false;
      pending.push(job);
      log.push(`submit ${id}`);
      return json(res, 200, { prompt_id: id, number: counter, node_errors: {} });
    }
    if (req.method === "GET" && path.startsWith("/history/")) {
      const id = decodeURIComponent(path.slice("/history/".length));
      const done = history.get(id);
      if (!done) return json(res, 200, {});
      const preview = options.tempDir !== undefined;
      if (preview && done.images) writeFileSync(join(options.tempDir!, `${id}_00001_.png`), PNG_BYTES);
      return json(res, 200, {
        [id]: {
          prompt: {},
          outputs: done.images ? { "7": { images: [{ filename: `${id}_00001_.png`, subfolder: "", type: preview ? "temp" : "output" }] } } : {},
          status: { completed: done.outcome === "success", status_str: done.outcome === "success" ? "success" : "error", messages: [] },
        },
      });
    }
    if (req.method === "GET" && path === "/view") return res.writeHead(200, { "content-type": "image/png" }).end(PNG_BYTES);
    if (req.method === "POST" && path === "/interrupt") {
      // As 0.49: with a prompt_id, only that job, and only while it runs.
      const wanted = (JSON.parse((await readBody(req)) || "{}") as { prompt_id?: string }).prompt_id;
      if (options.swapBeforeInterrupt) running = pending.shift() ?? null;
      const [major = 0, minor = 0, patch = 0] = (options.version ?? "0.49.0").split(".").map(Number);
      const targeted = major > 0 || minor > 3 || (minor === 3 && patch >= 57);
      if (running && !(targeted && wanted && running.id !== wanted)) {
        log.push(`interrupt ${running.id}`);
        history.set(running.id, { outcome: "error", images: false });
        running = null;
      }
      return json(res, 200, {});
    }
    if (req.method === "POST" && path === "/queue") {
      const body = JSON.parse(await readBody(req)) as { delete?: string[] };
      for (const id of body.delete ?? []) {
        if (pending.some((job) => job.id === id)) log.push(`delete ${id}`);
        pending = pending.filter((job) => job.id !== id);
      }
      return json(res, 200, {});
    }
    if (req.method === "POST" && path === "/history") {
      const body = JSON.parse(await readBody(req)) as { delete?: string[] };
      for (const id of body.delete ?? []) {
        log.push(`forget ${id}`);
        history.delete(id);
      }
      return json(res, 200, {});
    }
    if (req.method === "POST" && path === "/free") return json(res, 200, {});
    json(res, 404, { error: "not found" });
  });

  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const port = (server.address() as AddressInfo).port;
  return {
    url: `http://127.0.0.1:${port}`,
    server,
    submitted,
    log,
    queueState: () => ({ running: running?.id ?? null, pending: pending.map((job) => job.id) }),
    close: () => new Promise<void>((resolve) => server.close(() => resolve())),
  };
}
