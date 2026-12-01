// The client of the 3D task API (gateway/). Every call has a deadline and ends by it with the result or a DecenMindError; a task's model is
// returned only as a whole binary glTF (its header's length is its length). No dependency: fetch only.
import { DecenMindError, SDK_CODES } from "./errors.ts";

/** A fresh random id (UUID shaped) for an idempotency key. */
export function newId(): string {
  const h = (n: number) => Array.from({ length: n }, () => Math.floor(Math.random() * 16).toString(16)).join("");
  return `${h(8)}-${h(4)}-4${h(3)}-${"89ab"[Math.floor(Math.random() * 4)]}${h(3)}-${h(12)}`;
}

export const API_BASE = "https://api.decenmind.ai/v3";

export interface TaskClientOptions {
  /** The API's base, with its version; the default is API_BASE. */
  base?: string;
  key: string;
  fetch?: typeof fetch;
  /** One attempt's time, ms. */
  attemptMs?: number;
}

export interface Task {
  task_id: string;
  type: string;
  status: "queued" | "running" | "success" | "failed" | "cancelled";
  progress: number;
  output?: { model_url?: string; base_model_url?: string; ai_generated?: boolean; licence_url?: string };
  error_code?: number;
  error_message?: string;
  credits_consumed?: number;
  created_at?: string;
  completed_at?: string | null;
  /** Fields of the request the task did not act on. */
  ignored?: string[];
  /** True when its files are past their time. */
  files_deleted?: boolean;
  stage?: string | null;
  /** When it ends at the latest. */
  deadline_at?: string | null;
  /** The gateway's own: the network job and receipt of each stage. */
  receipts?: { stage: string; job: string; seq: number; seconds: number }[];
}

/** What the create routes take besides their input. A field that cannot be acted on is refused or named in `ignored`. */
export interface TaskOptions {
  /** False: the shape alone. */
  texture?: boolean;
  model_seed?: number;
  texture_seed?: number;
}

/** What a task would cost, in credits; nothing was made. */
export interface Estimate {
  dry_run: true;
  type: string;
  cost: number;
  stages: { stage: string; units: number }[];
  free: number;
  affordable: boolean;
  ignored: string[];
  /** False: an input URL was not read, so it was not checked. */
  input_read: boolean;
}

export interface Terms {
  version: string;
  url: string;
  accepted: boolean;
  accepted_version: string | null;
  accepted_at: string | null;
  provider?: string;
}

export interface Charge {
  task_id: string;
  type: string;
  credits_consumed: number;
  created_at: string;
  completed_at?: string;
}

/** The create routes by their task type. */
export const ROUTES = {
  image_to_model: "/generation/image-to-model",
  multiview_to_model: "/generation/multiview-to-model",
  texture_model: "/models/texture",
} as const;

export type ViewName = "front" | "left" | "back" | "right";
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const DONE = new Set(["success", "failed", "cancelled"]);

export class TaskClient {
  private readonly base: string;
  private readonly key: string;
  private readonly fetchFn: typeof fetch;
  private readonly attemptMs: number;

  constructor(o: TaskClientOptions) {
    this.base = (o.base ?? API_BASE).replace(/\/+$/, "");
    this.key = o.key;
    this.fetchFn = o.fetch ?? globalThis.fetch.bind(globalThis);
    this.attemptMs = o.attemptMs ?? 60_000;
  }

  async balance(deadlineMs = 30_000): Promise<{ balance: number; frozen: number; unlimited?: boolean }> {
    return this.call("GET", "/account/balance", undefined, deadlineMs);
  }

  /** Upload a PNG or JPEG; its file_token. */
  async upload(bytes: Uint8Array, name = "image.png", deadlineMs = 120_000): Promise<string> {
    const f = new FormData();
    f.set("file", new Blob([bytes as BlobPart]), name);
    const d = await this.call<{ file_token: string }>("POST", "/files", f, deadlineMs);
    if (typeof d?.file_token !== "string") throw new DecenMindError(SDK_CODES.PROTOCOL, "an upload's answer without a file_token");
    return d.file_token;
  }

  /**
   * Create an image_to_model (front only) or multiview_to_model task; its task_id. Each
   * create has an Idempotency-Key, so one whose answer was lost is sent again and is still one task.
   */
  async createFromViews(views: Partial<Record<ViewName, Uint8Array>>, o: Record<string, unknown> = {}, deadlineMs = 180_000): Promise<string> {
    const end = Date.now() + deadlineMs;
    if (!views.front) throw new DecenMindError(SDK_CODES.INVALID, "the front view is needed");
    const names = (["front", "left", "back", "right"] as const).filter((v) => views[v]);
    const tokens: Record<string, string> = {};
    for (const v of names) tokens[v] = await this.upload(views[v]!, `${v}.png`, Math.max(1, end - Date.now()));
    return names.length === 1
      ? this.create(ROUTES.image_to_model, { input: tokens.front, ...o }, Math.max(1, end - Date.now()))
      : this.create(ROUTES.multiview_to_model, { inputs: names.map((v) => ({ [v]: tokens[v] })), ...o }, Math.max(1, end - Date.now()));
  }

