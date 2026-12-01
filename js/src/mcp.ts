// The MCP server of the 3D task API, on standard input and output: one tool for each thing the API does, none for
// what it does not. Images are read and models written on this machine; a tool never writes over a file unless told to.
import { McpServer } from "@modelcontextprotocol/server";
import { serveStdio } from "@modelcontextprotocol/server/stdio";
import * as z from "zod";
import { DecenMindError, ROUTES, TaskClient, type ViewName } from "./index.ts";
import { apiKey, modelPath, readImage, saveModel } from "./files.ts";

const VIEWS = ["front", "left", "back", "right"] as const;
const IMAGE = "a PNG or JPEG file on this machine (absolute path), a file_token, or an https URL";
const seed = z.number().int().min(0).max(2 ** 31 - 1);
const taskId = z.string().regex(/^[0-9a-f-]{36}$/).describe("a task_id");
const made = {
  texture: z.boolean().optional().describe("false: the shape alone, not painted"),
  model_seed: seed.optional(),
  texture_seed: seed.optional(),
};
const views = { front: z.string().describe(IMAGE), left: z.string().optional(), back: z.string().optional(), right: z.string().optional() };
const READ = { readOnlyHint: true, openWorldHint: true };
const SPENDS = { readOnlyHint: false, destructiveHint: false, idempotentHint: false, openWorldHint: true };

