// The client, the command line and the MCP server against an API played in this process, the last two as their built
// programs (npm run build first).
import { strict as assert } from "node:assert";
import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer, type IncomingMessage } from "node:http";
import type { AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, beforeEach, test } from "node:test";
import { DecenMindError, TaskClient } from "../src/index.ts";

// The loopback address, as a literal: a lookup of a name is never waited for.
const HOST = ["127", "0", "0", "1"].join(".");
const CLI = join(import.meta.dirname, "..", "dist", "cli.js");
const KEY = `dmk_${"a".repeat(32)}`;
const PNG = Uint8Array.of(0x89, 0x50, 0x4e, 0x47, 13, 10, 26, 10, 1, 2, 3);
const GLB = (() => {
  const b = new Uint8Array(32);
  const d = new DataView(b.buffer);
  d.setUint32(0, 0x46546c67, true);
  d.setUint32(4, 2, true);
  d.setUint32(8, 32, true);
  return b;
})();
const id = (n: number) => `00000000-0000-0000-0000-${String(n).padStart(12, "0")}`;

let base = "";
let dir = "";
const seen: { method: string; path: string; body: any; idem?: string }[] = [];
const idems = new Map<string, string>();
let tasks: Record<string, { polls: number; status: string; error_code?: number }> = {};
/** Answers to the next creates: an HTTP status, or "lost" (taken, its connection then cut). */
let createFates: (number | "lost")[] = [];
let failNext = false;
let accepted: string | null = "t-1";
let halfModel = false;

const read = async (r: IncomingMessage): Promise<Buffer> => {
  const p: Buffer[] = [];
  for await (const c of r) p.push(c as Buffer);
  return Buffer.concat(p);
};
const api = createServer((req, res) => {
  void (async () => {
    const raw = await read(req);
    const u = new URL(req.url!, "http://x");
    const body = req.headers["content-type"] === "application/json" && raw.length ? JSON.parse(raw.toString()) : raw.length;
    seen.push({ method: req.method!, path: u.pathname + u.search, body, idem: req.headers["idempotency-key"] as string | undefined });
    const send = (status: number, b: unknown, h: Record<string, string> = {}) => res.writeHead(status, { "Content-Type": "application/json", ...h }).end(JSON.stringify(b));
    const ok = (data: unknown) => send(200, { code: 0, data });
    const no = (status: number, code: number, h = {}) => send(status, { code, status: "error", message: `refused ${code}`, suggestion: "", request_id: "r" }, h);
    const view = (t: string) => ({ task_id: t, type: "image_to_model", status: tasks[t]!.status, progress: 0, credits_consumed: 286, ...(tasks[t]!.status === "success" ? { output: { model_url: `${base}/dl/${t}`, base_model_url: `${base}/dl/base` } } : {}), ...(tasks[t]!.error_code ? { error_code: tasks[t]!.error_code, error_message: "no" } : {}) });
    if (u.pathname.startsWith("/dl/")) return void res.writeHead(200).end(halfModel ? GLB.subarray(0, 24) : GLB);
    if (req.headers.authorization !== `Bearer ${KEY}`) return no(401, 2);
    if (u.pathname === "/quickstart.md" || u.pathname === "/llms.txt") return void res.writeHead(200).end(`# ${u.pathname}\n`);
    if (u.pathname === "/v3/files") return ok({ file_token: `file_${seen.length}` });
    if (u.pathname === "/v3/account/balance") return ok({ balance: 10, frozen: 0 });
    if (u.pathname === "/v3/account/terms") {
      if (body.version) accepted = body.version;
      return ok({ version: "t-1", url: "https://x.test/terms", accepted: accepted === "t-1", accepted_version: accepted, accepted_at: null });
    }
    if (u.pathname === "/v3/account/usage/history") return ok({ items: [], next_cursor: null });
    if (u.pathname === "/v3/tasks/list") return ok({ tasks: Object.fromEntries(body.task_ids.filter((t: string) => tasks[t]).map((t: string) => [t, view(t)])), missed: null });
    if (/generation|models/.test(u.pathname)) {
      if (body.dry_run) return ok({ dry_run: true, type: "image_to_model", cost: 286, stages: [], free: 10, affordable: false, ignored: [], input_read: false });
      const idem = req.headers["idempotency-key"] as string;
      if (idems.has(idem)) return ok({ task_id: idems.get(idem) });
      const fate = createFates.shift();
      if (typeof fate === "number" && fate) return no(fate, fate === 429 ? 2000 : 1004, fate === 429 ? { "Retry-After": "1" } : {});
      const t = id(Object.keys(tasks).length + 1);
      idems.set(idem, t);
      tasks[t] = { polls: 0, status: "queued", ...(failNext ? { error_code: 3004 } : {}) };
      failNext = false;
      if (fate === "lost") return void res.destroy();
      return ok({ task_id: t });
    }
    const m = /^\/v3\/tasks\/([0-9a-f-]+)(\/cancel)?$/.exec(u.pathname);
    const t = m && tasks[m[1]!];
    if (!t) return no(404, 2001);
    if (m[2]) t.status = "cancelled";
    else if (t.status !== "cancelled" && ++t.polls >= 2) t.status = t.error_code ? "failed" : "success";
    return ok(view(m[1]!));
  })();
});

