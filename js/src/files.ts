// Local files of the command line and the MCP server: images in, models out, the API key.
import { execFileSync } from "node:child_process";
import { closeSync, existsSync, mkdirSync, openSync, readFileSync, readSync, renameSync, rmSync, statSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { DecenMindError, SDK_CODES } from "./errors.ts";

const bad = (why: string) => new DecenMindError(SDK_CODES.INVALID, why);
const IMAGE_MAX = 8_000_000;

/** A PNG or JPEG of at most 8 MB. Anything else is refused before a byte of it is sent. */
export function readImage(path: string): Uint8Array {
  let size: number;
  const head = new Uint8Array(8);
  try {
    const st = statSync(path);
    if (!st.isFile()) throw bad(`${path} is not a file`);
    size = st.size;
    const fd = openSync(path, "r");
    readSync(fd, head, 0, 8, 0);
    closeSync(fd);
  } catch (e) {
    throw e instanceof DecenMindError ? e : bad(`${path} cannot be read: ${(e as Error).message}`);
  }
  const png = [0x89, 0x50, 0x4e, 0x47, 13, 10, 26, 10].every((b, i) => head[i] === b);
  const jpeg = head[0] === 0xff && head[1] === 0xd8 && head[2] === 0xff;
  if (!png && !jpeg) throw bad(`${path} is not a PNG or JPEG image`);
  if (size > IMAGE_MAX) throw bad(`${path} is ${size} bytes; at most ${IMAGE_MAX}`);
  return new Uint8Array(readFileSync(path));
}

/** The place a model would be kept, checked before anything is asked of the API. */
export function modelPath(path: string, overwrite: boolean): string {
  const p = resolve(path);
  if (!/\.glb$/i.test(p)) throw bad(`${path}: a model's file ends in .glb`);
  if (!overwrite && existsSync(p)) throw bad(`${path} exists (overwrite it, or name another file)`);
  return p;
}

/** Keep a model whole: never half a file under its name. */
export function saveModel(path: string, bytes: Uint8Array, overwrite: boolean): string {
  const p = modelPath(path, overwrite);
  mkdirSync(dirname(p), { recursive: true });
  const part = `${p}.${process.pid}.part`;
  try {
    writeFileSync(part, bytes, { flag: "wx" });
    renameSync(part, p);
  } catch (e) {
    rmSync(part, { force: true });
    throw bad(`${path} cannot be written: ${(e as Error).message}`);
  }
  return p;
}

export const KEY_FILE = join(homedir(), ".decenmind", "api-key");
const KEY = /^dmk_[\w-]{32}$/;

/** The API key: DECENMIND_API_KEY, or the file `decenmind key set` wrote. */
export function apiKey(): { key: string; from: string } {
  const env = process.env.DECENMIND_API_KEY?.trim();
  const from = env ? "DECENMIND_API_KEY" : KEY_FILE;
  let key = env;
  if (!key && existsSync(KEY_FILE)) key = readFileSync(KEY_FILE, "utf8").trim();
  if (!key) throw bad("no API key: set DECENMIND_API_KEY, or run `decenmind key set`");
  if (!KEY.test(key)) throw bad(`the API key in ${from} is not one (dmk_ and 32 characters)`);
  return { key, from };
}

/** Keep an API key, readable by this user only. */
export function saveKey(text: string): void {
  const key = text.trim();
  if (!KEY.test(key)) throw bad("that is not an API key (dmk_ and 32 characters)");
  mkdirSync(dirname(KEY_FILE), { recursive: true, mode: 0o700 });
  rmSync(KEY_FILE, { force: true });
  writeFileSync(KEY_FILE, "", { mode: 0o600, flag: "wx" });
  if (process.platform === "win32") {
    execFileSync((process.env.SystemRoot ? join(process.env.SystemRoot, "System32", "icacls.exe") : "icacls.exe"), [KEY_FILE, "/inheritance:r", "/grant:r", `${process.env.USERNAME}:F`], { stdio: "ignore", windowsHide: true });
  }
  writeFileSync(KEY_FILE, key + "\n", { mode: 0o600 });
}

export const removeKey = (): void => rmSync(KEY_FILE, { force: true });
