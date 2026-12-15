"""Robust calls to the Genie Conversation API and the SQL Statement Execution API.

Follows the Genie API best practices (Databricks docs, "Use the Genie Agents API"):

- poll message status every 1-5 seconds, backing off exponentially up to one minute between polls,
  until a conclusive status (COMPLETED, FAILED, CANCELLED, QUERY_RESULT_EXPIRED);
- stop polling after 10 minutes and report a timeout;
- the API does not retry failed requests for you, so transient errors (429, 5xx, timeouts) are
  retried here with exponential backoff and jitter.

Query results can arrive in several chunks; every chunk is fetched, not just the first.
``sleep`` and ``clock`` are injectable so all of this is tested without waiting.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

T = TypeVar("T")

TERMINAL_MESSAGE = {"COMPLETED", "FAILED", "CANCELLED", "QUERY_RESULT_EXPIRED"}
TERMINAL_STATEMENT = {"SUCCEEDED", "FAILED", "CANCELED", "CLOSED"}
# databricks.sdk.errors classes (matched by name so the SDK stays an optional dependency)
TRANSIENT_ERRORS = {
    "TooManyRequests",
    "RequestLimitExceeded",
    "ResourceExhausted",
    "TemporarilyUnavailable",
    "InternalError",
    "DeadlineExceeded",
    "Unknown",
    "TimeoutError",
    "ConnectionError",
}


class GenieTimeout(Exception):
    """No conclusive status within the polling budget."""


@dataclass(frozen=True)
class Backoff:
    initial: float = 1.0  # first poll delay (docs: 1-5 s)
    factor: float = 2.0
    max_delay: float = 60.0  # docs: up to one minute between polls
    timeout: float = 600.0  # docs: limit polling to 10 minutes
    retries: int = 5  # attempts after the first, for transient request errors
    jitter: float = 0.1  # +/- fraction of each delay

    def delays(self) -> Any:
        delay = self.initial
        while True:
            yield delay
            delay = min(delay * self.factor, self.max_delay)


def _state(value: Any) -> str:
    """'MessageStatus.COMPLETED', MessageStatus.COMPLETED or 'COMPLETED' -> 'COMPLETED'."""
    return str(getattr(value, "value", value) or "").split(".")[-1]


def is_transient(exc: BaseException) -> bool:
    if type(exc).__name__ in TRANSIENT_ERRORS or isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    code = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
    return isinstance(code, int) and (code == 429 or code >= 500)


class GenieClient:
    def __init__(
        self,
        w: Any,
        backoff: Backoff | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        rng: random.Random | None = None,
    ) -> None:
        self.w = w
        self.backoff = backoff or Backoff()
        self.sleep = sleep
        self.clock = clock
        self.rng = rng or random.Random(0)
        self.retried = 0  # transient errors retried, for the report

    def _jittered(self, delay: float) -> float:
        j = self.backoff.jitter
        return delay * (1 + self.rng.uniform(-j, j)) if j else delay

    def call(self, fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """Call ``fn``, retrying transient errors with exponential backoff."""
        delays = self.backoff.delays()
        for attempt in range(self.backoff.retries + 1):
            try:
                return fn(*args, **kwargs)
            except Exception as exc:
                if attempt == self.backoff.retries or not is_transient(exc):
                    raise
                self.retried += 1
                self.sleep(self._jittered(next(delays)))
        raise AssertionError("unreachable")

    def _poll(self, get: Callable[[], Any], status_of: Callable[[Any], str], terminal: set[str], what: str) -> Any:
        start = self.clock()
        delays = self.backoff.delays()
        while True:
            obj = self.call(get)
            if status_of(obj) in terminal:
                return obj
            delay = self._jittered(next(delays))
            if self.clock() - start + delay > self.backoff.timeout:
                raise GenieTimeout(f"{what} still {status_of(obj)} after {self.backoff.timeout:.0f}s")
            self.sleep(delay)

    # --- Genie ----------------------------------------------------------------------------------------

    def ask(self, space_id: str, question: str) -> Any:
        """Start a conversation and poll the message until it reaches a conclusive status."""
        started = self.call(self.w.genie.start_conversation, space_id, question)
        ids = getattr(started, "response", None) or started
        conversation_id, message_id = ids.conversation_id, ids.message_id
        return self._poll(
            lambda: self.w.genie.get_message(space_id, conversation_id, message_id),
            lambda m: _state(getattr(m, "status", "")),
            TERMINAL_MESSAGE,
            "Genie message",
        )

    def attachment_rows(self, space_id: str, message: Any, attachment_id: str) -> list[list[Any]]:
        res = self.call(
            self.w.genie.get_message_attachment_query_result,
            space_id,
            message.conversation_id,
            message.message_id,
            attachment_id,
        )
        return self.all_rows(res.statement_response)

    # --- SQL statements -----------------------------------------------------------------------------

    def execute(self, sql: str, warehouse_id: str) -> list[list[Any]]:
        resp = self.call(self.w.statement_execution.execute_statement, statement=sql, warehouse_id=warehouse_id,
                         wait_timeout="50s")  # fmt: skip
        if _state(getattr(getattr(resp, "status", None), "state", "SUCCEEDED")) not in TERMINAL_STATEMENT:
            resp = self._poll(
                lambda: self.w.statement_execution.get_statement(resp.statement_id),
                lambda r: _state(getattr(getattr(r, "status", None), "state", "")),
                TERMINAL_STATEMENT,
                "statement",
            )
        state = _state(getattr(getattr(resp, "status", None), "state", "SUCCEEDED"))
        if state != "SUCCEEDED":
            error = getattr(getattr(resp, "status", None), "error", None)
            raise RuntimeError(f"statement {state}: {getattr(error, 'message', error)}")
        return self.all_rows(resp)

    def all_rows(self, statement_response: Any) -> list[list[Any]]:
        """Rows from the first chunk plus every following chunk (``next_chunk_index``)."""
        result = getattr(statement_response, "result", None)
        rows = list(getattr(result, "data_array", None) or [])
        statement_id = getattr(statement_response, "statement_id", None)
        nxt = getattr(result, "next_chunk_index", None)
        while nxt is not None and statement_id:
            chunk = self.call(self.w.statement_execution.get_statement_result_chunk_n, statement_id, nxt)
            rows += list(getattr(chunk, "data_array", None) or [])
            nxt = getattr(chunk, "next_chunk_index", None)
        return rows
