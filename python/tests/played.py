"""The task API, played: its routes, checks and wire shape as the API has them, and faults on order. Not a model."""
from __future__ import annotations

import json
import re
import struct
import threading
import time
import uuid
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

#: The loopback address of this machine (a literal, so a lookup of a name is never waited for).
HOST = ".".join(("127", "0", "0", "1"))
KEY = "dmk_" + "k" * 32
PNG = b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sIIBB", 13, b"IHDR", 64, 64, 8, 2) + b"p" * 64
JPEG = b"\xff\xd8\xff\xe0" + struct.pack(">H", 18) + b"j" * 16 + b"\xff\xc0" + struct.pack(">HBHH", 17, 8, 64, 48) + b"j" * 40


def glb(mark: bytes = b"") -> bytes:
    """A whole binary glTF: one triangle, which Blender opens."""
    points = struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0)
    doc = {
        "asset": {"version": "2.0", "generator": mark.decode()},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0, "name": "played"}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3", "min": [0, 0, 0], "max": [1, 1, 0]}],
        "bufferViews": [{"buffer": 0, "byteLength": len(points)}],
        "buffers": [{"byteLength": len(points)}],
    }
    j = json.dumps(doc).encode()
    j += b" " * (-len(j) % 4)
    total = 12 + 8 + len(j) + 8 + len(points)
    return b"glTF" + struct.pack("<II", 2, total) + struct.pack("<I4s", len(j), b"JSON") + j + struct.pack("<I4s", len(points), b"BIN\0") + points


CREATE = ("/v3/generation/image-to-model", "/v3/generation/multiview-to-model", "/v3/models/texture")
Fault = Callable[["Handler"], bool]


class Played(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self) -> None:
        super().__init__((HOST, 0), Handler)
        self.lock = threading.Lock()
        self.files: Dict[str, bytes] = {}
        self.links: Dict[str, str] = {}
        self.tasks_: Dict[str, Dict[str, Any]] = {}
        #: Every request: method, path, its Authorization, its body.
        self.seen: List[Tuple[str, str, Optional[str], bytes]] = []
        #: The Idempotency-Key of every create, and the last usage window asked for.
        self.keys: List[Optional[str]] = []
        self.asked: Dict[str, str] = {}
        #: Path pattern -> faults, each used once; one that returns True answered by itself.
        self.faults: List[Tuple["re.Pattern[str]", Fault]] = []
        #: The statuses a new task goes through, one per read.
        self.script: List[Dict[str, Any]] = [{"status": "queued"}, {"status": "running", "progress": 40, "stage": "shape"}, {"status": "success"}]
        self.model = glb(b"model")
        self.base_model = glb(b"base")
        self.link_ok = True
        #: The key's free credits.
        self.free = 12.5
        #: Whether a success takes its credits from them.
        self.charge = False
        #: The terms the key's holder accepted.
        self.accepted: Optional[str] = "t-1"
        #: Idempotency-Key -> what was asked, and the task it made.
        self.idem: Dict[str, Tuple[str, bytes, str]] = {}
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    @property
    def base(self) -> str:
        return f"http://{HOST}:{self.server_address[1]}/v3"

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass

    def fault(self, path: str, f: Fault, times: int = 1) -> None:
        self.faults += [(re.compile(path), f)] * times

    def count(self, method: str, path: str) -> int:
        return sum(1 for m, p, _, _ in self.seen if m == method and re.fullmatch(path, p))

    def stop(self) -> None:
        self.shutdown()
        self.server_close()


def answer(status: int, body: Any, headers: Optional[Dict[str, str]] = None) -> Fault:
    def f(h: "Handler") -> bool:
        h.reply(status, body, headers)
        return True

    return f


def refuse(http: int, code: int, message: str = "no", headers: Optional[Dict[str, str]] = None) -> Fault:
    return answer(http, {"code": code, "status": "error", "message": message, "suggestion": "advice", "request_id": "req-1"}, headers)


def hang(seconds: float) -> Fault:
    def f(h: "Handler") -> bool:
        time.sleep(seconds)
        h.close_connection = True
        return True

    return f


def drip(seconds: float) -> Fault:
    """An answer that never stops coming, one byte at a time: no single read is slow."""

    def f(h: "Handler") -> bool:
        h.send_response(200)
        h.send_header("Content-Length", "100000")
        h.end_headers()
        end = time.monotonic() + seconds
        try:
            while time.monotonic() < end:
                h.wfile.write(b" ")
                h.wfile.flush()
                time.sleep(0.05)
        except OSError:
            pass
        h.close_connection = True
        return True

    return f


def cut(body: bytes, say: int) -> Fault:
    def f(h: "Handler") -> bool:
        h.send_response(200)
        h.send_header("Content-Length", str(say))
        h.end_headers()
        h.wfile.write(body)
        h.close_connection = True
        return True

    return f


def drop(h: "Handler") -> bool:
    """Taken, and the answer lost."""
    h.close_connection = True
    return True


