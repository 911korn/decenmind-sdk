"""The client, sync and async. Every call ends by its ``timeout`` (seconds), with its result or a DecenMindError."""
from __future__ import annotations

import asyncio
import inspect
import os
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, List, Mapping, Optional, Sequence, TypeVar, Union

from ._flow import MODEL_MAX, TASK_S, Block, Core, Flow, Http, ImageInput, Sleep, When
from ._http import Response, Stop, send
from .types import Balance, Estimate, ModelName, Presigned, Task, TaskList, Terms, Usage, UsagePage

T = TypeVar("T")
VERSION = "0.1.0"
_AGENT = f"decenmind-python/{VERSION}"


def _run(flow: "Flow[T]") -> T:
    value: Any = None
    error: Optional[Exception] = None
    while True:
        try:
            step = flow.throw(error) if error is not None else flow.send(value)
        except StopIteration as e:
            result: T = e.value
            return result
        value, error = None, None
        try:
            if isinstance(step, Http):
                value = send(step.request, step.timeout)
            elif isinstance(step, Sleep):
                time.sleep(step.seconds)
            elif isinstance(step, Block):
                value = step.fn()
            else:
                step.fn(step.task)
        except Exception as e:
            error = e


async def _send(step: Http) -> Response:
    stop = Stop()
    work = asyncio.ensure_future(asyncio.to_thread(send, step.request, step.timeout, stop))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        # The request ends now (within a fifth of a second), not at its time.
        stop()
        work.add_done_callback(lambda f: f.cancelled() or f.exception())
        raise


async def _arun(flow: "Flow[T]") -> T:
    value: Any = None
    error: Optional[Exception] = None
    while True:
        try:
            step = flow.throw(error) if error is not None else flow.send(value)
        except StopIteration as e:
            result: T = e.value
            return result
        value, error = None, None
        try:
            if isinstance(step, Http):
                value = await _send(step)
            elif isinstance(step, Sleep):
                await asyncio.sleep(step.seconds)
            elif isinstance(step, Block):
                value = await asyncio.to_thread(step.fn)
            else:
                told = step.fn(step.task)
                if inspect.isawaitable(told):
                    await told
        except Exception as e:
            error = e