before(async () => {
  await new Promise<void>((r) => api.listen(0, HOST, r));
  base = `http://${HOST}:${(api.address() as AddressInfo).port}`;
  dir = mkdtempSync(join(tmpdir(), "decenmind-"));
  writeFileSync(join(dir, "a.png"), PNG);
  writeFileSync(join(dir, "secret.txt"), "not an image");
});
after(() => {
  api.close();
  rmSync(dir, { recursive: true, force: true });
});
beforeEach(() => {
  seen.length = 0;
  idems.clear();
  tasks = {};
  createFates = [];
  failNext = halfModel = false;
});

const start = (args: string[], env: Record<string, string> = {}): ChildProcessWithoutNullStreams =>
  spawn(process.execPath, [CLI, ...args, ...(args[0] === "mcp" ? [] : ["--api", `${base}/v3`])], { cwd: dir, env: { ...process.env, HOME: dir, USERPROFILE: dir, DECENMIND_API_KEY: KEY, DECENMIND_API: `${base}/v3`, ...env } });
async function run(args: string[], o: { env?: Record<string, string>; stdin?: string } = {}): Promise<{ code: number; lines: any[]; text: string; err: string }> {
  const p = start(args, o.env);
  let text = "";
  let err = "";
  p.stdout.on("data", (d) => (text += d));
  p.stderr.on("data", (d) => (err += d));
  p.stdin.end(o.stdin ?? "");
  const code = await new Promise<number>((r) => p.on("close", r));
  const lines = text.split("\n").filter((l) => l.startsWith("{")).map((l) => JSON.parse(l));
  return { code, lines, text, err };
}
const creates = () => seen.filter((s) => /generation|models/.test(s.path));

test("the client: one create, waited for, its whole model; a lost create sent again is one task; a 429 is asked again", async () => {
  const c = new TaskClient({ base: `${base}/v3`, key: KEY });
  createFates = [429];
  const t = await c.createFromViews({ front: PNG, left: PNG }, { model_seed: 4 });
  assert.equal(creates().length, 2);
  assert.deepEqual(creates()[1]!.body, { inputs: [{ front: "file_1" }, { left: "file_2" }], model_seed: 4 });
  assert.equal((await c.model(await c.wait(t, { deadlineMs: 10_000, pollMs: 20 }))).length, 32);
  createFates = ["lost"];
  assert.equal(await c.imageToModel("file_x"), id(2));
  assert.equal(creates().length, 4);
  assert.equal(Object.keys(tasks).length, 2);
  assert.ok(creates()[2]!.idem);
  assert.deepEqual(creates()[2], creates()[3]);
  halfModel = true;
  await assert.rejects(c.model(await c.get(t), { deadlineMs: 20_000 }), (e: DecenMindError) => e.code === "E_BADOUTPUT");
  await assert.rejects(c.get(id(99)), (e: DecenMindError) => e.code === "E_API2001" && e.status === 404);
  await c.usageHistory({ start_time: "2026-11-01T00:00:00Z", page_size: 5 });
  assert.equal(seen.at(-1)!.path, "/v3/account/usage/history?start_time=2026-11-01T00%3A00%3A00Z&page_size=5");
});

