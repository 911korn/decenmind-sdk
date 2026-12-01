"""The client's calls as plain generators: they yield what must be done (a request, a pause, work on the disk, a
callback) and the sync and the async client each do it their way. One logic, two clients."""
from __future__ import annotations

import json
import os
import re
import secrets
import time
import urllib.parse
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO, Callable, Dict, Generator, List, Mapping, Optional, Sequence, Tuple, TypeVar, Union

from ._http import NoAnswer, Request, Response, TooLarge, TooSlow
from .errors import DecenMindError
from .types import VIEWS, Balance, Estimate, ModelName, Presigned, Task, TaskList, Terms, Usage, UsagePage

T = TypeVar("T")

DEFAULT_BASE = "https://api.decenmind.ai/v3"
UPLOAD_MAX = 8_000_000
#: An image's larger side, pixels.
SIDE_MAX = 4096
MODEL_MAX = 150 * 1024 * 1024
#: The API ends every task in three hours at the latest.
TASK_S = 3 * 3600 + 300
#: The least time a call gets that follows another inside one deadline (its own check then says the time passed).
LEAST = 0.001
_UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_TOKEN = re.compile(r"file_[\w-]+")
_IDEM = re.compile(r"[A-Za-z0-9_.:-]{8,128}")
#: Where the DecenMind command line keeps a key ("decenmind key set").
KEY_FILE = (".decenmind", "api-key")

#: A file's path, its bytes, an open binary file; or what the API has already: a ``file_token``, an ``https://`` URL.
ImageInput = Union[str, "os.PathLike[str]", bytes, bytearray, memoryview, BinaryIO]


@dataclass(frozen=True)
class Http:
    request: Request
    timeout: float


@dataclass(frozen=True)
class Sleep:
    seconds: float


@dataclass(frozen=True)
class Block:
    """Work on the disk."""

    fn: Callable[[], Any]


@dataclass(frozen=True)
class Tell:
    """The caller's callback; the async client also awaits it."""

    fn: Callable[[Task], Any]
    task: Task


Step = Union[Http, Sleep, Block, Tell]
Flow = Generator[Step, Any, T]
#: RFC 3339, or a datetime with a time zone.
When = Union[str, datetime, None]


def invalid(message: str) -> DecenMindError:
    return DecenMindError("E_INVALID", message)


def image_kind(b: bytes) -> Optional[str]:
    if b.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if b.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    return None


def image_side(b: bytes, kind: str) -> Optional[int]:
    """The larger side of an image by its header; None when that does not say it (the API's own rule)."""

    def two(i: int) -> int:
        return int.from_bytes(b[i : i + 2], "big")

    if kind == "png":
        return max(int.from_bytes(b[16:20], "big"), int.from_bytes(b[20:24], "big")) or None if len(b) >= 24 else None
    i = 2
    while i + 9 < len(b):
        if b[i] != 0xFF:
            return None
        m = b[i + 1]
        if m == 0xFF:
            i += 1
        elif m == 0x01 or 0xD0 <= m <= 0xD8:
            i += 2
        elif 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
            return max(two(i + 5), two(i + 7)) or None
        else:
            i += 2 + two(i + 2)
    return None


def check_image(b: bytes) -> str:
    if not b:
        raise invalid("the image is empty")
    if len(b) > UPLOAD_MAX:
        raise invalid(f"the image is larger than {UPLOAD_MAX} bytes")
    kind = image_kind(b)
    if kind is None:
        raise invalid("not a PNG or JPEG image: convert it first")
    side = image_side(b, kind)
    if side is None:
        raise invalid("the image's header does not say its size: save it again as a plain PNG or JPEG")
    if side > SIDE_MAX:
        raise invalid(f"the image is {side} pixels on a side; at most {SIDE_MAX}")
    return kind


def whole_glb(b: bytes) -> bool:
    return len(b) >= 20 and b[:4] == b"glTF" and int.from_bytes(b[8:12], "little") == len(b)


def kept_key() -> str:
    try:
        return Path.home().joinpath(*KEY_FILE).read_text(encoding="utf-8").strip()
    except (OSError, ValueError, RuntimeError):
        return ""


def free(path: Path, overwrite: bool) -> None:
    if not overwrite and path.exists():
        raise invalid(f"{path} exists: give another name, or overwrite=True")