  /** A model of one image (a file_token or an https URL); the task_id. */
  async imageToModel(input: string, o: TaskOptions = {}, deadlineMs?: number): Promise<string> {
    return this.create(ROUTES.image_to_model, { input, ...o }, deadlineMs);
  }

  /** A model of one to three views, front among them (file_tokens or https URLs); the task_id. */
  async multiviewToModel(views: Partial<Record<ViewName, string>>, o: TaskOptions = {}, deadlineMs?: number): Promise<string> {
    return this.create(ROUTES.multiview_to_model, { inputs: Object.entries(views).map(([k, v]) => ({ [k]: v })), ...o }, deadlineMs);
  }

  /** The shape of a finished task, painted; the task_id. */
  async textureModel(task: string, o: Pick<TaskOptions, "texture_seed"> = {}, deadlineMs?: number): Promise<string> {
    return this.create(ROUTES.texture_model, { input: task, ...o }, deadlineMs);
  }

  /** What a create would cost; nothing is made. The same path and body as create. */
  async estimate(path: string, body: Record<string, unknown>, deadlineMs = 30_000): Promise<Estimate> {
    const d = await this.call<Estimate>("POST", path, JSON.stringify({ ...body, dry_run: true }), deadlineMs);
    if (d?.dry_run !== true || typeof d.cost !== "number") throw new DecenMindError(SDK_CODES.PROTOCOL, "an estimate's answer without its cost");
    return d;
  }

  /** The terms, and whether this key's holder accepted them. */
  async terms(deadlineMs = 30_000): Promise<Terms> {
    return this.call("GET", "/account/terms", undefined, deadlineMs);
  }

  /** Accept the terms, by the version a person has read. */
  async acceptTerms(version: string, deadlineMs = 30_000): Promise<Terms> {
    return this.call("POST", "/account/terms", JSON.stringify({ version }), deadlineMs);
  }

  /** The last 100 charges. */
  async usage(deadlineMs = 30_000): Promise<Charge[]> {
    return this.call("GET", "/account/usage", undefined, deadlineMs);
  }

  /** The charges of a window of at most 31 days (default: the last 31), newest first, a page at a time. */
  async usageHistory(o: { start_time?: string; end_time?: string; page_size?: number; cursor?: string } = {}, deadlineMs = 30_000): Promise<{ items: Charge[]; next_cursor: string | null }> {
    const q = new URLSearchParams(Object.entries(o).filter(([, v]) => v !== undefined).map(([k, v]) => [k, String(v)]));
    return this.call("GET", `/account/usage/history${q.size ? `?${q}` : ""}`, undefined, deadlineMs);
  }

  /**
   * Create any task of the API by its path. `idem` (8 to 128 characters, a new one by default) is its Idempotency-Key: the
   * same one and body, sent again within a day, are the same task.
   */
  async create(path: string, body: Record<string, unknown>, deadlineMs = 60_000, idem: string = newId()): Promise<string> {
    const d = await this.call<{ task_id: string }>("POST", path, JSON.stringify(body), deadlineMs, idem);
    if (typeof d?.task_id !== "string") throw new DecenMindError(SDK_CODES.PROTOCOL, "a create's answer without a task_id");
    return d.task_id;
  }

  async get(id: string, deadlineMs = 30_000): Promise<Task> {
    return this.call("GET", `/tasks/${encodeURIComponent(id)}`, undefined, deadlineMs);
  }

  /** Up to 100 tasks in one read, and the ids this key has no task of. */
  async list(ids: string[], deadlineMs = 30_000): Promise<{ tasks: Record<string, Task>; missed: string[] | null }> {
    return this.call("POST", "/tasks/list", JSON.stringify({ task_ids: ids }), deadlineMs);
  }

  /** True when the task is cancelled. */
  async cancel(id: string, deadlineMs = 20_000): Promise<boolean> {
    const t = await this.call<Task>("POST", `/tasks/${encodeURIComponent(id)}/cancel`, undefined, deadlineMs);
    return t.status === "cancelled";
  }

  /** Wait for a task's end: the succeeded task, or a DecenMindError (E_TASK<code> when it failed, E_DEADLINE). */
  async wait(id: string, o: { deadlineMs: number; pollMs?: number; onUpdate?: (t: Task) => void }): Promise<Task> {
    const end = Date.now() + o.deadlineMs;
    for (;;) {
      const left = end - Date.now();
      if (left <= 0) throw new DecenMindError(SDK_CODES.DEADLINE, `task ${id} has not ended in ${o.deadlineMs} ms`, { job: id, retryable: true });
      let t: Task | null = null;
      try {
        t = await this.get(id, Math.min(left, this.attemptMs));
      } catch (e) {
        // The service not reachable for a while is not the task's end; anything it says of the task is.
        if (!(e instanceof DecenMindError) || !e.retryable) throw e;
      }
      if (t) {
        o.onUpdate?.(t);
        if (t.status === "success") return t;
        if (DONE.has(t.status)) throw new DecenMindError(t.status === "cancelled" ? "E_CANCELLED" : `E_TASK${t.error_code ?? ""}`, `task ${id} ${t.status}: ${t.error_message ?? "no reason given"}`, { job: id });
      }
      await sleep(Math.min(o.pollMs ?? 3_000, Math.max(0, end - Date.now())));
    }
  }