test("command line: make, its file whole and never over another; dry run; a failed task; usage faults", async () => {
  const r = await run(["make", "a.png", "--out", "m.glb", "--no-texture", "--model-seed", "5"]);
  assert.equal(r.code, 0, r.text + r.err);
  assert.deepEqual(new Uint8Array(readFileSync(join(dir, "m.glb"))), GLB);
  assert.deepEqual(creates()[0]!.body, { input: "file_1", texture: false, model_seed: 5 });
  seen.length = 0;
  const again = await run(["make", "a.png", "--out", "m.glb"]);
  assert.deepEqual([again.code, again.lines[0].error, seen.length], [1, "E_INVALID", 0]);
  const dry = await run(["make", "a.png", "--dry-run"]);
  assert.deepEqual([dry.code, dry.lines[0].cost], [0, 286]);
  assert.deepEqual(seen.map((s) => s.path), ["/v3/generation/image-to-model"]);
  seen.length = 0;
  for (const bad of ["secret.txt", "none.png", "."]) assert.equal((await run(["make", bad])).lines[0].error, "E_INVALID", bad);
  assert.equal(seen.length, 0);
  failNext = true;
  const f = await run(["make", "a.png", "--out", "n.glb"]);
  assert.deepEqual([f.code, f.lines[0].error, existsSync(join(dir, "n.glb"))], [3, "E_TASK3004", false]);
  assert.equal((await run(["make", "a.png", "--no-wait"])).lines[0].task_id, id(3));
  assert.equal((await run(["cancel", id(3)])).lines[0].cancelled, true);
  assert.equal((await run(["download", id(1), "--out", "b.glb", "--base"])).lines[0].bytes, 32);
  for (const u of [["nothing"], ["make"], ["make", "a.png", "--wrong"], ["make", "a.png", "--model-seed", "x"], []]) assert.equal((await run(u)).code, 2, u.join(" "));
  assert.equal((await run(["balance"], { env: { DECENMIND_API_KEY: "wrong" } })).lines[0].error, "E_INVALID");
  assert.equal((await run(["docs", "--llm"])).text, "# /llms.txt\n");
  const d = await run(["doctor"]);
  assert.deepEqual([d.code, d.lines[0].ok, d.lines[0].balance], [0, true, { balance: 10, frozen: 0 }]);
  assert.ok(!d.text.includes(KEY));
  accepted = null;
  const not = await run(["doctor"]);
  assert.deepEqual([not.code, not.lines[0].ok], [1, false]);
  assert.match(not.lines[0].problem, /decenmind terms accept t-1/);
  assert.equal((await run(["terms", "accept", "t-1"])).lines[0].accepted, true);
  assert.equal((await run(["terms"])).lines[0].accepted, true);
});

test("command line: the key kept from standard input, shown nowhere", async () => {
  const none = await run(["balance"], { env: { DECENMIND_API_KEY: "" } });
  assert.match(none.lines[0].message, /no API key/);
  assert.equal((await run(["key", "set"], { stdin: "hello\n" })).lines[0].error, "E_INVALID");
  const s = await run(["key", "set"], { stdin: `${KEY}\n` });
  assert.equal(s.code, 0, s.text + s.err);
  assert.ok(!(s.text + s.err).includes(KEY));
  assert.equal((await run(["balance"], { env: { DECENMIND_API_KEY: "" } })).lines[0].balance, 10);
  assert.equal((await run(["key", "remove"])).code, 0);
  assert.equal((await run(["balance"], { env: { DECENMIND_API_KEY: "" } })).code, 1);
});

test("command line: a batch goes on where it stopped, makes nothing twice, and loses no answer", async () => {
  const item = (name: string) => ({ name, front: "a.png" });
  writeFileSync(join(dir, "batch.json"), JSON.stringify([item("one"), item("two"), item("three")]));
  createFates = [0, "lost", 400];
  const a = await run(["batch", "batch.json", "--dir", "out", "--parallel", "1"]);
  // one: made; two: its answer lost, sent again with its key; three: refused.
  assert.equal(a.code, 3, a.text + a.err);
  assert.deepEqual(a.lines.at(-1), { items: 3, done: 2, failed: 1, late: 0 });
  assert.deepEqual([creates().length, Object.keys(tasks).length], [4, 2]);
  // Stopped after its create was sent and before its answer: the same request goes out again.
  const state = JSON.parse(readFileSync(join(dir, "out", "batch-state.json"), "utf8"));
  const idem = state.one.asked.idem;
  delete state.one.task;
  delete state.one.done;
  writeFileSync(join(dir, "out", "batch-state.json"), JSON.stringify(state));
  const b = await run(["batch", "batch.json", "--dir", "out", "--parallel", "1"]);
  assert.equal(creates()[4]!.idem, idem);
  assert.equal(Object.keys(tasks).length, 3);
  assert.deepEqual(b.lines.map((l) => l.error ?? (l.before ? "before" : "made")), ["made", "before", "made", "made"]);
  assert.deepEqual(["one", "two", "three"].map((n) => existsSync(join(dir, "out", `${n}.glb`))), [true, true, true]);
  writeFileSync(join(dir, "bad.json"), JSON.stringify([{ name: "../x", front: "a.png" }]));
  assert.equal((await run(["batch", "bad.json", "--dir", "out"])).code, 2);
});

