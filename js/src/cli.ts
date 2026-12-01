#!/usr/bin/env node
// decenmind: the command line of the 3D task API.
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";
import { API_BASE, DecenMindError, ROUTES, SDK_CODES, TaskClient, type Task, type TaskOptions, type ViewName, newId } from "./index.ts";
import { apiKey, KEY_FILE, modelPath, readImage, removeKey, saveKey, saveModel } from "./files.ts";

const HELP = `decenmind: 3D models from images. Every command prints JSON and ends by its deadline.

  decenmind key set                       keep an API key (read from standard input), readable by you only
  decenmind key path | remove
  decenmind doctor                        check the key, the API and this machine, without making anything
  decenmind terms                         the terms; read them, then once: decenmind terms accept <version>
  decenmind balance
  decenmind usage [--from T] [--to T] [--cursor C] [--page-size N]

  decenmind make <front> [--left I] [--back I] [--right I] [--out m.glb]
        [--no-texture] [--model-seed N] [--texture-seed N] [--dry-run] [--no-wait]
  decenmind texture <task> [--texture-seed N] [--out m.glb] [--dry-run] [--no-wait]
        images are PNG or JPEG files, file_tokens or https URLs; without --out the model is not downloaded
  decenmind upload <image>                a file_token, to use in make
  decenmind task <id>
  decenmind tasks <id> ...
  decenmind wait <id> [--out m.glb]
  decenmind cancel <id>
  decenmind download <id> --out m.glb [--base]
  decenmind batch <manifest.json> --dir <folder> [--parallel N]
        manifest: [{ "name", "front", "left"?, "back"?, "right"?, "texture"?, "model_seed"?, "texture_seed"? }]
        run it again to go on: nothing that was made is made twice

  decenmind docs [--llm]                  the quick start (needs the key); --llm: the same for a language model
  decenmind mcp                           an MCP server on standard input and output

Options of every command: --api <base>, --deadline <seconds>, --overwrite, --follow (waits: each change on a line).
Exit codes: 0 done, 2 usage, 3 the task failed, 4 a deadline passed (the task goes on), 1 anything else.`;

class Usage extends Error {}
const out = (v: unknown) => process.stdout.write(JSON.stringify(v) + "\n");
const VIEWS = ["front", "left", "back", "right"] as const;