export function server(api: () => TaskClient, version: string): McpServer {
  const s = new McpServer(
    { name: "decenmind", version },
    { instructions: "3D models from images. A create tool answers a task_id at once and spends credits when the task succeeds: estimate_cost first when cost matters. Then wait_task until `ended` is true (it answers within a minute; call it again), then download_model. A task can take many minutes. A task that failed cost nothing." },
  );
  // Every answer is the API's own object; a failure is an error result with its code, never a made-up value.
  const run = async (f: () => Promise<unknown>) => {
    try {
      return { content: [{ type: "text" as const, text: JSON.stringify(await f()) }] };
    } catch (e) {
      const d = e instanceof DecenMindError ? { error: e.code, message: e.message, retryable: e.retryable, ...(e.job ? { task_id: e.job } : {}) } : { error: "E_INTERNAL", message: String((e as Error)?.message ?? e), retryable: false };
      return { content: [{ type: "text" as const, text: JSON.stringify(d) }], isError: true };
    }
  };
  const isLocal = (v: string) => !/^(https:\/\/|file_)/.test(v);
  const token = async (v: string) => (isLocal(v) ? api().upload(readImage(v), "image") : v);

  s.registerTool("estimate_cost", {
    title: "Estimate the cost of a task",
    description: "What a task would cost in credits, stage by stage, and whether the key can afford it. Nothing is made or spent, and a local image is checked but not sent.",
    inputSchema: z.object({ type: z.enum(["image_to_model", "multiview_to_model", "texture_model"]), ...views, front: z.string().optional().describe(IMAGE), task_id: taskId.optional().describe("texture_model: the task whose shape to paint"), ...made }),
    annotations: READ,
  }, async (a) => run(async () => {
    const { type, front, left, back, right, task_id, ...o } = a;
    const at = (v: string, name: string) => (isLocal(v) ? (readImage(v), `https://decenmind.ai/${name}.png`) : v);
    const given = { front, left, back, right };
    const body: Record<string, unknown> =
      type === "texture_model" ? { input: task_id } : type === "image_to_model" ? { input: front === undefined ? undefined : at(front, "front") } : { inputs: VIEWS.filter((v) => given[v]).map((v) => ({ [v]: at(given[v]!, v) })) };
    return api().estimate(ROUTES[type], { ...body, ...o });
  }));

  s.registerTool("image_to_model", {
    title: "Make a 3D model of one image",
    description: "Starts a task that makes a textured 3D model (GLB) of the object in one image. Answers its task_id.",
    inputSchema: z.object({ image: z.string().describe(IMAGE), ...made }),
    annotations: SPENDS,
  }, async ({ image, ...o }) => run(async () => ({ task_id: await api().imageToModel(await token(image), o) })));

  s.registerTool("multiview_to_model", {
    title: "Make a 3D model of two or three views",
    description: "Starts a task that makes a 3D model (GLB) of one object seen from the front and up to two more sides. Answers its task_id.",
    inputSchema: z.object({ ...views, ...made }),
    annotations: SPENDS,
  }, async ({ front, left, back, right, ...o }) => run(async () => {
    const given = { front, left, back, right };
    const t: Partial<Record<ViewName, string>> = {};
    for (const v of VIEWS) if (given[v] !== undefined) t[v] = await token(given[v]!);
    return { task_id: await api().multiviewToModel(t, o) };
  }));

  s.registerTool("texture_model", {
    title: "Paint the shape of a finished task",
    description: "Starts a task that paints the shape an image_to_model or multiview_to_model task of this key made. Answers its task_id.",
    inputSchema: z.object({ task_id: taskId, texture_seed: seed.optional() }),
    annotations: SPENDS,
  }, async ({ task_id, ...o }) => run(async () => ({ task_id: await api().textureModel(task_id, o) })));

  s.registerTool("upload_file", {
    title: "Upload an image",
    description: "Uploads a PNG or JPEG file of this machine (at most 8 MB) and answers its file_token, kept seven days. The create tools upload local files by themselves.",
    inputSchema: z.object({ path: z.string() }),
    annotations: { ...SPENDS, title: "Upload an image" },
  }, async ({ path }) => run(async () => ({ file_token: await api().upload(readImage(path), "image") })));

  s.registerTool("get_task", { title: "Read a task", description: "A task's status, progress, output links, and its error when it failed.", inputSchema: z.object({ task_id: taskId }), annotations: READ }, async ({ task_id }) => run(() => api().get(task_id)));

  s.registerTool("list_tasks", {
    title: "Read many tasks",
    description: "Up to 100 tasks in one read, by their ids, and the ids this key has no task of.",
    inputSchema: z.object({ task_ids: z.array(taskId).min(1).max(100) }),
    annotations: READ,
  }, async ({ task_ids }) => run(() => api().list(task_ids)));

  s.registerTool("wait_task", {
    title: "Wait for a task",
    description: "Waits for a task to end, at most `seconds` (default 45), and answers the task with `ended`. When `ended` is false, call it again: the task goes on.",
    inputSchema: z.object({ task_id: taskId, seconds: z.number().int().min(1).max(300).optional() }),
    annotations: READ,
  }, async ({ task_id, seconds }, ctx) => run(async () => {
    const end = Date.now() + (seconds ?? 45) * 1000;
    for (;;) {
      const t = await api().get(task_id, Math.max(5_000, end - Date.now()));
      const ended = ["success", "failed", "cancelled"].includes(t.status);
      if (ended || Date.now() + 1_000 >= end || ctx?.mcpReq?.signal?.aborted) return { ended, ...t };
      await new Promise((r) => setTimeout(r, Math.min(3_000, end - Date.now())));
    }
  }));

  s.registerTool("cancel_task", {
    title: "Cancel a task",
    description: "Stops a task. One that a node already runs may not be taken back: the answer then says so, it goes on, and it is charged when it succeeds.",
    inputSchema: z.object({ task_id: taskId }),
    annotations: { readOnlyHint: false, destructiveHint: true, idempotentHint: true, openWorldHint: true },
  }, async ({ task_id }) => run(async () => ({ task_id, cancelled: await api().cancel(task_id) })));

  s.registerTool("download_model", {
    title: "Download a model",
    description: "Writes a succeeded task's model to a .glb file on this machine, checked to be whole. An existing file is kept unless `overwrite` is true.",
    inputSchema: z.object({ task_id: taskId, path: z.string().describe("absolute path, ending in .glb"), which: z.enum(["model", "base"]).optional().describe("base: the shape before its paint"), overwrite: z.boolean().optional() }),
    annotations: { readOnlyHint: false, destructiveHint: true, idempotentHint: true, openWorldHint: true },
  }, async ({ task_id, path, which, overwrite }) => run(async () => {
    modelPath(path, overwrite === true);
    const b = await api().model(await api().get(task_id), { which });
    return { path: saveModel(path, b, overwrite === true), bytes: b.length };
  }));

  s.registerTool("balance", { title: "Read the balance", description: "The key's credits: free, and held by tasks that run.", inputSchema: z.object({}), annotations: READ }, async () => run(() => api().balance()));

  s.registerTool("usage_history", {
    title: "Read what was charged",
    description: "The charges of a window of at most 31 days (default: the last 31), newest first. Pass next_cursor back as cursor for the next page.",
    inputSchema: z.object({ start_time: z.string().optional().describe("RFC 3339"), end_time: z.string().optional().describe("RFC 3339"), page_size: z.number().int().min(1).max(100).optional(), cursor: z.string().optional() }),
    annotations: READ,
  }, async (o) => run(() => api().usageHistory(o)));
  return s;
}

/** Serve until standard input ends. The key is read when a tool is first used, so that a client can list the tools without one. */
export function serve(o: { base: string; version: string }): void {
  let api: TaskClient | null = null;
  const get = () => (api ??= new TaskClient({ base: o.base, key: apiKey().key }));
  serveStdio(() => server(get, o.version), { onerror: (e) => process.stderr.write(`mcp: ${e.message}\n`) });
}
