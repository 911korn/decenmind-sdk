"""What the API answers, typed. Fields not named here stay in ``raw``."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Mapping, Optional, Tuple

from .errors import DecenMindError

#: queued, running, then one of success, failed, cancelled. A status added later is passed through as it is.
TaskStatus = Literal["queued", "running", "success", "failed", "cancelled"]
View = Literal["front", "left", "back", "right"]
#: The finished model, or the same one without its texture.
ModelName = Literal["model", "base_model"]

VIEWS: Tuple[View, ...] = ("front", "left", "back", "right")


def _bad(what: str) -> DecenMindError:
    return DecenMindError("E_PROTOCOL", f"the API's answer: {what}")


def _float(v: Any) -> Optional[float]:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _text(m: Mapping[str, Any], k: str) -> Optional[str]:
    v = m.get(k)
    return v if isinstance(v, str) else None


@dataclass(frozen=True)
class Task:
    id: str
    type: str
    #: One of TaskStatus.
    status: str
    #: 0 .. 100
    progress: float
    #: Valid for one hour; a task read again has fresh ones.
    model_url: Optional[str] = None
    base_model_url: Optional[str] = None
    error_code: Optional[int] = None
    error_message: Optional[str] = None
    credits_consumed: Optional[float] = None
    created_at: Optional[str] = None
    completed_at: Optional[str] = None
    #: What an unfinished task is at now ("shape", "paint"), and when it ends at the latest.
    stage: Optional[str] = None
    deadline_at: Optional[str] = None
    #: Parameters the API took but did not act on.
    ignored: Tuple[str, ...] = ()
    #: The task succeeded but its files are past the time they are kept.
    files_deleted: bool = False
    #: The model is machine-made, and the licence of the models that made it.
    ai_generated: bool = False
    licence_url: Optional[str] = None
    #: The whole answer.
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @property
    def done(self) -> bool:
        return self.status in ("success", "failed", "cancelled")

    @classmethod
    def from_json(cls, d: Any) -> "Task":
        if not isinstance(d, dict) or not isinstance(d.get("task_id"), str) or not isinstance(d.get("status"), str):
            raise _bad("a task without a task_id or status")
        out = d.get("output")
        out = out if isinstance(out, dict) else {}
        code, ignored = d.get("error_code"), d.get("ignored")
        return cls(
            id=d["task_id"],
            type=_text(d, "type") or "",
            status=d["status"],
            progress=_float(d.get("progress")) or 0.0,
            model_url=_text(out, "model_url"),
            base_model_url=_text(out, "base_model_url"),
            error_code=code if isinstance(code, int) else None,
            error_message=_text(d, "error_message"),
            credits_consumed=_float(d.get("credits_consumed")),
            created_at=_text(d, "created_at"),
            completed_at=_text(d, "completed_at"),
            stage=_text(d, "stage"),
            deadline_at=_text(d, "deadline_at"),
            ignored=tuple(str(x) for x in ignored) if isinstance(ignored, list) else (),
            files_deleted=d.get("files_deleted") is True,
            ai_generated=out.get("ai_generated") is True,
            licence_url=_text(out, "licence_url"),
            raw=d,
        )


@dataclass(frozen=True)
class TaskList:
    """Several tasks in one read: those found, by id, and the ids this key has no task of."""

    tasks: Dict[str, Task]
    missed: List[str]


@dataclass(frozen=True)
class Balance:
    #: Free credits.
    balance: float
    #: Credits held by tasks that have not ended.
    frozen: float

    @classmethod
    def from_json(cls, d: Any) -> "Balance":
        free = _float(d.get("balance")) if isinstance(d, dict) else None
        if free is None:
            raise _bad("a balance without a number")
        return cls(free, _float(d.get("frozen")) or 0.0)


@dataclass(frozen=True)
class Usage:
    task_id: str
    type: str
    credits_consumed: float
    created_at: Optional[str]
    completed_at: Optional[str] = None

    @classmethod
    def from_json(cls, d: Any) -> "Usage":
        if not isinstance(d, dict) or not isinstance(d.get("task_id"), str):
            raise _bad("a usage row without a task_id")
        return cls(d["task_id"], _text(d, "type") or "", _float(d.get("credits_consumed")) or 0.0, _text(d, "created_at"), _text(d, "completed_at"))


@dataclass(frozen=True)
class UsagePage:
    items: List[Usage]
    #: The next page's ``cursor``; None on the last.
    next_cursor: Optional[str]

    @classmethod
    def from_json(cls, d: Any) -> "UsagePage":
        items = d.get("items") if isinstance(d, dict) else None
        if not isinstance(items, list):
            raise _bad("a usage page without its items")
        return cls([Usage.from_json(x) for x in items], _text(d, "next_cursor"))


@dataclass(frozen=True)
class Terms:
    version: str
    url: str
    #: This version is accepted by the key's holder.
    accepted: bool
    accepted_version: Optional[str] = None
    accepted_at: Optional[str] = None
    #: Who provides the service.
    provider: Optional[str] = None

    @classmethod
    def from_json(cls, d: Any) -> "Terms":
        if not isinstance(d, dict) or not isinstance(d.get("version"), str) or not isinstance(d.get("url"), str):
            raise _bad("terms without a version or a url")
        return cls(d["version"], d["url"], d.get("accepted") is True, _text(d, "accepted_version"), _text(d, "accepted_at"), _text(d, "provider"))


@dataclass(frozen=True)
class Estimate:
    """What a task would cost, in credits; nothing was made."""

    type: str
    cost: float
    #: The credits of each stage.
    stages: Tuple[Tuple[str, float], ...]
    #: The key's free credits, and whether they are enough.
    free: float
    affordable: bool
    ignored: Tuple[str, ...] = ()
    #: False: an image URL (or an image of this computer) was not read by the API.
    input_read: bool = False
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_json(cls, d: Any) -> "Estimate":
        cost = _float(d.get("cost")) if isinstance(d, dict) and d.get("dry_run") is True else None
        if cost is None:
            raise _bad("an estimate without its cost")
        stages, ignored = d.get("stages"), d.get("ignored")
        return cls(
            type=_text(d, "type") or "",
            cost=cost,
            stages=tuple((str(x.get("stage")), _float(x.get("units")) or 0.0) for x in stages if isinstance(x, dict)) if isinstance(stages, list) else (),
            free=_float(d.get("free")) or 0.0,
            affordable=d.get("affordable") is True,
            ignored=tuple(str(x) for x in ignored) if isinstance(ignored, list) else (),
            input_read=d.get("input_read") is True,
            raw=d,
        )


@dataclass(frozen=True)
class Presigned:
    """A link to PUT one file to, without the API key, and the token the file will have."""

    url: str = field(repr=False)
    file_token: str = ""
    expires_in: int = 0