class Client:
    """A client of the 3D task API.

    ``key``: the API key (else ``DECENMIND_API_KEY``, else the one `decenmind key set` keeps). ``base``: the API's URL with its version (else
    ``DECENMIND_API_BASE``, else https://api.decenmind.ai/v3). ``attempt``: one try's time, seconds."""

    def __init__(self, key: Optional[str] = None, *, base: Optional[str] = None, attempt: float = 60, user_agent: str = _AGENT) -> None:
        self._core = Core(key, base, attempt, user_agent)

    def __repr__(self) -> str:
        return f"<Client {self._core.base}>"

    def balance(self, *, timeout: float = 30) -> Balance:
        """The key's credits."""
        return _run(self._core.balance(timeout))

    def usage(self, *, timeout: float = 30) -> List[Usage]:
        """What the last tasks that succeeded cost (up to 100)."""
        return _run(self._core.usage(timeout))

    def usage_history(
        self, *,
        start_time: When = None, end_time: When = None, page_size: Optional[int] = None, cursor: Optional[str] = None, timeout: float = 30,
    ) -> UsagePage:
        """The charges of a window of at most 31 days (else the last 31), newest first, a page (1 to 100; else 20) at a
        time: give ``next_cursor`` back as ``cursor`` for the next."""
        return _run(self._core.usage_history(start_time, end_time, page_size, cursor, timeout))

    def terms(self, *, timeout: float = 30) -> Terms:
        """The terms of use, and whether this key's holder accepted them."""
        return _run(self._core.terms(timeout))

    def accept_terms(self, version: str, *, timeout: float = 30) -> Terms:
        """Accept the terms, by the version a person has read. Needed once before the first upload or task, and again
        when they change (``E_API2006`` until then)."""
        return _run(self._core.accept_terms(version, timeout))

    def estimate(
        self, image: Union[ImageInput, Mapping[str, ImageInput], None] = None, *, task_id: Optional[str] = None,
        texture: bool = True, model_seed: Optional[int] = None, texture_seed: Optional[int] = None, extra: Optional[Mapping[str, Any]] = None, timeout: float = 60,
    ) -> Estimate:
        """What a task would cost, of an image, of views, or of the ``task_id`` to paint. Nothing is made or spent, and an
        image of this computer is checked here, not sent."""
        return _run(self._core.estimate(image, task_id, texture, model_seed, texture_seed, extra, timeout))

    def upload(self, image: ImageInput, *, timeout: float = 180) -> str:
        """Upload a PNG or JPEG (at most 8 MB, 4096 pixels a side); its ``file_token``."""
        return _run(self._core.upload(image, timeout))

    def presign(self, format: str = "png", *, timeout: float = 30) -> Presigned:
        """A link one image can be PUT to without the key (``upload_to`` does it, or any other program)."""
        return _run(self._core.presign(format, timeout))

    def upload_to(self, link: Presigned, image: ImageInput, *, timeout: float = 180) -> str:
        """PUT an image to a ``presign`` link; its ``file_token``. A link works once."""
        return _run(self._core.upload_to(link, image, timeout))

    def create(self, path: str, body: Mapping[str, Any], *, idempotency_key: Optional[str] = None, timeout: float = 60) -> str:
        """Create any task of the API by its path; its task id. ``idempotency_key`` (else a new one each call): the same one
        and body, sent again within a day, are the same task, so a create whose answer was lost is sent again safely."""
        return _run(self._core.create(path, body, timeout, idempotency_key))

    def image_to_model(
        self, image: ImageInput, *,
        texture: bool = True, model_seed: Optional[int] = None, texture_seed: Optional[int] = None, extra: Optional[Mapping[str, Any]] = None, timeout: float = 300,
    ) -> str:
        """One image to a 3D model; the task's id. A path, bytes or file is uploaded first. ``extra``: further
        parameters of the API."""
        return _run(self._core.image_to_model(image, texture, model_seed, texture_seed, extra, timeout))

    def multiview_to_model(
        self, views: Mapping[str, ImageInput], *,
        texture: bool = True, model_seed: Optional[int] = None, texture_seed: Optional[int] = None, extra: Optional[Mapping[str, Any]] = None, timeout: float = 300,
    ) -> str:
        """Up to three views of one thing to a 3D model; the task's id. ``views``: ``{"front": ..., "back": ...}`` of
        front, left, back, right; front is needed."""
        return _run(self._core.multiview_to_model(views, texture, model_seed, texture_seed, extra, timeout))

    def texture_model(
        self, task_id: str, *,
        texture_seed: Optional[int] = None, extra: Optional[Mapping[str, Any]] = None, timeout: float = 60,
    ) -> str:
        """Paint the shape of a finished task of this key; the new task's id."""
        return _run(self._core.texture_model(task_id, texture_seed, extra, timeout))

    def task(self, task_id: str, *, timeout: float = 30) -> Task:
        """A task as it is now."""
        return _run(self._core.task(task_id, timeout))

    def tasks(self, task_ids: Sequence[str], *, timeout: float = 60) -> TaskList:
        """Many tasks in one read."""
        return _run(self._core.tasks(task_ids, timeout))

    def cancel(self, task_id: str, *, timeout: float = 20) -> Task:
        """Stop a task; the task after. One a node already runs may go on: ``E_API1007``, with the reason."""
        return _run(self._core.cancel(task_id, timeout))

    def wait(self, task_id: str, *, timeout: float = TASK_S, poll: float = 3, on_update: Optional[Callable[[Task], None]] = None) -> Task:
        """Wait for a task's end: the succeeded task, or its failure as a DecenMindError. ``E_DEADLINE`` when it has not
        ended by ``timeout`` (``error.task``: as it was last seen; it goes on). The API out of reach for a while does not
        end the wait."""
        return _run(self._core.wait(task_id, timeout, poll, on_update))

    def model(self, task: Union[Task, str], *, name: ModelName = "model", timeout: float = 300, max_bytes: int = MODEL_MAX) -> bytes:
        """A succeeded task's GLB, whole or an error. ``name="base_model"``: the one without texture."""
        return _run(self._core.model(task, name, timeout, max_bytes))

    def download(
        self, task: Union[Task, str], path: Union[str, "os.PathLike[str]"], *,
        name: ModelName = "model", overwrite: bool = False, timeout: float = 300, max_bytes: int = MODEL_MAX,
    ) -> Path:
        """``model`` into a file, which appears only when it is whole. One that exists is kept unless ``overwrite``."""
        return _run(self._core.download(task, path, name, timeout, max_bytes, overwrite))

    def make(
        self, image: Union[ImageInput, Mapping[str, ImageInput]], path: Union[str, "os.PathLike[str]"], *,
        texture: bool = True, model_seed: Optional[int] = None, texture_seed: Optional[int] = None, overwrite: bool = False, timeout: float = TASK_S, poll: float = 3, on_update: Optional[Callable[[Task], None]] = None,
    ) -> Task:
        """An image (or views, ``{"front": ..., ...}``) to a GLB file: create, wait, download. A failure after the
        create carries ``task_id``. A file that exists is kept (``E_INVALID``, before anything is made) unless ``overwrite``."""
        return _run(self._core.make(image, path, texture, model_seed, texture_seed, timeout, poll, on_update, overwrite))