  /** A succeeded task's model (`which` base: the shape it had before its paint). */
  async model(t: Task, o: { deadlineMs?: number; maxBytes?: number; which?: "model" | "base" } = {}): Promise<Uint8Array> {
    const url = o.which === "base" ? t.output?.base_model_url : t.output?.model_url;
    if (t.status !== "success" || !url) throw new DecenMindError(SDK_CODES.NOT_SETTLED, `task ${t.task_id} is ${t.status}, without ${t.files_deleted ? "its files: they are past their time" : `a ${o.which === "base" ? "base model" : "model"}`}`, { job: t.task_id });
    const end = Date.now() + (o.deadlineMs ?? 180_000);
    const max = o.maxBytes ?? 150 * 1024 * 1024;
    let why = "";
    let cut = 0;
    for (let wait = 500; Date.now() < end; wait = Math.min(8_000, wait * 2)) {
      try {
        const r = await this.fetchFn(url, { signal: AbortSignal.timeout(Math.max(1, Math.min(end - Date.now(), this.attemptMs))) });
        if (r.status === 200) {
          if (Number(r.headers.get("Content-Length") ?? 0) > max) throw new DecenMindError(SDK_CODES.INVALID, `the model is larger than ${max} bytes`, { job: t.task_id });
          const b = new Uint8Array(await r.arrayBuffer());
          const d = new DataView(b.buffer);
          if (b.length > max) throw new DecenMindError(SDK_CODES.INVALID, `the model is larger than ${max} bytes`, { job: t.task_id });
          if (b.length >= 20 && d.getUint32(0, true) === 0x46546c67 && d.getUint32(8, true) === b.length) return b;
          why = "the download is not a whole GLB";
          if (++cut >= 3) break;
        } else {
          why = `the download answered ${r.status}`;
          if (r.status < 500 && r.status !== 429) break;
        }
      } catch (e) {
        if (e instanceof DecenMindError) throw e;
        why = (e as Error).message;
      }
      await sleep(Math.min(wait, Math.max(0, end - Date.now())));
    }
    throw new DecenMindError(why.startsWith("the download is not") ? SDK_CODES.BAD_OUTPUT : SDK_CODES.NETWORK, why || "the deadline passed", { job: t.task_id, retryable: true });
  }

  /** One call, tried again (network, 429, 5xx) inside its deadline. */
  private async call<T>(method: string, path: string, body: string | FormData | undefined, deadlineMs: number, idem?: string): Promise<T> {
    const end = Date.now() + deadlineMs;
    let last: DecenMindError = new DecenMindError(SDK_CODES.DEADLINE, `${method} ${path}: the deadline passed`, { retryable: true });
    for (let wait = 500; Date.now() < end; wait = Math.min(8_000, wait * 2)) {
      let pause = wait;
      try {
        const r = await this.fetchFn(this.base + path, {
          method,
          body,
          headers: { Authorization: `Bearer ${this.key}`, ...(typeof body === "string" ? { "Content-Type": "application/json" } : {}), ...(idem ? { "Idempotency-Key": idem } : {}) },
          signal: AbortSignal.timeout(Math.max(1, Math.min(end - Date.now(), this.attemptMs))),
        });
        let b: any = null;
        try {
          b = await r.json();
        } catch {
          // judged below
        }
        if (r.status === 200 && b?.code === 0) return b.data as T;
        const retry = r.status === 429 || r.status >= 500;
        last = new DecenMindError(b?.code !== undefined ? `E_API${b.code}` : r.status === 200 ? SDK_CODES.PROTOCOL : `E_HTTP${r.status}`, `${method} ${path}: ${b?.message ?? `answered ${r.status}`}`, { status: r.status, retryable: retry });
        if (!retry) throw last;
        const ra = Number(r.headers.get("Retry-After"));
        if (Number.isFinite(ra) && ra > 0) pause = ra * 1000;
      } catch (e) {
        if (e instanceof DecenMindError) throw e;
        const slow = (e as Error)?.name === "TimeoutError" || (e as Error)?.name === "AbortError";
        last = new DecenMindError(slow ? SDK_CODES.DEADLINE : SDK_CODES.NETWORK, `${method} ${path}: ${(e as Error).message}`, { retryable: true, cause: e });
      }
      await sleep(Math.min(pause, Math.max(0, end - Date.now())));
    }
    throw last;
  }
}
