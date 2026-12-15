"""In-memory stand-in for the parts of databricks.sdk.WorkspaceClient this project uses.

Knobs for robustness tests: messages that stay in progress for a few polls, results split into
chunks, spaces split into pages, and transient errors injected before a call succeeds.
"""

from __future__ import annotations

import json
from types import SimpleNamespace as NS
from typing import Any


class TooManyRequests(Exception):
    """Same class name as databricks.sdk.errors.TooManyRequests (429)."""


class Faults:
    """Raise the queued exceptions, one per call, before letting ``name`` succeed."""

    def __init__(self) -> None:
        self.queued: dict[str, list[Exception]] = {}

    def inject(self, name: str, *excs: Exception) -> None:
        self.queued.setdefault(name, []).extend(excs)

    def check(self, name: str) -> None:
        if self.queued.get(name):
            raise self.queued[name].pop(0)


def _chunks(rows: list[list[Any]], size: int | None) -> list[list[list[Any]]]:
    if not size:
        return [rows]
    return [rows[i : i + size] for i in range(0, len(rows), size)] or [[]]


class FakeGenie:
    def __init__(
        self,
        answers: dict[str, tuple[str | None, list[list[Any]] | None]],
        faults: Faults,
        pending_polls: int = 0,
        final_status: dict[str, str] | None = None,
        page_size: int = 100,
        statements: FakeStatements | None = None,
    ) -> None:
        self.spaces: dict[str, NS] = {}
        self.answers = answers
        self.faults = faults
        self.pending_polls = pending_polls  # get_message calls that return EXECUTING_QUERY first
        self.final_status = final_status or {}
        self.page_size = page_size
        self.statements = statements
        self.calls: list[str] = []
        self.polls: dict[str, int] = {}

    def list_spaces(self, page_size: int | None = None, page_token: str | None = None) -> NS:
        self.faults.check("list_spaces")
        spaces = list(self.spaces.values())
        start = int(page_token or 0)
        end = start + self.page_size
        return NS(spaces=spaces[start:end], next_page_token=str(end) if end < len(spaces) else None)

    def get_space(self, space_id: str, include_serialized_space: bool = False) -> NS:
        return self.spaces[space_id]

    def create_space(
        self, *, warehouse_id: str, serialized_space: str, title: str, description: str, parent_path: str | None
    ) -> NS:
        self.faults.check("create_space")
        self.calls.append("create")
        space = NS(space_id=f"sp{len(self.spaces) + 1}", title=title, serialized_space=serialized_space)
        self.spaces[space.space_id] = space
        return space

    def update_space(self, space_id: str, **kw: Any) -> NS:
        self.calls.append("update")
        self.spaces[space_id].serialized_space = kw["serialized_space"]
        return self.spaces[space_id]

    def start_conversation(self, space_id: str, content: str) -> NS:
        self.faults.check("start_conversation")
        self.calls.append(f"ask:{content}")
        return NS(response=NS(conversation_id=f"c-{content}", message_id=content))

    def get_message(self, space_id: str, conversation_id: str, message_id: str) -> NS:
        self.faults.check("get_message")
        n = self.polls[message_id] = self.polls.get(message_id, 0) + 1
        if n <= self.pending_polls:
            return NS(status="EXECUTING_QUERY", conversation_id=conversation_id, message_id=message_id)
        status = self.final_status.get(message_id, "COMPLETED")
        sql, _ = self.answers.get(message_id, (None, None))
        attachments = [NS(attachment_id="a1", query=NS(query=sql))] if sql else [NS(attachment_id="t1", query=None)]
        return NS(
            status=f"MessageStatus.{status}",
            conversation_id=conversation_id,
            message_id=message_id,
            attachments=attachments,
            error=None,
        )

    def get_message_attachment_query_result(
        self, space_id: str, conversation_id: str, message_id: str, attachment_id: str
    ) -> NS:
        self.faults.check("get_message_attachment_query_result")
        _, rows = self.answers[message_id]
        assert self.statements is not None
        return NS(statement_response=self.statements.register(rows or []))


class FakeStatements:
    def __init__(self, results: dict[str, list[list[Any]]], faults: Faults, chunk_size: int | None = None) -> None:
        self.results = results
        self.faults = faults
        self.chunk_size = chunk_size
        self.stored: dict[str, list[list[list[Any]]]] = {}
        self.pending: dict[str, int] = {}  # statement_id -> get_statement calls still RUNNING
        self.running_polls = 0

    def register(self, rows: list[list[Any]]) -> NS:
        sid = f"st{len(self.stored) + 1}"
        chunks = self.stored[sid] = _chunks(rows, self.chunk_size)
        return NS(
            statement_id=sid,
            status=NS(state="SUCCEEDED"),
            result=NS(data_array=chunks[0], next_chunk_index=1 if len(chunks) > 1 else None),
        )

    def execute_statement(self, *, statement: str, warehouse_id: str, wait_timeout: str) -> NS:
        self.faults.check("execute_statement")
        resp = self.register(self.results[statement])
        if self.running_polls:
            self.pending[resp.statement_id] = self.running_polls
            return NS(statement_id=resp.statement_id, status=NS(state="RUNNING"), result=None)
        return resp

    def get_statement(self, statement_id: str) -> NS:
        if self.pending.get(statement_id):
            self.pending[statement_id] -= 1
            return NS(statement_id=statement_id, status=NS(state="RUNNING"), result=None)
        chunks = self.stored[statement_id]
        return NS(
            statement_id=statement_id,
            status=NS(state="SUCCEEDED"),
            result=NS(data_array=chunks[0], next_chunk_index=1 if len(chunks) > 1 else None),
        )

    def get_statement_result_chunk_n(self, statement_id: str, chunk_index: int) -> NS:
        self.faults.check("get_statement_result_chunk_n")
        chunks = self.stored[statement_id]
        nxt = chunk_index + 1 if chunk_index + 1 < len(chunks) else None
        return NS(data_array=chunks[chunk_index], next_chunk_index=nxt)


class FakeWorkspace:
    def __init__(
        self,
        answers: dict | None = None,
        golden: dict | None = None,
        *,
        chunk_size: int | None = None,
        pending_polls: int = 0,
        final_status: dict[str, str] | None = None,
        page_size: int = 100,
    ) -> None:
        self.faults = Faults()
        self.statement_execution = FakeStatements(golden or {}, self.faults, chunk_size)
        self.genie = FakeGenie(
            answers or {}, self.faults, pending_polls, final_status, page_size, self.statement_execution
        )


class FakeClock:
    """``sleep`` advances ``now``; nothing actually waits."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def __call__(self) -> float:
        return self.now


def serialized(space: NS) -> dict[str, Any]:
    return json.loads(space.serialized_space)