async function main(argv: string[]): Promise<number> {
  let parsed;
  try {
    parsed = parseArgs({
      args: argv,
      allowPositionals: true,
      options: {
        ...Object.fromEntries(["api", "deadline", "out", "left", "back", "right", "model-seed", "texture-seed", "from", "to", "cursor", "page-size", "dir", "parallel"].map((k) => [k, { type: "string" as const }])),
        ...Object.fromEntries(["no-texture", "dry-run", "no-wait", "overwrite", "follow", "base", "llm", "help", "version"].map((k) => [k, { type: "boolean" as const }])),
      },
    });
  } catch (e) {
    throw new Usage((e as Error).message);
  }
  const pos = parsed.positionals;
  const flag = parsed.values as Record<string, string | boolean | undefined>;
  const str = (k: string) => flag[k] as string | undefined;
  const int = (k: string): number | undefined => {
    const v = str(k);
    if (v !== undefined && !/^\d+$/.test(v)) throw new Usage(`--${k} is a whole number`);
    return v === undefined ? undefined : Number(v);
  };
  const cmd = pos[0];
  const arg = (what: string): string => pos[1] ?? (() => { throw new Usage(`decenmind ${cmd} <${what}>`); })();
  if (flag.help || cmd === undefined || cmd === "help") {
    process.stdout.write(HELP + "\n");
    return cmd === undefined && !flag.help ? 2 : 0;
  }
  if (flag.version) {
    out({ version: version() });
    return 0;
  }
  const base = str("api") ?? process.env.DECENMIND_API ?? API_BASE;
  if (!/^https:\/\//.test(base) && !/^http:\/\/(localhost|127\.\d+\.\d+\.\d+)[:/]/.test(base)) throw new Usage("--api is an https URL");
  const deadlineS = int("deadline");
  const ms = (d: number) => (deadlineS === undefined ? d : deadlineS * 1000);
  const overwrite = flag.overwrite === true;

  if (cmd === "key") {
    if (pos[1] === "set") {
      if (process.stdin.isTTY) process.stderr.write("Paste the API key, then Enter and end of input (Ctrl-D, on Windows Ctrl-Z and Enter):\n");
      saveKey(readFileSync(0, "utf8"));
      out({ key: "kept", file: KEY_FILE });
    } else if (pos[1] === "path") out({ file: KEY_FILE, exists: existsSync(KEY_FILE) });
    else if (pos[1] === "remove") {
      removeKey();
      out({ key: "removed", file: KEY_FILE });
    } else throw new Usage("decenmind key set | path | remove");
    return 0;
  }
  if (cmd === "docs") {
    const r = await fetch(new URL(flag.llm ? "/llms.txt" : "/quickstart.md", base), { headers: { Authorization: `Bearer ${apiKey().key}` }, signal: AbortSignal.timeout(ms(20_000)) });
    if (!r.ok) throw new DecenMindError(SDK_CODES.NETWORK, `the documents answered ${r.status}`);
    process.stdout.write(await r.text());
    return 0;
  }
  if (cmd === "mcp") {
    const { serve } = await import("./mcp.ts");
    serve({ base, version: version() });
    return -1; // it ends with its input
  }
  if (cmd === "doctor") return doctor(base, ms(20_000));

  const api = new TaskClient({ base, key: apiKey().key });
  const follow = flag.follow ? (t: Task) => out({ ev: "task", task_id: t.task_id, status: t.status, progress: t.progress, stage: t.stage ?? null }) : undefined;
  const options = (): TaskOptions => ({
    ...(flag["no-texture"] ? { texture: false } : {}),
    ...(int("model-seed") !== undefined ? { model_seed: int("model-seed") } : {}),
    ...(int("texture-seed") !== undefined ? { texture_seed: int("texture-seed") } : {}),
  });
  /** Wait for a task's end and keep its model where it was asked. */
  const finish = async (id: string): Promise<number> => {
    if (flag["no-wait"]) {
      out({ task_id: id });
      return 0;
    }
    const t = await api.wait(id, { deadlineMs: ms(3 * 3_600_000), onUpdate: follow });
    const file = str("out");
    out({ ...t, ...(file ? { out: saveModel(file, await api.model(t), overwrite) } : {}) });
    return 0;
  };

  switch (cmd) {
    case "balance":
      out(await api.balance(ms(30_000)));
      return 0;
    case "terms":
      if (pos[1] === undefined) out(await api.terms(ms(30_000)));
      else if (pos[1] === "accept" && pos[2]) out(await api.acceptTerms(pos[2], ms(30_000)));
      else throw new Usage("decenmind terms [accept <version>]");
      return 0;
    case "usage":
      out(await api.usageHistory({ start_time: str("from"), end_time: str("to"), cursor: str("cursor"), page_size: int("page-size") }, ms(30_000)));
      return 0;
    case "upload":
      out({ file_token: await api.upload(readImage(arg("image")), "image", ms(120_000)) });
      return 0;
    case "make": {
      const views: Partial<Record<ViewName, string>> = { front: arg("front image") };
      for (const v of VIEWS.slice(1)) if (str(v)) views[v] = str(v);
      if (str("out")) modelPath(str("out")!, overwrite);
      if (flag["dry-run"]) out(await api.estimate(...request(await inputs(api, views, true), options()), ms(30_000)));
      else {
        const [path, body] = request(await inputs(api, views, false), options());
        return finish(await api.create(path, body, ms(60_000)));
      }
      return 0;
    }
    case "texture": {
      const body = { input: arg("task"), ...options() };
      if (str("out")) modelPath(str("out")!, overwrite);
      if (flag["dry-run"]) out(await api.estimate(ROUTES.texture_model, body, ms(30_000)));
      else return finish(await api.create(ROUTES.texture_model, body, ms(60_000)));
      return 0;
    }
    case "task":
      out(await api.get(arg("id"), ms(30_000)));
      return 0;
    case "tasks":
      arg("id");
      out(await api.list(pos.slice(1), ms(30_000)));
      return 0;
    case "wait":
      if (str("out")) modelPath(str("out")!, overwrite);
      flag["no-wait"] = false;
      return finish(arg("id"));
    case "cancel": {
      const id = arg("id");
      out({ task_id: id, cancelled: await api.cancel(id, ms(30_000)) });
      return 0;
    }
    case "download": {
      const id = arg("id");
      const file = str("out") ?? (() => { throw new Usage("--out is needed"); })();
      modelPath(file, overwrite);
      const t = await api.get(id, ms(30_000));
      const b = await api.model(t, { deadlineMs: ms(180_000), which: flag.base ? "base" : "model" });
      out({ task_id: id, out: saveModel(file, b, overwrite), bytes: b.length });
      return 0;
    }
    case "batch":
      return batch(api, arg("manifest.json"), str("dir") ?? (() => { throw new Usage("--dir is needed"); })(), int("parallel") ?? 4, Date.now() + ms(6 * 3_600_000));
    default:
      throw new Usage(`no command ${cmd}; decenmind help`);
  }
}

const version = (): string => (JSON.parse(readFileSync(join(dirname(fileURLToPath(import.meta.url)), "..", "package.json"), "utf8")) as { version: string }).version;

/** Every view as a file_token or URL; local files are uploaded (for an estimate: looked at, and stand as a URL that is not read). */
async function inputs(api: TaskClient, views: Partial<Record<ViewName, string>>, dry: boolean): Promise<Partial<Record<ViewName, string>>> {
  const local = new Map<string, Uint8Array>();
  for (const v of VIEWS) if (views[v] && !/^(https:\/\/|file_)/.test(views[v]!)) local.set(v, readImage(views[v]!));
  const r: Partial<Record<ViewName, string>> = {};
  for (const v of VIEWS) {
    if (!views[v]) continue;
    const bytes = local.get(v);
    r[v] = !bytes ? views[v] : dry ? `https://decenmind.ai/${v}.png` : await api.upload(bytes, v);
  }
  return r;
}

function request(views: Partial<Record<ViewName, string>>, o: TaskOptions): [string, Record<string, unknown>] {
  const names = VIEWS.filter((v) => views[v]);
  return names.length === 1 ? [ROUTES.image_to_model, { input: views.front, ...o }] : [ROUTES.multiview_to_model, { inputs: names.map((v) => ({ [v]: views[v] })), ...o }];
}

async function doctor(base: string, deadlineMs: number): Promise<number> {
  const checks: Record<string, unknown> = { version: version(), node: process.version, api: base };
  let good = true;
  try {
    const { key, from } = apiKey();
    checks.key = `found in ${from}`;
    const t0 = Date.now();
    const api = new TaskClient({ base, key });
    checks.balance = await api.balance(deadlineMs);
    checks.answered_ms = Date.now() - t0;
    const terms = await api.terms(deadlineMs);
    checks.terms = terms;
    if (!terms.accepted) throw new Error(`the terms are not accepted: read ${terms.url}, then decenmind terms accept ${terms.version}`);
  } catch (e) {
    good = false;
    checks.problem = (e as Error).message;
  }
  out({ ok: good, ...checks });
  return good ? 0 : 1;
}

interface Item {
  name: string;
  front: string;
  left?: string;
  back?: string;
  right?: string;
  texture?: boolean;
  model_seed?: number;
  texture_seed?: number;
}
type State = { task?: string; asked?: { path: string; body: Record<string, unknown>; idem: string; at: number }; done?: string; failed?: string };

/**
 * Many models. What each became is kept in <dir>/batch-state.json before and after its create, so that a run that was
 * stopped goes on: a task that was made is waited for, and a create whose answer was lost is sent again as it was, with its key.
 */
async function batch(api: TaskClient, manifest: string, dir: string, parallel: number, end: number): Promise<number> {
  if (parallel < 1 || parallel > 20) throw new Usage("--parallel is 1 to 20");
  const here = dirname(resolve(manifest));
  const items = JSON.parse(readFileSync(manifest, "utf8")) as Item[];
  if (!Array.isArray(items) || !items.length) throw new Usage("the manifest is a JSON list");
  const names = new Set<string>();
  for (const i of items) {
    if (typeof i?.name !== "string" || !/^[\w][\w .-]{0,99}$/.test(i.name) || names.has(i.name.toLowerCase())) throw new Usage(`each item has its own name (letters, digits, space . _ -): ${JSON.stringify(i?.name)}`);
    names.add(i.name.toLowerCase());
    if (typeof i.front !== "string") throw new Usage(`${i.name}: front is needed`);
    const extra = Object.keys(i).filter((k) => !["name", ...VIEWS, "texture", "model_seed", "texture_seed"].includes(k));
    if (extra.length) throw new Usage(`${i.name}: not known: ${extra.join(", ")}`);
  }
  mkdirSync(dir, { recursive: true });
  const stateFile = join(dir, "batch-state.json");
  const state: Record<string, State> = existsSync(stateFile) ? (JSON.parse(readFileSync(stateFile, "utf8")) as Record<string, State>) : {};
  const set = (name: string, s: State) => {
    state[name] = s;
    writeFileSync(`${stateFile}.part`, JSON.stringify(state, null, 1));
    renameSync(`${stateFile}.part`, stateFile);
  };
  let failed = 0;
  let late = 0;
  const one = async (i: Item): Promise<void> => {
    let s = state[i.name] ?? {};
    const file = join(dir, `${i.name}.glb`);
    try {
      if (s.done) return void out({ name: i.name, task_id: s.task, out: s.done, before: true });
      if (s.failed) throw new DecenMindError("E_TASK", `${s.failed} (remove it from ${stateFile} to make it again)`);
      if (!s.task) {
        if (s.asked && Date.now() - s.asked.at > 23 * 3_600_000) throw new DecenMindError("E_UNKNOWN", `its create was sent a day ago and the answer was lost, so a task may exist: look in \`decenmind usage\`, then remove it from ${stateFile} to make it again`);
        if (!s.asked) {
          const views = Object.fromEntries(VIEWS.filter((v) => i[v]).map((v) => [v, /^(https:\/\/|file_)/.test(i[v]!) ? i[v] : resolve(here, i[v]!)]));
          const o = { ...(i.texture !== undefined ? { texture: i.texture } : {}), ...(i.model_seed !== undefined ? { model_seed: i.model_seed } : {}), ...(i.texture_seed !== undefined ? { texture_seed: i.texture_seed } : {}) };
          const [path, body] = request(await inputs(api, views, false), o);
          set(i.name, (s = { asked: { path, body, idem: newId(), at: Date.now() } }));
        }
        const { path, body, idem } = s.asked!;
        try {
          set(i.name, (s = { ...s, task: await api.create(path, body, Math.max(1, Math.min(end - Date.now(), 3_600_000)), idem) }));
        } catch (e) {
          // Refused: nothing was made, and it is asked anew next time.
          if (e instanceof DecenMindError && e.status !== null && e.status >= 400 && e.status < 500 && e.status !== 429) set(i.name, {});
          throw e;
        }
      }
      const t = await api.wait(s.task!, { deadlineMs: Math.max(1, end - Date.now()), pollMs: 5_000 });
      const saved = saveModel(file, await api.model(t), true);
      set(i.name, { ...s, done: saved });
      out({ name: i.name, task_id: s.task, out: saved, credits_consumed: t.credits_consumed });
    } catch (e) {
      const d = e as DecenMindError;
      if (/^E_TASK\d|^E_CANCELLED/.test(d.code ?? "")) set(i.name, { ...s, failed: d.message });
      if (d.code === SDK_CODES.DEADLINE) late++;
      else failed++;
      out({ name: i.name, task_id: s.task ?? null, error: d.code ?? "E_INTERNAL", message: d.message });
    }
  };
  const todo = [...items];
  await Promise.all(Array.from({ length: parallel }, async () => {
    for (let i = todo.shift(); i; i = todo.shift()) await one(i);
  }));
  out({ items: items.length, done: items.length - failed - late, failed, late });
  return failed ? 3 : late ? 4 : 0;
}

main(process.argv.slice(2)).then(
  (code) => {
    if (code >= 0) process.exitCode = code;
  },
  (e: unknown) => {
    if (e instanceof Usage) {
      process.stderr.write(`usage: ${e.message}\n`);
      process.exitCode = 2;
      return;
    }
    const d = e instanceof DecenMindError ? e : new DecenMindError("E_INTERNAL", String((e as Error)?.message ?? e));
    out({ error: d.code, message: d.message, status: d.status, retryable: d.retryable, ...(d.job ? { task_id: d.job } : {}) });
    process.exitCode = d.code === SDK_CODES.DEADLINE ? 4 : /^E_TASK|^E_CANCELLED|^E_BADOUTPUT/.test(d.code) ? 3 : 1;
  },
);
