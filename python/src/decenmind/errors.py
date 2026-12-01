"""Every failure is one DecenMindError with a stable ``code``."""
from __future__ import annotations

from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from .types import Task


class DecenMindError(Exception):
    """A failed call.

    ``code`` is stable: ``E_API<n>`` a refusal of the API (its own number), ``E_TASK<n>`` a task that failed, and:

    ==================  ===========================================================================================
    ``E_INVALID``       caught here, nothing was sent
    ``E_DEADLINE``      the call's time passed; a task that was created goes on
    ``E_NETWORK``       the API could not be reached, or its answer was cut
    ``E_PROTOCOL``      an answer that is not what the API says it gives
    ``E_HTTP<status>``  an answer without the API's own code
    ``E_CANCELLED``     the task was cancelled
    ``E_NOMODEL``       the task has no model to give (not ended, or its files are past the time they are kept)
    ``E_BADOUTPUT``     the downloaded file is not a whole GLB: never handed out
    ``E_SIGNATURE``     a webhook that is not signed with the secret, or too old
    ==================  ===========================================================================================
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: Optional[int] = None,
        retryable: bool = False,
        task_id: Optional[str] = None,
        request_id: Optional[str] = None,
        suggestion: str = "",
        task: "Optional[Task]" = None,
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        #: The HTTP status of the answer, or None when there was none.
        self.status = status
        #: True when the same call may succeed later (calls were tried again already, inside their time).
        self.retryable = retryable
        #: The task the failure is about, when there is one.
        self.task_id = task_id
        #: The API's id of this request, for a report.
        self.request_id = request_id
        #: The API's advice, when it gave one.
        self.suggestion = suggestion
        #: The ended task (E_TASK..., E_CANCELLED), or the task as a wait last saw it (E_DEADLINE).
        self.task = task