class AsyncClient:
    """The same client for asyncio: every call is awaited, and a cancelled call ends its request at once.

    ``key``: the API key (else ``DECENMIND_API_KEY``, else the one `decenmind key set` keeps). ``base``: the API's URL with its version (else
    ``DECENMIND_API_BASE``, else https://api.decenmind.ai/v3). ``attempt``: one try's time, seconds."""

    def __init__(self, key: Optional[str] = None, *, base: Optional[str] = None, attempt: float = 60, user_agent: str = _AGENT) -> None:
        self._core = Core(key, base, attempt, user_agent)

    def __repr__(self) -> str:
        return f"<AsyncClient {self._core.base}>"

    async def balance(self, *, timeout: float = 30) -> Balance:
        """The key's credits."""
        return await _arun(self._core.balance(timeout))

    async def usage(self, *, timeout: float = 30) -> List[Usage]:
        """What the last tasks that succeeded cost (up to 100)."""
        return await _arun(self._core.usage(timeout))

    async def usage_history(
        self, *,
        start_time: When = None, end_time: When = None, page_size: Optional[int] = None, cursor: Optional[str] = None, timeout: float = 30,
    ) -> UsagePage:
        """The charges of a window of at most 31 days (else the last 31), newest first, a page (1 to 100; else 20) at a
        time: give ``next_cursor`` back as ``cursor`` for the next."""
        return await _arun(self._core.usage_history(start_time, end_time, page_size, cursor, timeout))

    async def terms(self, *, timeout: float = 30) -> Terms:
        """The terms of use, and whether this key's holder accepted them."""
        return await _arun(self._core.terms(timeout))

    async def accept_terms(self, version: str, *, timeout: float = 30) -> Terms:
        """Accept the terms, by the version a person has read. Needed once before the first upload or task, and again
        when they change (``E_API2006`` until then)."""
        return await _arun(self._core.accept_terms(version, timeout))

    async def estimate(
        self, image: Union[ImageInput, Mapping[str, ImageInput], None] = None, *, task_id: Optional[str] = None,
        texture: bool = True, model_seed: Optional[int] = None, texture_seed: Optional[int] = None, extra: Optional[Mapping[str, Any]] = None, timeout: float = 60,
    ) -> Estimate:
        """What a task would cost, of an image, of views, or of the ``task_id`` to paint. Nothing is made or spent, and an
        image of this computer is checked here, not sent."""
        return await _arun(self._core.estimate(image, task_id, texture, model_seed, texture_seed, extra, timeout))

    async def upload(self, image: ImageInput, *, timeout: float = 180) -> str:
        """Upload a PNG or JPEG (at most 8 MB, 4096 pixels a side); its ``file_token``."""
        return await _arun(self._core.upload(image, timeout))

    async def presign(self, format: str = "png", *, timeout: float = 30) -> Presigned:
        """A link one image can be PUT to without the key (``upload_to`` does it, or any other program)."""
        return await _arun(self._core.presign(format, timeout))

    async def upload_to(self, link: Presigned, image: ImageInput, *, timeout: float = 180) -> str:
        """PUT an image to a ``presign`` link; its ``file_token``. A link works once."""
        return await _arun(self._core.upload_to(link, image, timeout))

    async def create(self, path: str, body: Mapping[str, Any], *, idempotency_key: Optional[str] = None, timeout: float = 60) -> str:
        """Create any task of the API by its path; its task id. ``idempotency_key`` (else a new one each call): the same one
        and body, sent again within a day, are the same task, so a create whose answer was lost is sent again safely."""
        return await _arun(self._core.create(path, body, timeout, idempotency_key))

    async def image_to_model(
        self, image: ImageInput, *,
        texture: bool = True, model_seed: Optional[int] = None, texture_seed: Optional[int] = None, extra: Optional[Mapping[str, Any]] = None, timeout: float = 300,
    ) -> str:
        """One image to a 3D model; the task's id. A path, bytes or file is uploaded first. ``extra``: further
        parameters of the API."""
        return await _arun(self._core.image_to_model(image, texture, model_seed, texture_seed, extra, timeout))

    async def multiview_to_model(
        self, views: Mapping[str, ImageInput], *,
        texture: bool = True, model_seed: Optional[int] = None, texture_seed: Optional[int] = None, extra: Optional[Mapping[str, Any]] = None, timeout: float = 300,
    ) -> str:
        """Up to three views of one thing to a 3D model; the task's id. ``views``: ``{"front": ..., "back": ...}`` of
        front, left, back, right; front is needed."""
        return await _arun(self._core.multiview_to_model(views, texture, model_seed, texture_seed, extra, timeout))

    async def texture_model(
        self, task_id: str, *,
        texture_seed: Optional[int] = None, extra: Optional[Mapping[str, Any]] = None, timeout: float = 60,
    ) -> str:
        """Paint the shape of a finished task of this key; the new task's id."""
        return await _arun(self._core.texture_model(task_id, texture_seed, extra, timeout))

    async def task(self, task_id: str, *, timeout: float = 30) -> Task:
        """A task as it is now."""
        return await _arun(self._core.task(task_id, timeout))

    async def tasks(self, task_ids: Sequence[str], *, timeout: float = 60) -> TaskList:
        """Many tasks in one read."""
        return await _arun(self._core.tasks(task_ids, timeout))

    async def cancel(self, task_id: str, *, timeout: float = 20) -> Task:
        """Stop a task; the task after. One a node already runs may go on: ``E_API1007``, with the reason."""
        return await _arun(self._core.cancel(task_id, timeout))

    async def wait(
        self, task_id: str, *,
        timeout: float = TASK_S, poll: float = 3, on_update: Optional[Callable[[Task], Union[None, Awaitable[None]]]] = None,
    ) -> Task:
        """Wait for a task's end: the succeeded task, or its failure as a DecenMindError. ``E_DEADLINE`` when it has not
        ended by ``timeout`` (``error.task``: as it was last seen; it goes on). The API out of reach for a while does not
        end the wait."""
        return await _arun(self._core.wait(task_id, timeout, poll, on_update))

    async def model(self, task: Union[Task, str], *, name: ModelName = "model", timeout: float = 300, max_bytes: int = MODEL_MAX) -> bytes:
        """A succeeded task's GLB, whole or an error. ``name="base_model"``: the one without texture."""
        return await _arun(self._core.model(task, name, timeout, max_bytes))

    async def download(
        self, task: Union[Task, str], path: Union[str, "os.PathLike[str]"], *,
        name: ModelName = "model", overwrite: bool = False, timeout: float = 300, max_bytes: int = MODEL_MAX,
    ) -> Path:
        """``model`` into a file, which appears only when it is whole. One that exists is kept unless ``overwrite``."""
        return await _arun(self._core.download(task, path, name, timeout, max_bytes, overwrite))

    async def make(
        self, image: Union[ImageInput, Mapping[str, ImageInput]], path: Union[str, "os.PathLike[str]"], *,
        texture: bool = True, model_seed: Optional[int] = None, texture_seed: Optional[int] = None, overwrite: bool = False, timeout: float = TASK_S, poll: float = 3, on_update: Optional[Callable[[Task], Union[None, Awaitable[None]]]] = None,
    ) -> Task:
        """An image (or views, ``{"front": ..., ...}``) to a GLB file: create, wait, download. A failure after the
        create carries ``task_id``. A file that exists is kept (``E_INVALID``, before anything is made) unless ``overwrite``."""
        return await _arun(self._core.make(image, path, texture, model_seed, texture_seed, timeout, poll, on_update, overwrite))