class Handler(BaseHTTPRequestHandler):
    server: Played
    protocol_version = "HTTP/1.1"

    def log_message(self, *a: Any) -> None:
        pass

    def reply(self, status: int, body: Any, headers: Optional[Dict[str, str]] = None, kind: str = "application/json") -> None:
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(raw)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def ok(self, data: Any) -> None:
        self.reply(200, {"code": 0, "data": data})

    def no(self, http: int, code: int, message: str) -> None:
        refuse(http, code, message)(self)

    def handle_any(self) -> None:
        S = self.server
        u = urlsplit(self.path)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        auth = self.headers.get("Authorization")
        with S.lock:
            S.seen.append((self.command, u.path, auth, body))
            if u.path in CREATE:
                S.keys.append(self.headers.get("Idempotency-Key"))
            f = next((x for x in S.faults if x[0].fullmatch(u.path)), None)
            if f:
                S.faults.remove(f)
        if f and f[1](self):
            return
        with S.lock:
            self.route(S, u.path, parse_qs(u.query), body, auth)

    do_GET = do_POST = do_PUT = handle_any

    def route(self, S: Played, path: str, q: Dict[str, List[str]], body: bytes, auth: Optional[str]) -> None:
        m = re.fullmatch(r"/v3/download/([0-9a-f-]{36})/(model|base_model)\.glb", path)
        if m and self.command == "GET":
            if not S.link_ok and q.get("s") != ["new"]:
                return self.no(401, 2, "this download link has expired")
            return self.reply(200, S.model if m[2] == "model" else S.base_model, kind="model/gltf-binary")
        m = re.fullmatch(r"/v3/upload/(file_[\w-]+)", path)
        if m and self.command == "PUT":
            if S.links.pop(m[1], None) is None:
                return self.no(400, 1004, "this upload link was used already")
            return self.store(S, body, m[1])
        if not auth or not re.fullmatch(r"Bearer\s+dmk_[\w-]{32}", auth) or auth != f"Bearer {KEY}":
            return self.no(401, 2, "the API key is missing or not known")
        if self.command != "GET" and S.accepted != "t-1" and (path.startswith("/v3/files") or path in CREATE):
            return self.no(403, 2006, "the terms (t-1) are not accepted by this key's holder")
        if self.command == "GET":
            if path == "/v3/account/terms":
                return self.terms(S)
            if path == "/v3/account/usage/history":
                S.asked = {k: v[0] for k, v in q.items()}
                rows = [{"task_id": t, "type": v["type"], "credits_consumed": 3, "created_at": v["created_at"], "completed_at": v["created_at"]} for t, v in S.tasks_.items()]
                i, n = int(S.asked.get("cursor", "0")), int(S.asked.get("page_size", "20"))
                return self.ok({"items": rows[i : i + n], "next_cursor": str(i + n) if i + n < len(rows) else None})
            if path == "/v3/account/balance":
                return self.ok({"balance": S.free, "frozen": 2})
            if path == "/v3/account/usage":
                return self.ok([{"task_id": t, "type": v["type"], "credits_consumed": 3, "created_at": v["created_at"]} for t, v in S.tasks_.items()])
            m = re.fullmatch(r"/v3/tasks/([\w-]{1,64})", path)
            if m:
                return self.ok(self.step(S, m[1])) if m[1] in S.tasks_ else self.no(404, 2001, f"no task {m[1]} of this key")
        if self.command == "POST":
            if path == "/v3/files":
                msg = BytesParser().parsebytes(b"Content-Type: " + (self.headers.get("Content-Type") or "").encode() + b"\r\n\r\n" + body)
                parts = [p for p in (msg.get_payload() if msg.is_multipart() else []) if p.get_param("name", header="content-disposition") == "file"]  # type: ignore[union-attr]
                if not parts or not parts[0].get_filename():
                    return self.no(400, 1003, "multipart/form-data with a `file` field")
                return self.store(S, parts[0].get_payload(decode=True), "file_" + uuid.uuid4().hex)
            m = re.fullmatch(r"/v3/tasks/([0-9a-f-]{36})/cancel", path)
            if m:
                if m[1] not in S.tasks_:
                    return self.no(404, 2001, "no task")
                t = S.tasks_[m[1]]
                if t["status"] not in ("success", "failed"):
                    t.update(status="cancelled", left=[])
                return self.ok(self.step(S, m[1]))
            try:
                b = json.loads(body)
            except ValueError:
                return self.no(400, 1003, "the body is a JSON object")
            if path == "/v3/files/presign":
                if b.get("format") not in ("png", "jpg", "jpeg"):
                    return self.no(400, 2004, "format")
                token = "file_" + uuid.uuid4().hex
                S.links[token] = token
                return self.ok({"presigned_url": f"{S.base}/upload/{token}?k=x&e=1&s=y", "file_token": token, "expires_in": 3600})
            if path == "/v3/tasks/list":
                ids = b.get("task_ids")
                if not isinstance(ids, list) or not 1 <= len(ids) <= 100 or not all(isinstance(x, str) and re.fullmatch(r"[0-9a-f-]{36}", x) for x in ids):
                    return self.no(400, 1004, "task_ids is a list of 1 to 100 task ids")
                missed = [x for x in ids if x not in S.tasks_]
                return self.ok({"tasks": {x: self.step(S, x) for x in ids if x in S.tasks_}, "missed": missed or None})
            if path == "/v3/account/terms":
                if b.get("version") != "t-1":
                    return self.no(400, 1004, "version is the terms' own: t-1")
                S.accepted = "t-1"
                return self.terms(S)
            if path in CREATE:
                return self.create(S, path, b, body)
            if path == "/v3/models/convert":
                return self.no(400, 2002, "task type convert_model is not served")
        self.no(404, 4001, f"no such endpoint: {self.command} {path}")

    def store(self, S: Played, raw: bytes, token: str) -> None:
        if not raw:
            return self.no(400, 2003, "the file is empty")
        if not raw.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
            return self.no(400, 2004, "PNG or JPEG images are taken")
        S.files[token] = raw
        self.ok({"file_token": token, "image_token": token})

    def terms(self, S: Played) -> None:
        self.ok({"version": "t-1", "url": "https://example.com/terms", "provider": "Played Co.", "accepted": S.accepted == "t-1", "accepted_version": S.accepted, "accepted_at": None})

    def create(self, S: Played, path: str, b: Dict[str, Any], raw: bytes) -> None:
        dry = b.get("dry_run") is True
        idem = None if dry else self.headers.get("Idempotency-Key")
        if idem in S.idem:
            was = S.idem[idem]
            return self.ok({"task_id": was[2]}) if was[:2] == (path, raw) else self.no(409, 4090, "this Idempotency-Key was used for another request")
        if b.get("face_limit"):
            return self.no(400, 1004, "not supported: face_limit")
        known = lambda x: isinstance(x, str) and (x in S.files or x.startswith("https://"))
        if path.endswith("image-to-model"):
            good = known(b.get("input"))
        elif path.endswith("multiview-to-model"):
            i = b.get("inputs")
            good = isinstance(i, list) and 1 <= len(i) <= 3 and all(isinstance(x, dict) and len(x) == 1 and known(next(iter(x.values()))) for x in i) and any("front" in x for x in i)
        else:
            good = b.get("input") in S.tasks_
        if not good:
            return self.no(400, 1004, "no such input")
        if dry:
            texture = b.get("texture") is not False
            stages = [{"stage": "shape", "units": 216}] * (path != "/v3/models/texture") + [{"stage": "paint", "units": 70}] * texture
            return self.ok({"dry_run": True, "type": path, "cost": sum(x["units"] for x in stages), "stages": stages, "free": S.free, "affordable": sum(x["units"] for x in stages) <= S.free, "ignored": [], "input_read": str(b.get("input")).startswith("file_")})
        tid = str(uuid.uuid4())
        if idem is not None:
            S.idem[idem] = (path, raw, tid)
        kind = {"image-to-model": "image_to_model", "multiview-to-model": "multiview_to_model", "texture": "texture_model"}[path.rsplit("/", 1)[1]]
        S.tasks_[tid] = {"type": kind, "status": "queued", "left": list(S.script), "given": b, "created_at": "2026-11-30T00:00:00.000Z", "reads": 0}
        self.ok({"task_id": tid})

    def step(self, S: Played, tid: str) -> Dict[str, Any]:
        t = S.tasks_[tid]
        if t["left"]:
            t.update(t["left"].pop(0))
            if S.charge and t["status"] == "success":
                S.free -= 3
        t["reads"] += 1
        sig = "new" if t["reads"] > 3 else "old"
        out: Dict[str, Any] = {
            "task_id": tid, "type": t["type"], "status": t["status"], "progress": 100 if t["status"] == "success" else t.get("progress", 0),
            "credits_consumed": 3 if t["status"] == "success" else None, "created_at": t["created_at"], "completed_at": None, "stage": t.get("stage"), "deadline_at": None,
        }
        acted = {"input", "inputs", "model_seed", "texture", "texture_seed"}
        ignored = [k for k in t["given"] if k not in acted]
        if ignored:
            out["ignored"] = ignored
        if t.get("error_code"):
            out.update(error_code=t["error_code"], error_message=t["error_message"])
        if t["status"] == "success":
            if t.get("files_deleted"):
                out["files_deleted"] = True
            else:
                out["output"] = {"model_url": f"{S.base}/download/{tid}/model.glb?e=9&s={sig}", "ai_generated": True, "licence_url": "https://example.com/licence"}
                if t["given"].get("texture") is not False:
                    out["output"]["base_model_url"] = f"{S.base}/download/{tid}/base_model.glb?e=9&s={sig}"
        return out


if __name__ == "__main__":
    # To try a program against it by hand: prints what to set.
    s = Played()
    s.accepted = None
    print(json.dumps({"DECENMIND_API_BASE": s.base, "DECENMIND_API_KEY": KEY}), flush=True)
    try:
        time.sleep(3600)
    except KeyboardInterrupt:
        pass
    s.stop()