/** A client of the MCP server: newline-delimited JSON-RPC. */
function mcp(env: Record<string, string> = {}) {
  const p = start(["mcp"], env);
  const waiting = new Map<number, (m: any) => void>();
  let buf = "";
  p.stdout.on("data", (d) => {
    buf += d;
    for (let i = buf.indexOf("\n"); i >= 0; i = buf.indexOf("\n")) {
      const m = JSON.parse(buf.slice(0, i)); // anything else on standard output is a fault
      buf = buf.slice(i + 1);
      waiting.get(m.id)?.(m);
    }
  });
  let n = 0;
  const ask = (method: string, params: unknown) =>
    new Promise<any>((resolve, reject) => {
      const i = ++n;
      const timer = setTimeout(() => reject(new Error(`${method}: no answer`)), 15_000);
      waiting.set(i, (m) => (clearTimeout(timer), resolve(m)));
      p.stdin.write(JSON.stringify({ jsonrpc: "2.0", id: i, method, params }) + "\n");
    });
  return { p, ask, note: (method: string) => p.stdin.write(JSON.stringify({ jsonrpc: "2.0", method }) + "\n"), closed: new Promise<number>((r) => p.on("close", r)) };
}
const TOOLS = ["balance", "cancel_task", "download_model", "estimate_cost", "get_task", "image_to_model", "list_tasks", "multiview_to_model", "texture_model", "upload_file", "usage_history", "wait_task"];

test("MCP, opened with initialize: the tools, a model made and kept, faults told; it ends with its input", async () => {
  const c = mcp();
  const hello = await c.ask("initialize", { protocolVersion: "2025-11-25", capabilities: {}, clientInfo: { name: "t", version: "1" } });
  assert.equal(hello.result.serverInfo.name, "decenmind");
  c.note("notifications/initialized");
  const list = (await c.ask("tools/list", {})).result.tools;
  assert.deepEqual(list.map((t: any) => t.name).sort(), TOOLS);
  for (const t of list) assert.equal(t.inputSchema.type, "object", t.name);
  const call = async (name: string, args: unknown) => {
    const r = (await c.ask("tools/call", { name, arguments: args })).result;
    return { bad: r.isError === true, v: r.content[0].text.startsWith("{") ? JSON.parse(r.content[0].text) : r.content[0].text };
  };
  assert.deepEqual((await call("balance", {})).v, { balance: 10, frozen: 0 });
  const png = join(dir, "a.png");
  assert.equal((await call("estimate_cost", { type: "image_to_model", front: png })).v.cost, 286);
  assert.equal(seen.filter((s) => s.path === "/v3/files").length, 0);
  const t = (await call("image_to_model", { image: png, texture: false })).v.task_id;
  assert.equal(t, id(1));
  assert.deepEqual((await call("wait_task", { task_id: t, seconds: 1 })).v.ended, false);
  assert.equal((await call("wait_task", { task_id: t, seconds: 10 })).v.status, "success");
  const path = join(dir, "mcp.glb");
  assert.deepEqual((await call("download_model", { task_id: t, path })).v, { path, bytes: 32 });
  const over = await call("download_model", { task_id: t, path });
  assert.deepEqual([over.bad, over.v.error], [true, "E_INVALID"]);
  assert.equal((await call("download_model", { task_id: t, path, overwrite: true })).bad, false);
  const before = seen.length;
  assert.equal((await call("upload_file", { path: join(dir, "secret.txt") })).v.error, "E_INVALID");
  assert.equal((await call("download_model", { task_id: t, path: join(dir, "x.txt") })).v.error, "E_INVALID");
  assert.equal(seen.length, before);
  assert.equal((await call("get_task", { task_id: id(77) })).v.error, "E_API2001");
  assert.equal((await call("get_task", { task_id: "../account/balance" })).bad, true);
  assert.deepEqual(Object.keys((await call("list_tasks", { task_ids: [t] })).v.tasks), [t]);
  assert.equal((await call("multiview_to_model", { front: png, left: "https://x.test/l.png" })).v.task_id, id(2));
  assert.deepEqual(seen.at(-1)!.body, { inputs: [{ front: `file_${seen.length - 1}` }, { left: "https://x.test/l.png" }] });
  assert.equal((await call("cancel_task", { task_id: id(2) })).v.cancelled, true);
  c.p.stdin.end();
  assert.equal(await c.closed, 0);
});

test("MCP, 2026-07-28: each request names its revision; the tools are listed without a key", async () => {
  const c = mcp({ DECENMIND_API_KEY: "" });
  const _meta = { "io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientInfo": { name: "t", version: "1" }, "io.modelcontextprotocol/clientCapabilities": {} };
  const d = await c.ask("server/discover", { _meta });
  assert.ok(JSON.stringify(d.result).includes("2026-07-28"), JSON.stringify(d));
  assert.deepEqual((await c.ask("tools/list", { _meta })).result.tools.map((t: any) => t.name).sort(), TOOLS);
  const r = (await c.ask("tools/call", { _meta, name: "balance", arguments: {} })).result;
  assert.equal(r.isError, true);
  assert.match(r.content[0].text, /no API key/);
  c.p.stdin.end();
  assert.equal(await c.closed, 0);
});
