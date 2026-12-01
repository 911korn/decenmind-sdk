"""Every test runs on the sync and on the async client, against a played server (played.py). No dependency:
python -m unittest discover -s tests
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import hashlib
import hmac
import importlib.util
import inspect
import io
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
if not os.environ.get("DECENMIND_TEST_INSTALLED"):
    sys.path.insert(0, str(HERE.parent / "src"))

import decenmind  # noqa: E402
from decenmind import AsyncClient, Client, DecenMindError, Task, engine  # noqa: E402
from played import HOST, JPEG, KEY, PNG, Played, answer, cut, drip, drop, glb, hang, refuse  # noqa: E402

#: A reserved test address that nothing answers (a connect to it hangs).
UNROUTABLE = ".".join(("192", "0", "2", "1"))
TASK = r"/v3/tasks/[0-9a-f-]{36}"
IMAGE = "/v3/generation/image-to-model"


class Base(unittest.TestCase):
    kind: Any = Client

    @classmethod
    def setUpClass(cls) -> None:
        if cls is Base:
            raise unittest.SkipTest("the list of tests")

    def setUp(self) -> None:
        self.s = Played()
        self.addCleanup(self.s.stop)
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory())) if hasattr(self, "enterContext") else Path(tempfile.mkdtemp())
        # A proxy of the machine plays no part here.
        env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
        p = mock.patch.dict(os.environ, {**env, "NO_PROXY": "*", "HOME": str(self.dir), "USERPROFILE": str(self.dir)}, clear=True)
        p.start()
        self.addCleanup(p.stop)
        self.c = self.client()

    def client(self, **o: Any) -> Any:
        return self.kind(KEY, **{"base": self.s.base, **o})

    def do(self, name: str, /, *a: Any, c: Any = None, **k: Any) -> Any:
        r = getattr(c or self.c, name)(*a, **k)
        return asyncio.run(_await(r)) if inspect.isawaitable(r) else r

    def fails(self, code: str, name: str, /, *a: Any, c: Any = None, **k: Any) -> DecenMindError:
        with self.assertRaises(DecenMindError) as e:
            self.do(name, *a, c=c, **k)
        self.assertEqual(e.exception.code, code, str(e.exception))
        return e.exception

    def task_id(self, *script: Dict[str, Any]) -> str:
        if script:
            self.s.script = list(script)
        tid: str = self.do("image_to_model", PNG)
        return tid

    # ---------- the way it is meant to go ----------

    def test_make(self) -> None:
        src, out = self.dir / "in.png", self.dir / "out.glb"
        src.write_bytes(PNG)
        seen: List[Any] = []
        t = self.do("make", src, out, model_seed=7, poll=0.05, on_update=lambda t: seen.append((t.status, t.progress, t.stage)))
        self.assertEqual(out.read_bytes(), self.s.model)
        self.assertEqual([p.name for p in self.dir.iterdir() if p.suffix != ".png"], ["out.glb"])
        self.assertEqual(seen, [("queued", 0.0, None), ("running", 40.0, "shape"), ("success", 100.0, "shape")])
        self.assertEqual((t.status, t.credits_consumed, t.type), ("success", 3.0, "image_to_model"))
        given = self.s.tasks_[t.id]["given"]
        self.assertEqual((given["model_seed"], given["texture"], self.s.files[given["input"]]), (7, True, PNG))
        self.assertNotIn("texture_seed", given)

    def test_make_views(self) -> None:
        out = self.dir / "out.glb"
        t = self.do("make", {"back": JPEG, "front": PNG}, out, texture=False, poll=0.05)
        self.assertEqual(t.type, "multiview_to_model")
        self.assertEqual([next(iter(x)) for x in self.s.tasks_[t.id]["given"]["inputs"]], ["front", "back"])
        self.assertIs(self.s.tasks_[t.id]["given"]["texture"], False)
        self.assertEqual(out.read_bytes(), self.s.model)

    def test_image_inputs(self) -> None:
        p = self.dir / "a.jpg"
        p.write_bytes(JPEG)
        for x, want in ((p, JPEG), (str(p), JPEG), (PNG, PNG), (bytearray(PNG), PNG), (memoryview(PNG), PNG), (io.BytesIO(PNG), PNG)):
            t = self.do("image_to_model", x)
            self.assertEqual(self.s.files[self.s.tasks_[t]["given"]["input"]], want)
        n = self.s.count("POST", "/v3/files")
        token = self.do("upload", PNG)
        for x in (token, "https://example.com/a.png"):
            t = self.do("image_to_model", x)
            self.assertEqual(self.s.tasks_[t]["given"]["input"], x)
        self.assertEqual(self.s.count("POST", "/v3/files"), n + 1)

    def test_presign(self) -> None:
        link = self.do("presign", "png")
        self.assertEqual(link.expires_in, 3600)
        self.assertNotIn("s=y", repr(link))
        self.assertEqual(self.do("upload_to", link, PNG), link.file_token)
        self.assertEqual(self.s.files[link.file_token], PNG)
        # The link carries its own right: the key is not sent with it.
        self.assertEqual([a for m, _, a, _ in self.s.seen if m == "PUT"], [None])
        self.fails("E_API1004", "upload_to", link, PNG)
        self.fails("E_API2004", "presign", "webp")

    def test_texture_and_base_model(self) -> None:
        tid = self.task_id({"status": "success"})
        t = self.do("wait", tid, poll=0.05)
        self.assertEqual(self.do("model", t, name="base_model"), self.s.base_model)
        t2 = self.do("texture_model", tid, texture_seed=0)
        self.assertEqual(self.s.tasks_[t2]["given"], {"texture_seed": 0, "input": tid})

    def test_tasks(self) -> None:
        a, b = self.task_id(), self.task_id()
        other = str(uuid.uuid4())
        r = self.do("tasks", [a, other, b, a])
        self.assertEqual((sorted(r.tasks), r.missed), (sorted([a, b]), [other]))
        many = [str(uuid.uuid4()) for _ in range(230)]
        r = self.do("tasks", many)
        self.assertEqual((r.tasks, r.missed), ({}, many))
        self.assertEqual(self.s.count("POST", "/v3/tasks/list"), 4)
        self.assertEqual(self.do("tasks", []).missed, [])

    def test_account(self) -> None:
        b = self.do("balance")
        self.assertEqual((b.balance, b.frozen), (12.5, 2.0))
        t = self.task_id()
        self.assertEqual([(u.task_id, u.credits_consumed) for u in self.do("usage")], [(t, 3.0)])

    def test_cancel(self) -> None:
        t = self.task_id()
        self.assertEqual(self.do("cancel", t).status, "cancelled")
        e = self.fails("E_CANCELLED", "wait", t)
        self.assertEqual((e.task_id, e.task and e.task.status), (t, "cancelled"))

    def test_ignored_and_refused_parameters(self) -> None:
        t = self.do("image_to_model", PNG, extra={"quality": "high"})
        self.assertEqual(self.do("task", t).ignored, ("quality",))
        self.fails("E_API1004", "image_to_model", PNG, extra={"face_limit": 5})
        self.fails("E_API2002", "create", "/models/convert", {"input": t})

    # ---------- what must not go wrong ----------

    def test_failed_task(self) -> None:
        t = self.task_id({"status": "running"}, {"status": "failed", "error_code": 3001, "error_message": "a deadline passed"})
        e = self.fails("E_TASK3001", "wait", t, poll=0.05)
        self.assertIn("a deadline passed", str(e))
        self.assertFalse(e.retryable)
        self.fails("E_NOMODEL", "model", t)

    def test_error_fields(self) -> None:
        self.s.fault("/v3/account/balance", refuse(400, 1004, "bad", None))
        e = self.fails("E_API1004", "balance")
        self.assertEqual((e.status, e.retryable, e.request_id, e.suggestion), (400, False, "req-1", "advice"))

    def test_wrong_key_is_not_retried_and_not_shown(self) -> None:
        bad = "dmk_" + "secret77" * 4
        c = self.client()
        c = self.kind(bad, base=self.s.base)
        e = self.fails("E_API2", "balance", c=c)
        self.assertEqual((e.status, len(self.s.seen)), (401, 1))
        self.assertNotIn("secret77", repr(c) + str(e) + repr(e) + repr(vars(e)))

    def test_reads_are_tried_again(self) -> None:
        for f in (answer(503, b"<html>"), drop, refuse(429, 1007, "slow", {"Retry-After": "1"}), refuse(500, 1000)):
            self.s.seen.clear()
            self.s.fault("/v3/account/balance", f)
            t0 = time.monotonic()
            self.assertEqual(self.do("balance").balance, 12.5)
            self.assertEqual(len(self.s.seen), 2)
            if f is not drop:
                self.assertGreater(time.monotonic() - t0, 0.4)

    def test_retry_after_past_the_time_is_said_at_once(self) -> None:
        self.s.fault("/v3/account/balance", refuse(429, 1007, "slow", {"Retry-After": "600"}))
        t0 = time.monotonic()
        e = self.fails("E_API1007", "balance", timeout=10)
        self.assertTrue(e.retryable)
        self.assertLess(time.monotonic() - t0, 3)

    def test_a_create_whose_answer_was_lost_is_one_task(self) -> None:
        token = self.do("upload", PNG)

        def lost(h: Any) -> bool:
            # Taken, and its answer lost.
            with self.s.lock:
                real, h.ok = h.ok, lambda d: None
                h.create(self.s, IMAGE, json.loads(self.s.seen[-1][3]), self.s.seen[-1][3])
                h.ok = real
            return drop(h)

        for f in (lost, drop, refuse(500, 1000), answer(502, b"gateway")):
            self.s.tasks_.clear()
            self.s.keys.clear()
            self.s.fault(IMAGE, f)
            t = self.do("image_to_model", token, timeout=10)
            self.assertEqual(list(self.s.tasks_), [t])
            self.assertEqual(len(self.s.keys), 2)
            self.assertEqual(len(set(self.s.keys)), 1)
            self.assertRegex(self.s.keys[0] or "", r"^[\w.:-]{8,128}$")
        # Another call is another task.
        self.assertNotEqual(self.do("image_to_model", token), t)

    def test_an_idempotency_key_of_ones_own(self) -> None:
        body = {"input": self.do("upload", PNG)}
        path = "/generation/image-to-model"
        t = self.do("create", path, body, idempotency_key="order-1234")
        self.assertEqual(self.do("create", path, body, idempotency_key="order-1234"), t)
        e = self.fails("E_API4090", "create", path, {**body, "texture": False}, idempotency_key="order-1234")
        self.assertEqual((e.status, e.retryable), (409, False))
        for bad in ("", "short", "a b c d e", "x" * 129, "order-1234\n"):
            self.fails("E_INVALID", "create", path, body, idempotency_key=bad)
        self.fails("E_INVALID", "create", path, {**body, "dry_run": True})

    def test_estimate(self) -> None:
        e = self.do("estimate", PNG)
        self.assertEqual((e.cost, e.stages, e.free, e.affordable, e.input_read), (286.0, (("shape", 216.0), ("paint", 70.0)), 12.5, False, False))
        self.assertEqual(self.do("estimate", {"front": PNG, "back": JPEG}, texture=False).cost, 216.0)
        # Nothing was sent of a picture, and nothing was made.
        self.assertEqual((self.s.count("POST", "/v3/files"), self.s.tasks_, set(self.s.keys)), (0, {}, {None}))
        self.assertTrue(self.do("estimate", self.do("upload", PNG)).input_read)
        self.assertEqual(self.do("estimate", task_id=self.task_id()).cost, 70.0)
        n = len(self.s.seen)
        for a in ((), (b"GIF89a",), (PNG, "x")):
            self.fails("E_INVALID", "estimate", *a[:1], **({"task_id": a[1]} if len(a) > 1 else {}))
        self.fails("E_INVALID", "estimate", {"left": PNG})
        self.assertEqual(len(self.s.seen), n)
        self.s.fault(IMAGE, answer(200, {"code": 0, "data": {"task_id": str(uuid.uuid4())}}))
        self.fails("E_PROTOCOL", "estimate", PNG)

    def test_terms(self) -> None:
        self.s.accepted = None
        e = self.fails("E_API2006", "upload", PNG)
        self.assertEqual((e.status, e.retryable), (403, False))
        t = self.do("terms")
        self.assertEqual((t.version, t.url, t.provider, t.accepted, t.accepted_version), ("t-1", "https://example.com/terms", "Played Co.", False, None))
        self.fails("E_API1004", "accept_terms", "t-0")
        self.assertTrue(self.do("accept_terms", t.version).accepted)
        self.do("upload", PNG)

    def test_usage_history(self) -> None:
        ids = [self.task_id() for _ in range(5)]
        got, cursor = [], None
        while True:
            p = self.do("usage_history", page_size=2, cursor=cursor)
            got += [u.task_id for u in p.items]
            cursor = p.next_cursor
            if cursor is None:
                break
        self.assertEqual(got, ids)
        self.assertTrue(p.items[0].completed_at)
        at = datetime(2026, 11, 30, 9, tzinfo=timezone(timedelta(hours=7)))
        self.do("usage_history", start_time=at, end_time="2026-11-30T12:00:00Z")
        self.assertEqual(self.s.asked, {"start_time": "2026-11-30T09:00:00+07:00", "end_time": "2026-11-30T12:00:00Z"})
        self.fails("E_INVALID", "usage_history", start_time=datetime(2026, 11, 30))
        for d in ([], {}, {"items": [1]}):
            self.s.fault("/v3/account/usage/history", answer(200, {"code": 0, "data": d}))
            self.fails("E_PROTOCOL", "usage_history")

    def test_a_closed_place(self) -> None:
        t = self.do("wait", self.task_id({"status": "success"}), poll=0.05)
        self.s.fault("/v3/download/.*", refuse(451, 4510, "E_PLACE"))
        e = self.fails("E_API4510", "model", t)
        self.assertEqual((e.status, e.retryable, e.task_id), (451, False, t.id))

    def test_where_a_model_is_from(self) -> None:
        t = self.do("wait", self.task_id({"status": "success"}), poll=0.05)
        self.assertEqual((t.ai_generated, t.licence_url), (True, "https://example.com/licence"))

    def test_a_kept_key(self) -> None:
        (self.dir / ".decenmind").mkdir()
        (self.dir / ".decenmind" / "api-key").write_text(KEY + "\n")
        with mock.patch.dict(os.environ, {"DECENMIND_API_BASE": self.s.base}):
            self.assertEqual(self.do("balance", c=self.kind()).balance, 12.5)
        with self.assertRaises(DecenMindError):
            self.kind("")

    def test_make_keeps_a_file_that_exists(self) -> None:
        out = self.dir / "m.glb"
        out.write_bytes(b"old")
        self.fails("E_INVALID", "make", PNG, out)
        self.assertEqual((self.s.seen, out.read_bytes()), ([], b"old"))
        self.do("make", PNG, out, overwrite=True, poll=0.05)
        self.assertEqual(out.read_bytes(), self.s.model)

    def test_into_a_project(self) -> None:
        g = self.dir / "game"
        g.mkdir()
        (g / "project.godot").write_text("")
        path = engine.target(g, "oak_chair")
        self.assertEqual(path, g.resolve() / "decenmind" / "oak_chair.glb")
        t = self.do("make", PNG, path, poll=0.05)
        n = json.loads(engine.note(path, t).read_text())
        self.assertEqual((n["task_id"], n["ai_generated"], n["licence_url"]), (t.id, True, "https://example.com/licence"))
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["oak_chair.decenmind.json", "oak_chair.glb"])

    def test_a_create_refused_for_now_is_sent_again(self) -> None:
        token = self.do("upload", PNG)
        self.s.fault(IMAGE, refuse(429, 2000, "busy", {"Retry-After": "1"}))
        self.do("image_to_model", token)
        self.assertEqual(self.s.count("POST", IMAGE), 2)
        self.assertEqual(len(self.s.tasks_), 1)

    def test_a_create_that_never_left_is_tried_again(self) -> None:
        with socket.socket() as x:
            x.bind((HOST, 0))
            port = x.getsockname()[1]
        c = self.client(base=f"http://{HOST}:{port}/v3")
        e = self.fails("E_NETWORK", "image_to_model", "file_abc", c=c, timeout=8)
        self.assertTrue(e.retryable)

    def test_every_call_ends_by_its_time(self) -> None:
        for f in (hang(6), drip(6)):
            self.s.fault("/v3/account/balance", f)
            t0 = time.monotonic()
            self.fails("E_DEADLINE", "balance", timeout=1)
            self.assertLess(time.monotonic() - t0, 2.5)
        t = self.do("wait", self.task_id({"status": "success"}), poll=0.05)
        self.s.fault("/v3/download/.*", drip(6))
        t0 = time.monotonic()
        e = self.fails("E_DEADLINE", "model", t, timeout=1)
        self.assertEqual(e.task_id, t.id)
        self.assertLess(time.monotonic() - t0, 2.5)

    def test_a_lookup_that_hangs_ends_by_its_time(self) -> None:
        real = socket.getaddrinfo

        def slow(host: Any, *a: Any, **k: Any) -> Any:
            if host == "slow.test":
                time.sleep(4)
            return real(HOST, *a, **k)

        with mock.patch("decenmind._http.socket.getaddrinfo", slow):
            c = self.client(base="https://slow.test/v3")
            t0 = time.monotonic()
            self.fails("E_DEADLINE", "balance", c=c, timeout=1)
            self.assertLess(time.monotonic() - t0, 2)

    def test_the_next_address_is_tried(self) -> None:
        real = socket.getaddrinfo
        dead = (socket.AF_INET, socket.SOCK_STREAM, 0, "", (UNROUTABLE, 9))

        def two(host: Any, port: Any, *a: Any, **k: Any) -> Any:
            return [dead, *real(HOST, port, *a, **k)]

        with mock.patch("decenmind._http.socket.getaddrinfo", two):
            t0 = time.monotonic()
            self.assertEqual(self.do("balance", timeout=3).balance, 12.5)
            self.assertLess(time.monotonic() - t0, 3)

    def test_make_ends_by_its_time(self) -> None:
        self.s.script = [{"status": "success"}]
        self.s.fault("/v3/download/.*", hang(8))
        t0 = time.monotonic()
        e = self.fails("E_DEADLINE", "make", PNG, self.dir / "m.glb", timeout=2, poll=0.05)
        self.assertLess(time.monotonic() - t0, 4)
        self.assertEqual([e.task_id], list(self.s.tasks_))

    def test_wait_ends_by_its_time_and_the_task_goes_on(self) -> None:
        t = self.task_id({"status": "running"})
        t0 = time.monotonic()
        e = self.fails("E_DEADLINE", "wait", t, timeout=1, poll=0.2)
        self.assertEqual((e.task_id, e.retryable, e.task and e.task.status), (t, True, "running"))
        self.assertLess(time.monotonic() - t0, 2.5)
        self.assertEqual(self.s.tasks_[t]["status"], "running")

    def test_wait_outlives_an_outage(self) -> None:
        t = self.task_id({"status": "success"})
        self.s.fault(TASK, answer(503, b""), 1)
        self.s.fault(TASK, drop, 1)
        self.s.fault(TASK, hang(0.8), 1)
        c = self.client(attempt=0.3)
        self.assertEqual(self.do("wait", t, c=c, timeout=20, poll=0.1).status, "success")

    def test_wait_ends_at_once_when_the_task_is_not_known(self) -> None:
        e = self.fails("E_API2001", "wait", str(uuid.uuid4()))
        self.assertEqual((e.status, len(self.s.seen)), (404, 1))

    def test_a_status_added_later_is_waited_on(self) -> None:
        t = self.task_id({"status": "paused"}, {"status": "success"})
        self.assertEqual(self.do("wait", t, poll=0.05).status, "success")

    def test_a_cut_or_wrong_model_is_never_handed_out(self) -> None:
        t = self.do("wait", self.task_id({"status": "success"}), poll=0.05)
        m = self.s.model
        path = "/v3/download/.*"
        for f in (cut(m[:-4], len(m)), cut(m[:-4], len(m) - 4), answer(200, b"<html>not a model</html>")):
            self.s.fault(path, f)
            self.assertEqual(self.do("model", t), m)
        self.s.fault(path, answer(200, m + b"x"), 3)
        out = self.dir / "m.glb"
        self.fails("E_BADOUTPUT", "download", t, out)
        self.assertEqual(list(self.dir.iterdir()), [])
        self.fails("E_INVALID", "model", t, max_bytes=50)

    def test_an_old_file_stays_until_the_new_one_is_whole(self) -> None:
        t = self.do("wait", self.task_id({"status": "success"}), poll=0.05)
        out = self.dir / "m.glb"
        out.write_bytes(b"old")
        self.s.fault("/v3/download/.*", answer(404, b""))
        self.fails("E_INVALID", "download", t, out)
        self.assertEqual(self.s.count("GET", "/v3/download/.*"), 0)
        self.fails("E_HTTP404", "download", t, out, overwrite=True)
        self.assertEqual(out.read_bytes(), b"old")
        self.do("download", t, out, overwrite=True)
        self.assertEqual(out.read_bytes(), self.s.model)

    def test_an_expired_link_is_read_again(self) -> None:
        t = self.do("wait", self.task_id({"status": "success"}), poll=0.05)
        self.s.link_ok = False
        self.s.tasks_[t.id]["reads"] = 3
        self.assertEqual(self.do("model", t), self.s.model)
        # And once only: a link that is refused when it is fresh is an answer.
        self.s.fault("/v3/download/.*", answer(403, b""), 2)
        self.assertEqual(self.fails("E_HTTP403", "model", t).status, 403)

    def test_deleted_files(self) -> None:
        t = self.task_id({"status": "success", "files_deleted": True})
        self.assertTrue(self.do("task", t).files_deleted)
        self.assertIn("past the time", str(self.fails("E_NOMODEL", "model", t)))
        self.s.tasks_[t]["files_deleted"] = False
        self.s.tasks_[t]["given"]["texture"] = False
        self.fails("E_NOMODEL", "model", t, name="base_model")

    def test_the_key_is_not_sent_with_a_download(self) -> None:
        t = self.task_id({"status": "success"})
        self.do("model", t)
        self.assertEqual([a for _, p, a, _ in self.s.seen if "/download/" in p], [None])

    def test_redirects_are_not_followed(self) -> None:
        with Other() as o:
            self.s.fault("/v3/account/balance", answer(302, b"", {"Location": o.base + "/account/balance"}))
            self.fails("E_HTTP302", "balance")
            self.assertEqual(o.seen, [])

    def test_a_link_that_is_not_https_is_refused(self) -> None:
        t = Task("x", "image_to_model", "success", 100.0, model_url="http://example.com/a.glb")
        self.fails("E_PROTOCOL", "model", t)
        self.fails("E_PROTOCOL", "model", Task("x", "", "success", 100.0, model_url="file:///etc/hosts"))

    def test_answers_that_are_not_the_apis(self) -> None:
        for b in (b"", b"hello", b"[]", b"null", {"code": 0}, {"code": 0, "data": None}, {"code": 0, "data": {"balance": True}}, {"data": {}}):
            self.s.fault("/v3/account/balance", answer(200, b))
            self.fails("E_PROTOCOL", "balance")
        t = self.task_id()
        for d in (None, [], {}, {"task_id": t}, {"task_id": 5, "status": "success"}, {"task_id": str(uuid.uuid4()), "status": "success"}):
            self.s.fault(TASK, answer(200, {"code": 0, "data": d}))
            self.fails("E_PROTOCOL", "task", t)
        self.s.fault("/v3/account/balance", answer(200, b" " * (5 << 20)))
        self.fails("E_PROTOCOL", "balance")

    def test_checked_before_anything_is_sent(self) -> None:
        big = PNG + b"x" * 8_000_000
        for a in (b"", b"GIF89a", big, self.dir / "none.png", "http://example.com/a.png", "ftp://x/a.png", io.StringIO("text"), 5):
            self.fails("E_INVALID", "image_to_model", a)
        self.fails("E_INVALID", "image_to_model", PNG, model_seed=-1)
        self.fails("E_INVALID", "image_to_model", PNG, model_seed=2**31)
        self.fails("E_INVALID", "image_to_model", PNG, texture_seed=True)
        self.fails("E_INVALID", "image_to_model", "file_a", extra={"x": float("nan")})
        for v in ({}, {"back": PNG}, {"front": PNG, "top": PNG}, {"front": PNG, "left": PNG, "back": PNG, "right": PNG}):
            self.fails("E_INVALID", "multiview_to_model", v)
        for t in ("", "x", "../account/balance", str(uuid.uuid4()) + "/cancel", 5):
            self.fails("E_INVALID", "task", t)
            self.fails("E_INVALID", "wait", t)
            self.fails("E_INVALID", "texture_model", t)
            self.fails("E_INVALID", "tasks", [t])
        self.fails("E_INVALID", "make", PNG, self.dir / "no" / "folder" / "a.glb")
        self.fails("E_INVALID", "create", "generation/image-to-model", {})
        self.fails("E_INVALID", "model", str(uuid.uuid4()), name="other")
        self.assertEqual(self.s.seen, [])

    def test_the_size_of_a_picture(self) -> None:
        def png(w: int, h: int) -> bytes:
            return PNG[:16] + struct.pack(">II", w, h) + PNG[24:]

        def jpeg(w: int, h: int, before: bytes = b"") -> bytes:
            return b"\xff\xd8" + before + b"\xff\xc2" + struct.pack(">HBHH", 17, 8, h, w) + b"j" * 40

        table = b"\xff\xc4" + struct.pack(">H", 5) + b"\x10\x00\x10"
        for good in (png(4096, 1), jpeg(1, 4096), jpeg(64, 64, table), jpeg(64, 64, b"\xff\xff\xd0")):
            self.do("upload", good)
        n = len(self.s.seen)
        for bad in (png(4097, 1), png(1, 4097), png(0, 0), PNG[:20], jpeg(4097, 1), jpeg(1, 5000, table), jpeg(0, 0), b"\xff\xd8\xff\xe0" + b"j" * 64, b"\xff\xd8\xff"):
            self.fails("E_INVALID", "upload", bad)
            self.fails("E_INVALID", "estimate", bad)
        self.assertEqual(len(self.s.seen), n)

    def test_a_host_that_cannot_be(self) -> None:
        for h in ("a" * 70 + ".test", "a..test"):
            c = self.client(base=f"https://{h}/v3")
            self.assertTrue(self.fails("E_NETWORK", "balance", c=c, timeout=0.4).retryable)

    def test_key_and_base(self) -> None:
        for k, b in (("", None), ("a b", None), ("k\r\nX: y", None), ("é", None), (KEY, "http://example.com/v3"), (KEY, "example.com"), (KEY, "https://u:x@" + "example.com/v3"), (KEY, "https://example.com/v3?x=1")):
            with self.assertRaises(DecenMindError) as e:
                self.kind(k, base=b)
            self.assertEqual(e.exception.code, "E_INVALID")
        with mock.patch.dict(os.environ, {"DECENMIND_API_KEY": f" {KEY}\n", "DECENMIND_API_BASE": self.s.base + "/"}):
            self.assertEqual(self.do("balance", c=self.kind()).balance, 12.5)

    def test_an_upload_refused_before_it_is_read(self) -> None:
        def early(h: Any) -> bool:
            h.reply(400, {"code": 1004, "status": "error", "message": "too large"})
            h.close_connection = True
            return True

        self.s.fault("/v3/files", early)
        self.fails("E_API1004", "upload", PNG)

    def test_a_tls_handshake_that_hangs_ends_by_its_time(self) -> None:
        with socket.create_server((HOST, 0)) as x:
            c = self.client(base=f"https://{HOST}:{x.getsockname()[1]}/v3")
            t0 = time.monotonic()
            self.fails("E_DEADLINE", "balance", c=c, timeout=1)
            self.assertLess(time.monotonic() - t0, 2.5)

    def test_a_large_upload_to_a_server_that_stops_and_goes(self) -> None:
        data = PNG + bytes(range(256)) * 31_000
        with Slow() as o:
            self.assertEqual(self.do("upload", data, c=self.client(base=o.base), timeout=60), "file_slow")
            self.assertIn(data, o.body)
            self.assertEqual(o.requests, 1)

    def test_a_large_body_whose_answer_closes_the_connection(self) -> None:
        big = glb(b"x" * 3_000_000)

        def f(h: Any) -> bool:
            h.send_response(200)
            h.send_header("Content-Length", str(len(big)))
            h.send_header("Connection", "close")
            h.end_headers()
            for i in range(0, len(big), 1_000_000):
                h.wfile.write(big[i : i + 1_000_000])
                h.wfile.flush()
                time.sleep(0.05)
            return True

        t = self.do("wait", self.task_id({"status": "success"}), poll=0.05)
        self.s.fault("/v3/download/.*", f)
        self.assertEqual(self.do("model", t, timeout=20), big)

    def test_a_proxy_is_used(self) -> None:
        with Other() as o:
            with mock.patch.dict(os.environ, {"http_proxy": f"http://user:p%40ss@{HOST}:{o.port}"}):
                os.environ.pop("NO_PROXY", None)
                # the loopback address may be past the proxy by the machine's own rule, a named host not.
                with mock.patch("decenmind._http.urllib.request.proxy_bypass", return_value=False):
                    self.fails("E_PROTOCOL", "balance")
            self.assertTrue(o.seen[0].startswith(f"GET {self.s.base}/account/balance "), o.seen[0])
            self.assertIn("Proxy-Authorization: Basic dXNlcjpwQHNz", o.seen[0])


class SyncTests(Base):
    kind = Client


class AsyncTests(Base):
    kind = AsyncClient

    def test_cancelled_at_once(self) -> None:
        self.s.fault("/v3/account/balance", hang(8))
        before = threading.active_count()

        async def go() -> float:
            t = asyncio.ensure_future(self.c.balance())
            await asyncio.sleep(0.5)
            t0 = time.monotonic()
            t.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await t
            return t0

        t0 = asyncio.run(go())
        # asyncio.run waits for the request's thread too: it ended with the cancel, not at its time.
        self.assertLess(time.monotonic() - t0, 2)
        self.assertLessEqual(threading.active_count(), before + 2)

    def test_cancelled_while_it_connects(self) -> None:
        dead = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (UNROUTABLE, 9))]

        async def go() -> float:
            t = asyncio.ensure_future(self.c.balance(timeout=20))
            await asyncio.sleep(0.5)
            if t.done():
                self.skipTest("this machine answers for the unroutable test address at once")
            t0 = time.monotonic()
            t.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await t
            return t0

        with mock.patch("decenmind._http.socket.getaddrinfo", lambda *a, **k: dead):
            t0 = asyncio.run(go())
        self.assertLess(time.monotonic() - t0, 2)

    def test_the_loop_runs_on(self) -> None:
        self.s.fault("/v3/account/balance", hang(1))

        async def go() -> int:
            n, t = 0, asyncio.ensure_future(self.c.balance(timeout=5))
            while not t.done():
                await asyncio.sleep(0.02)
                n += 1
            return n

        self.assertGreater(asyncio.run(go()), 20)

    def test_callback_is_awaited(self) -> None:
        seen: List[str] = []

        async def cb(t: Task) -> None:
            await asyncio.sleep(0)
            seen.append(t.status)

        self.do("wait", self.task_id(), poll=0.05, on_update=cb)
        self.assertEqual(seen, ["queued", "running", "success"])


class OneApi(unittest.TestCase):
    def test_both_clients_have_the_same_calls(self) -> None:
        def calls(c: Any) -> Dict[str, List[str]]:
            return {n: list(inspect.signature(f).parameters) for n, f in inspect.getmembers(c, inspect.isfunction) if not n.startswith("_")}

        self.assertEqual(calls(Client), calls(AsyncClient))
        self.assertTrue(all(inspect.iscoroutinefunction(getattr(AsyncClient, n)) for n in calls(Client)))

    def test_no_dependency(self) -> None:
        std = set(sys.stdlib_module_names) | {"decenmind", "certifi"}
        import ast

        for p in Path(decenmind.__file__ or "").parent.glob("*.py"):
            for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
                if isinstance(n, ast.Import):
                    self.assertTrue(all(a.name.split(".")[0] in std for a in n.names), p)
                elif isinstance(n, ast.ImportFrom) and not n.level:
                    self.assertIn((n.module or "").split(".")[0], std, str(p))


class Engine(unittest.TestCase):
    def setUp(self) -> None:
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name).resolve()
        self.godot, self.unity = self.dir / "godot", self.dir / "unity"
        self.godot.mkdir()
        (self.godot / "project.godot").write_text("")
        (self.unity / "ProjectSettings").mkdir(parents=True)
        (self.unity / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.1f1")
        (self.unity / "Assets").mkdir()
        self.manifest(engine.UNITY_IMPORTERS[0])

    def manifest(self, *packages: str) -> None:
        p = self.unity / "Packages" / "manifest.json"
        p.parent.mkdir(exist_ok=True)
        p.write_text(json.dumps({"dependencies": {k: "1.0.0" for k in packages}}))

    def fails(self, *a: Any, **k: Any) -> str:
        with self.assertRaises(DecenMindError) as e:
            engine.target(*a, **k)
        self.assertEqual(e.exception.code, "E_INVALID")
        return str(e.exception)

    def test_where(self) -> None:
        self.assertEqual(engine.target(self.unity, "a"), self.unity / "Assets" / "DecenMind" / "a.glb")
        self.assertEqual(engine.target(self.godot, "a", folder="art/props"), self.godot / "art" / "props" / "a.glb")
        self.assertEqual(engine.target(self.godot, "a", folder="art\\props"), self.godot / "art" / "props" / "a.glb")
        self.assertIn("neither", self.fails(self.dir, "a"))

    def test_names(self) -> None:
        for n in ("", "A", "a-b", "1a", "../a", "a/b", "a.glb", "a b", "nul", "com1", "a" * 65, "a\n"):
            self.fails(self.godot, n)

    def test_nothing_outside_the_project(self) -> None:
        for p in (self.godot, self.unity):
            for f in ("..", "../x", "Assets/../../x", "/x", "C:/x", "\\\\host\\x", str(self.dir)):
                self.fails(p, "a", folder=f)
        self.assertEqual(sorted(x.name for x in self.dir.iterdir()), ["godot", "unity"])

    def test_only_where_the_engine_imports(self) -> None:
        for f in ("x", "", "Other/Assets", "Assets/x~", "Assets/.x/y", "Assets/cvs"):
            self.fails(self.unity, "a", folder=f)
        self.assertEqual([x.name for x in (self.unity / "Assets").iterdir()], [])
        self.fails(self.godot, "a", folder=".godot/x")
        (self.godot / "raw" / "in").mkdir(parents=True)
        (self.godot / "raw" / ".gdignore").write_text("")
        self.assertIn(".gdignore", self.fails(self.godot, "a", folder="raw/in"))
        engine.target(self.godot, "a")

    def test_unity_without_an_importer(self) -> None:
        for m in ((), ("com.unity.render-pipelines.universal",)):
            self.manifest(*m)
            self.assertIn(engine.UNITY_IMPORTERS[0], self.fails(self.unity, "a"))
        (self.unity / "Packages" / "manifest.json").write_text("{broken")
        self.fails(self.unity, "a")
        self.manifest("org.khronos.unitygltf")
        engine.target(self.unity, "a")

    def test_written_over_keeps_the_engines_files(self) -> None:
        p = engine.target(self.unity, "a")
        p.write_bytes(b"old")
        meta = p.with_name("a.glb.meta")
        meta.write_text("guid: 1")
        self.fails(self.unity, "a")
        self.assertEqual(engine.target(self.unity, "a", overwrite=True), p)
        self.assertEqual((p.read_bytes(), meta.read_text()), (b"old", "guid: 1"))

    def test_command(self) -> None:
        s = Played()
        self.addCleanup(s.stop)
        (self.dir / "in.png").write_bytes(PNG)

        def run(*a: str) -> Any:
            env = {**{k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}, "DECENMIND_API_BASE": s.base, "DECENMIND_API_KEY": KEY}
            if not os.environ.get("DECENMIND_TEST_INSTALLED"):
                env["PYTHONPATH"] = str(HERE.parent / "src")
            return subprocess.run([sys.executable, "-m", "decenmind.engine", *a], capture_output=True, text=True, env=env, timeout=60)

        r = run(str(self.godot), "chair", str(self.dir / "in.png"), "--dry-run")
        self.assertEqual((r.returncode, json.loads(r.stdout)["cost"], s.tasks_), (0, 286.0, {}), r.stderr)
        r = run(str(self.godot), "chair", str(self.dir / "in.png"))
        self.assertEqual((r.returncode, Path(json.loads(r.stdout)["path"]).read_bytes()), (0, s.model), r.stderr)
        n = len(s.seen)
        r = run(str(self.godot), "chair", str(self.dir / "in.png"))
        self.assertEqual((r.returncode, json.loads(r.stderr)["error"], len(s.seen)), (1, "E_INVALID", n))


class Parity(unittest.TestCase):
    """The same things as the MCP server have, when it is in this repository."""

    ROOT = HERE.parents[1]
    #: A tool of the MCP server -> the call that is it.
    TOOLS = {
        "estimate_cost": "estimate", "image_to_model": "image_to_model", "multiview_to_model": "multiview_to_model", "texture_model": "texture_model",
        "upload_file": "upload", "get_task": "task", "list_tasks": "tasks", "wait_task": "wait", "cancel_task": "cancel", "download_model": "download",
        "balance": "balance", "usage_history": "usage_history",
    }
    #: A route of the API -> the call that uses it.
    ROUTES = {
        "uploadFile": "upload", "presignFile": "presign", "imageToModel": "image_to_model", "multiviewToModel": "multiview_to_model", "textureModel": "texture_model",
        "getTask": "task", "listTasks": "tasks", "cancelTask": "cancel", "getBalance": "balance", "getTerms": "terms", "acceptTerms": "accept_terms", "getUsage": "usage",
        "getUsageHistory": "usage_history",
    }

    def test_calls(self) -> None:
        for n in {*self.TOOLS.values(), *self.ROUTES.values()}:
            self.assertTrue(callable(getattr(Client, n)) and inspect.iscoroutinefunction(getattr(AsyncClient, n)), n)

    def test_mcp_tools(self) -> None:
        f = self.ROOT / "js" / "src" / "mcp.ts"
        if not f.is_file():
            self.skipTest("js is not here")
        self.assertEqual(set(re.findall(r'registerTool\("(\w+)"', f.read_text(encoding="utf-8"))), set(self.TOOLS))


class Webhooks(unittest.TestCase):
    def test_signature(self) -> None:
        body, secret = b'{"id":"evt_1","type":"task.completed"}', "whsec_abc"

        def sig(t: int, b: bytes = body, s: str = secret) -> str:
            return f"t={t},v1=" + hmac.new(s.encode(), f"{t}.".encode() + b, hashlib.sha256).hexdigest()

        now = 1_800_000_000
        v = decenmind.verify_webhook
        self.assertEqual(v(body, sig(now), secret, now=now + 200)["id"], "evt_1")
        for bad in (None, "", "t=1", sig(now, s="other"), sig(now, b=b"{}"), sig(now - 301), sig(now + 301), sig(now).replace("t=", "t=-"), sig(now)[:-1], "t=1,v1=é"):
            with self.assertRaises(DecenMindError) as e:
                v(body, bad, secret, now=now)
            self.assertEqual(e.exception.code, "E_SIGNATURE", bad)
        with self.assertRaises(DecenMindError):
            v(body, sig(now, s=""), "", now=now)


async def _await(x: Any) -> Any:
    return await x


class Other:
    """A bare server: keeps the first bytes of what comes, answers 200 with nothing."""

    def __enter__(self) -> "Other":
        self.seen: List[str] = []
        self.sock = socket.create_server((HOST, 0))
        self.port = self.sock.getsockname()[1]
        self.base = f"http://{HOST}:{self.port}/v3"
        threading.Thread(target=self.run, daemon=True).start()
        return self

    def run(self) -> None:
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            with c:
                self.seen.append(c.recv(65536).decode("latin-1"))
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")

    def __exit__(self, *a: Any) -> None:
        self.sock.close()


class Slow:
    """Takes one upload, in fits: it reads nothing for longer than any one wait of the client, three times."""

    def __enter__(self) -> "Slow":
        self.body = b""
        self.requests = 0
        self.sock = socket.create_server((HOST, 0))
        self.base = f"http://{HOST}:{self.sock.getsockname()[1]}/v3"
        threading.Thread(target=self.run, daemon=True).start()
        return self

    def run(self) -> None:
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            with c:
                self.requests += 1
                got, want, stops = b"", None, 3
                parts: List[bytes] = []
                n = 0
                while want is None or n < want:
                    if stops and n >= (3 - stops) * 1_500_000:
                        stops -= 1
                        time.sleep(0.7)
                    p = c.recv(1 << 18)
                    if not p:
                        break
                    if want is None:
                        got += p
                        if b"\r\n\r\n" not in got:
                            continue
                        head, _, p = got.partition(b"\r\n\r\n")
                        want = int(next(x for x in head.split(b"\r\n") if x.lower().startswith(b"content-length:")).split(b":")[1])
                    parts.append(p)
                    n += len(p)
                self.body = b"".join(parts)
                a = b'{"code":0,"data":{"file_token":"file_slow"}}'
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(a) + a)

    def __exit__(self, *a: Any) -> None:
        self.sock.close()


if __name__ == "__main__":
    unittest.main()