def write_whole(p: Path, data: bytes, overwrite: bool) -> None:
    """The file appears only when it is whole."""
    free(p, overwrite)
    tmp = p.with_name(f".{p.name}.{secrets.token_hex(4)}.part")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, p)
    except OSError as e:
        raise invalid(f"{p} cannot be written: {e.strerror or e}") from e
    finally:
        tmp.unlink(missing_ok=True)


def _retry_after(r: Response) -> Optional[float]:
    v = r.headers.get("retry-after", "")
    return float(v) if v.isascii() and v.isdigit() and int(v) > 0 else None


def _parsed(r: Response) -> Any:
    try:
        return json.loads(r.body)
    except ValueError:
        return None


class Core:
    def __init__(self, key: Optional[str], base: Optional[str], attempt: float, user_agent: str) -> None:
        key = key.strip() if key is not None else os.environ.get("DECENMIND_API_KEY", "").strip() or kept_key()
        if not key:
            raise invalid("an API key is needed: pass key=..., set DECENMIND_API_KEY, or run `decenmind key set`")
        if not re.fullmatch(r"[\x21-\x7e]+", key):
            raise invalid("the API key has characters no key has")
        base = (base or os.environ.get("DECENMIND_API_BASE") or DEFAULT_BASE).rstrip("/")
        u = urllib.parse.urlsplit(base)
        local = (u.hostname in ("localhost", "::1") or (u.hostname or "").startswith("127."))
        if u.scheme != "https" and not (u.scheme == "http" and local):
            raise invalid("the API's base is an https URL (http only for this machine itself)")
        if not u.hostname or u.username or u.query or u.fragment:
            raise invalid("the API's base is a plain URL like https://api.decenmind.ai/v3")
        if attempt <= 0:
            raise invalid("attempt is more than 0 seconds")
        self._key = key
        self.base = base
        self.attempt = attempt
        self.agent = user_agent

    # ---------- one call ----------

    def call(
        self,
        method: str,
        path: str,
        *,
        timeout: float,
        data: Optional[bytes] = None,
        content_type: str = "application/json",
        attempt: Optional[float] = None,
        idem: Optional[str] = None,
    ) -> "Flow[Any]":
        """One call, tried again (no answer, 429, 5xx) inside its time. ``idem``: the Idempotency-Key that makes a
        create safe to send again (it could run, and cost, twice)."""
        end = time.monotonic() + timeout
        what = f"{method} {path}"
        headers = {"Authorization": f"Bearer {self._key}", "Accept": "application/json", "User-Agent": self.agent}
        if data is not None:
            headers["Content-Type"] = content_type
        if idem is not None:
            headers["Idempotency-Key"] = idem
        req = Request(method, self.base + path, headers, data if data is not None or method == "GET" else b"")
        pause = 0.5
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise DecenMindError("E_DEADLINE", f"{what}: {timeout:g} s passed", retryable=True)
            wait = pause
            try:
                r: Response = yield Http(req, min(left, attempt or self.attempt))
            except TooSlow as e:
                err, again = DecenMindError("E_DEADLINE", f"{what}: {e}", retryable=True), True
            except NoAnswer as e:
                err, again = DecenMindError("E_NETWORK", f"{what}: {e}", retryable=True), True
            except TooLarge as e:
                raise DecenMindError("E_PROTOCOL", f"{what}: {e}") from e
            else:
                body = _parsed(r)
                if r.status == 200 and isinstance(body, dict) and body.get("code") == 0 and "data" in body:
                    return body["data"]
                err = self._refused(what, r, body)
                again = err.retryable
                wait = _retry_after(r) or pause
            if not again or time.monotonic() + wait >= end:
                raise err
            yield Sleep(wait)
            pause = min(8.0, pause * 2)

    @staticmethod
    def _refused(what: str, r: Response, body: Any) -> DecenMindError:
        later = r.status == 429 or r.status >= 500
        if isinstance(body, dict) and isinstance(body.get("code"), int) and body["code"] != 0:
            message, hint, rid = body.get("message"), body.get("suggestion"), body.get("request_id")
            err = DecenMindError(
                f"E_API{body['code']}",
                f"{what}: {message if isinstance(message, str) else 'refused'}",
                status=r.status,
                retryable=later,
                request_id=rid if isinstance(rid, str) else None,
                suggestion=hint if isinstance(hint, str) else "",
            )
        elif r.status == 200:
            err = DecenMindError("E_PROTOCOL", f"{what}: an answer that is not the API's", status=200)
        else:
            err = DecenMindError(f"E_HTTP{r.status}", f"{what}: answered {r.status}", status=r.status, retryable=later)
        return err

    def _json(self, path: str, body: Mapping[str, Any], timeout: float, idem: Optional[str] = None) -> "Flow[Any]":
        try:
            data = json.dumps(body, allow_nan=False).encode()
        except (TypeError, ValueError) as e:
            raise invalid(f"the body is not JSON: {e}") from e
        return (yield from self.call("POST", path, timeout=timeout, data=data, idem=idem))

    # ---------- account ----------

    def balance(self, timeout: float) -> "Flow[Balance]":
        return Balance.from_json((yield from self.call("GET", "/account/balance", timeout=timeout)))

    def usage(self, timeout: float) -> "Flow[List[Usage]]":
        d = yield from self.call("GET", "/account/usage", timeout=timeout)
        if not isinstance(d, list):
            raise DecenMindError("E_PROTOCOL", "the usage is not a list")
        return [Usage.from_json(x) for x in d]

    def usage_history(self, start: When, end: When, page_size: Optional[int], cursor: Optional[str], timeout: float) -> "Flow[UsagePage]":
        q: Dict[str, str] = {}
        for name, at in (("start_time", start), ("end_time", end)):
            if isinstance(at, datetime):
                if at.tzinfo is None:
                    raise invalid(f"{name} is a datetime with a time zone")
                at = at.isoformat()
            if at is not None:
                q[name] = at
        if page_size is not None:
            q["page_size"] = str(page_size)
        if cursor is not None:
            q["cursor"] = cursor
        d = yield from self.call("GET", "/account/usage/history" + ("?" + urllib.parse.urlencode(q) if q else ""), timeout=timeout)
        return UsagePage.from_json(d)

    def terms(self, timeout: float) -> "Flow[Terms]":
        return Terms.from_json((yield from self.call("GET", "/account/terms", timeout=timeout)))

    def accept_terms(self, version: str, timeout: float) -> "Flow[Terms]":
        return Terms.from_json((yield from self._json("/account/terms", {"version": version}, timeout)))

    # ---------- files ----------

    def _read(self, image: ImageInput) -> "Flow[bytes]":
        if isinstance(image, (bytes, bytearray, memoryview)):
            return bytes(image)
        if isinstance(image, (str, os.PathLike)):
            path = os.fspath(image)

            def read() -> bytes:
                try:
                    with open(path, "rb") as f:
                        return f.read(UPLOAD_MAX + 1)
                except (OSError, ValueError) as e:
                    raise invalid(f"{path}: {getattr(e, 'strerror', None) or e}") from e

            data: bytes = yield Block(read)
            return data
        opened = image
        if not hasattr(opened, "read"):
            raise invalid("an image is a path, bytes, or a file opened in binary mode")
        got: Any = yield Block(lambda: opened.read(UPLOAD_MAX + 1))
        if not isinstance(got, bytes):
            raise invalid("an image is a path, bytes, or a file opened in binary mode")
        return got

    def upload(self, image: ImageInput, timeout: float) -> "Flow[str]":
        data = yield from self._read(image)
        kind = check_image(data)
        boundary = secrets.token_hex(16)
        name = "image.png" if kind == "png" else "image.jpg"
        head = f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\nContent-Type: image/{kind}\r\n\r\n'
        body = head.encode() + data + f"\r\n--{boundary}--\r\n".encode()
        # One try may take the whole time: a large image on a slow line is not begun again after a minute.
        d = yield from self.call("POST", "/files", timeout=timeout, data=body, content_type=f"multipart/form-data; boundary={boundary}", attempt=timeout)
        if not isinstance(d, dict) or not isinstance(d.get("file_token"), str):
            raise DecenMindError("E_PROTOCOL", "an upload's answer without a file_token")
        token: str = d["file_token"]
        return token

    def presign(self, format: str, timeout: float) -> "Flow[Presigned]":
        d = yield from self._json("/files/presign", {"format": format}, timeout)
        if not isinstance(d, dict) or not isinstance(d.get("presigned_url"), str) or not isinstance(d.get("file_token"), str):
            raise DecenMindError("E_PROTOCOL", "a presign answer without a link or a file_token")
        ttl = d.get("expires_in")
        return Presigned(d["presigned_url"], d["file_token"], ttl if isinstance(ttl, int) else 0)

    def upload_to(self, link: Presigned, image: ImageInput, timeout: float) -> "Flow[str]":
        """One PUT: the link works once, so one whose answer was lost is not sent again."""
        data = yield from self._read(image)
        kind = check_image(data)
        self._safe_link(link.url)
        what = "PUT (upload link)"
        try:
            r: Response = yield Http(Request("PUT", link.url, {"Content-Type": f"image/{kind}", "User-Agent": self.agent}, data), timeout)
        except TooSlow as e:
            raise DecenMindError("E_DEADLINE", f"{what}: {e}", retryable=True) from e
        except (NoAnswer, TooLarge) as e:
            raise DecenMindError("E_NETWORK", f"{what}: {e}", retryable=True) from e
        if r.status != 200:
            raise self._refused(what, r, _parsed(r))
        return link.file_token

    def _safe_link(self, url: str) -> None:
        u, b = urllib.parse.urlsplit(url), urllib.parse.urlsplit(self.base)
        if u.scheme != "https" and (u.scheme, u.netloc) != (b.scheme, b.netloc):
            raise DecenMindError("E_PROTOCOL", "the API gave a link that is not https")

    @staticmethod
    def _known(image: ImageInput) -> Optional[str]:
        """What the API can read already."""
        if isinstance(image, str):
            if image.startswith("https://") or (_TOKEN.fullmatch(image) and not os.path.exists(image)):
                return image
            if "://" in image:
                raise invalid("an image URL is an https URL")
        return None

    @staticmethod
    def _views(views: Mapping[str, Any]) -> List[str]:
        unknown = [v for v in views if v not in VIEWS]
        if unknown:
            raise invalid(f"unknown view {unknown[0]}: {', '.join(VIEWS)}")
        names: List[str] = [v for v in VIEWS if views.get(v) is not None]
        if "front" not in names:
            raise invalid("the front view is needed")
        if len(names) > 3:
            raise invalid("one to three views: front and up to two more")
        return names

    def _source(self, image: ImageInput, end: float) -> "Flow[str]":
        known = self._known(image)
        if known is not None:
            return known
        return (yield from self.upload(image, max(LEAST, end - time.monotonic())))

    # ---------- tasks ----------

    def create(self, path: str, body: Mapping[str, Any], timeout: float, idem: Optional[str] = None) -> "Flow[str]":
        if not path.startswith("/"):
            raise invalid("the path begins with /, like /generation/image-to-model")
        if body.get("dry_run"):
            raise invalid("dry_run makes no task: use estimate")
        if idem is None:
            idem = str(uuid.uuid4())
        elif not _IDEM.fullmatch(idem):
            raise invalid("idempotency_key is 8 to 128 letters, digits and _ . : -")
        d = yield from self._json(path, body, timeout, idem)
        if not isinstance(d, dict) or not isinstance(d.get("task_id"), str):
            raise DecenMindError("E_PROTOCOL", "a create's answer without a task_id")
        tid: str = d["task_id"]
        return tid

    def estimate(
        self,
        image: Union[ImageInput, Mapping[str, ImageInput], None],
        task_id: Optional[str],
        texture: bool,
        model_seed: Optional[int],
        texture_seed: Optional[int],
        extra: Optional[Mapping[str, Any]],
        timeout: float,
    ) -> "Flow[Estimate]":
        if (image is None) == (task_id is None):
            raise invalid("an estimate is of an image (or views), or of a task_id to paint")
        o = self._options(texture if task_id is None else None, model_seed, texture_seed, extra)
        o["dry_run"] = True
        if task_id is not None:
            path, o["input"] = "/models/texture", self._id(task_id)
        elif isinstance(image, Mapping):
            path, o["inputs"] = "/generation/multiview-to-model", []
            for v in self._views(image):
                o["inputs"].append({v: (yield from self._checked(image[v], v))})
        else:
            assert image is not None
            path, o["input"] = "/generation/image-to-model", (yield from self._checked(image, "front"))
        return Estimate.from_json((yield from self._json(path, o, timeout)))

    def _checked(self, image: ImageInput, name: str) -> "Flow[str]":
        """An image for an estimate: one of this computer is checked and not sent; a URL in its place is not read."""
        known = self._known(image)
        if known is not None:
            return known
        check_image((yield from self._read(image)))
        return f"https://decenmind.ai/{name}.png"

    @staticmethod
    def _options(texture: Optional[bool], model_seed: Optional[int], texture_seed: Optional[int], extra: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
        o: Dict[str, Any] = dict(extra or {})
        for name, seed in (("model_seed", model_seed), ("texture_seed", texture_seed)):
            if seed is None:
                continue
            if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed < 2**31:
                raise invalid(f"{name} is an integer 0 .. 2^31-1")
            o[name] = seed
        if texture is not None:
            o["texture"] = bool(texture)
        return o

    def image_to_model(
        self, image: ImageInput, texture: bool, model_seed: Optional[int], texture_seed: Optional[int], extra: Optional[Mapping[str, Any]], timeout: float
    ) -> "Flow[str]":
        end = time.monotonic() + timeout
        o = self._options(texture, model_seed, texture_seed, extra)
        o["input"] = yield from self._source(image, end)
        return (yield from self.create("/generation/image-to-model", o, max(LEAST, end - time.monotonic())))

    def multiview_to_model(
        self, views: Mapping[str, ImageInput], texture: bool, model_seed: Optional[int], texture_seed: Optional[int], extra: Optional[Mapping[str, Any]], timeout: float
    ) -> "Flow[str]":
        end = time.monotonic() + timeout
        names = self._views(views)
        o = self._options(texture, model_seed, texture_seed, extra)
        inputs: List[Dict[str, str]] = []
        for v in names:
            inputs.append({v: (yield from self._source(views[v], end))})
        o["inputs"] = inputs
        return (yield from self.create("/generation/multiview-to-model", o, max(LEAST, end - time.monotonic())))

    def texture_model(self, task_id: str, texture_seed: Optional[int], extra: Optional[Mapping[str, Any]], timeout: float) -> "Flow[str]":
        o = self._options(None, None, texture_seed, extra)
        o["input"] = self._id(task_id)
        return (yield from self.create("/models/texture", o, timeout))

    @staticmethod
    def _id(task_id: str) -> str:
        if not isinstance(task_id, str) or not _UUID.fullmatch(task_id):
            raise invalid(f"not a task id: {task_id!r}")
        return task_id

    def task(self, task_id: str, timeout: float) -> "Flow[Task]":
        t = Task.from_json((yield from self.call("GET", f"/tasks/{self._id(task_id)}", timeout=timeout)))
        if t.id != task_id:
            raise DecenMindError("E_PROTOCOL", "the API answered another task", task_id=task_id)
        return t

    def tasks(self, task_ids: Sequence[str], timeout: float) -> "Flow[TaskList]":
        end = time.monotonic() + timeout
        ids = list(dict.fromkeys(self._id(t) for t in task_ids))
        found: Dict[str, Task] = {}
        missed: List[str] = []
        for i in range(0, len(ids), 100):
            d = yield from self._json("/tasks/list", {"task_ids": ids[i : i + 100]}, max(LEAST, end - time.monotonic()))
            rows = d.get("tasks") if isinstance(d, dict) else None
            if not isinstance(rows, dict):
                raise DecenMindError("E_PROTOCOL", "a batch answer without its tasks")
            for tid, row in rows.items():
                found[tid] = Task.from_json(row)
            missed += [str(x) for x in d.get("missed") or []]
        return TaskList(found, missed)

    def cancel(self, task_id: str, timeout: float) -> "Flow[Task]":
        return Task.from_json((yield from self.call("POST", f"/tasks/{self._id(task_id)}/cancel", timeout=timeout)))

    def wait(self, task_id: str, timeout: float, poll: float, on_update: Optional[Callable[[Task], Any]]) -> "Flow[Task]":
        end = time.monotonic() + timeout
        self._id(task_id)
        if poll <= 0:
            raise invalid("poll is more than 0 seconds")
        seen: Optional[Task] = None
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise DecenMindError("E_DEADLINE", f"task {task_id} has not ended in {timeout:g} s; it goes on", retryable=True, task_id=task_id, task=seen)
            t: Optional[Task] = None
            try:
                t = yield from self.task(task_id, min(left, self.attempt))
            except DecenMindError as e:
                # The API not reachable for a while is not the task's end; anything it says of the task is.
                if not e.retryable:
                    e.task_id = task_id
                    raise
            if t is not None:
                seen = t
                if on_update is not None:
                    yield Tell(on_update, t)
                if t.status == "success":
                    return t
                if t.done:
                    code = "E_CANCELLED" if t.status == "cancelled" else f"E_TASK{t.error_code if t.error_code is not None else ''}"
                    raise DecenMindError(code, f"task {task_id} {t.status}: {t.error_message or 'no reason given'}", task_id=task_id, task=t)
            yield Sleep(max(0.0, min(poll, end - time.monotonic())))

    def model(self, task: Union[Task, str], name: ModelName, timeout: float, max_bytes: int) -> "Flow[bytes]":
        end = time.monotonic() + timeout
        if name not in ("model", "base_model"):
            raise invalid("a model is 'model' or 'base_model'")
        t = task if isinstance(task, Task) else (yield from self.task(task, timeout))
        fresh = not isinstance(task, Task)
        pause, cut = 0.5, 0
        while True:
            url = t.model_url if name == "model" else t.base_model_url
            if t.status != "success" or not url:
                why = f"it is {t.status}" if t.status != "success" else "its files are past the time they are kept" if t.files_deleted else f"it has no {name}"
                raise DecenMindError("E_NOMODEL", f"task {t.id} has no model to give: {why}", task_id=t.id)
            self._safe_link(url)
            left = end - time.monotonic()
            if left <= 0:
                raise DecenMindError("E_DEADLINE", f"the model of task {t.id}: {timeout:g} s passed", retryable=True, task_id=t.id)
            try:
                # No Authorization: the link is its own key, and may lead to another host.
                r: Response = yield Http(Request("GET", url, {"User-Agent": self.agent}, None, max_bytes), left)
            except TooSlow as e:
                raise DecenMindError("E_DEADLINE", f"the model of task {t.id}: {e}", retryable=True, task_id=t.id) from e
            except NoAnswer as e:
                err = DecenMindError("E_NETWORK", f"the model of task {t.id}: {e}", retryable=True, task_id=t.id)
            except TooLarge as e:
                raise DecenMindError("E_INVALID", f"the model of task {t.id}: {e}", task_id=t.id) from e
            else:
                if r.status == 200:
                    if whole_glb(r.body):
                        return r.body
                    cut += 1
                    err = DecenMindError("E_BADOUTPUT", f"the model of task {t.id} is not a whole GLB", retryable=True, task_id=t.id)
                    if cut >= 3:
                        raise err
                elif r.status in (401, 403) and not fresh:
                    # The link is past its hour: the task, read again, has a new one.
                    t, fresh = (yield from self.task(t.id, max(LEAST, end - time.monotonic()))), True
                    continue
                else:
                    err = self._refused(f"the model of task {t.id}", r, _parsed(r))
                    err.task_id = t.id
                    if not err.retryable:
                        raise err
            if time.monotonic() + pause >= end:
                raise err
            yield Sleep(pause)
            pause = min(8.0, pause * 2)

    def download(self, task: Union[Task, str], path: "Union[str, os.PathLike[str]]", name: ModelName, timeout: float, max_bytes: int, overwrite: bool) -> "Flow[Path]":
        p = Path(path)
        yield Block(lambda: free(p, overwrite))
        data = yield from self.model(task, name, timeout, max_bytes)
        yield Block(lambda: write_whole(p, data, overwrite))
        return p

    def make(
        self,
        image: Union[ImageInput, Mapping[str, ImageInput]],
        path: "Union[str, os.PathLike[str]]",
        texture: bool,
        model_seed: Optional[int],
        texture_seed: Optional[int],
        timeout: float,
        poll: float,
        on_update: Optional[Callable[[Task], Any]],
        overwrite: bool,
    ) -> "Flow[Task]":
        end = time.monotonic() + timeout
        p = Path(path)

        def room() -> None:
            if not p.parent.is_dir():
                raise invalid(f"no folder {p.parent} to write the model to")
            free(p, overwrite)

        # Before the task costs anything.
        yield Block(room)
        first = min(timeout, 300.0)
        if isinstance(image, Mapping):
            tid = yield from self.multiview_to_model(image, texture, model_seed, texture_seed, None, first)
        else:
            tid = yield from self.image_to_model(image, texture, model_seed, texture_seed, None, first)
        t = yield from self.wait(tid, max(LEAST, end - time.monotonic()), poll, on_update)
        yield from self.download(t, p, "model", max(LEAST, min(300.0, end - time.monotonic())), MODEL_MAX, overwrite)
        return t
