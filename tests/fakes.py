"""In-memory stand-in for the parts of databricks.sdk.WorkspaceClient this project uses."""

from __future__ import annotations

import json
from types import SimpleNamespace as NS
from typing import Any


class FakeGenie:
    def __init__(self, answers: dict[str, tuple[str | None, list[list[Any]] | None]]) -> None:
        self.spaces: dict[str, NS] = {}
        self.answers = answers
        self.calls: list[str] = []

    def list_spaces(self, page_token: str | None = None) -> NS:
        return NS(spaces=list(self.spaces.values()), next_page_token=None)

    def get_space(self, space_id: str, include_serialized_space: bool = False) -> NS:
        return self.spaces[space_id]

    def create_space(
        self, *, warehouse_id: str, serialized_space: str, title: str, description: str, parent_path: str | None
    ) -> NS:
        self.calls.append("create")
        space = NS(space_id=f"sp{len(self.spaces) + 1}", title=title, serialized_space=serialized_space)
        self.spaces[space.space_id] = space
        return space

    def update_space(self, space_id: str, **kw: Any) -> NS:
        self.calls.append("update")
        self.spaces[space_id].serialized_space = kw["serialized_space"]
        return self.spaces[space_id]

    def start_conversation_and_wait(self, space_id: str, content: str) -> NS:
        sql, _ = self.answers.get(content, (None, None))
        attachments = [NS(attachment_id="a1", query=NS(query=sql))] if sql else [NS(attachment_id="t1", query=None)]
        return NS(status="MessageStatus.COMPLETED", conversation_id="c1", message_id=content, attachments=attachments)

    def get_message_attachment_query_result(
        self, space_id: str, conversation_id: str, message_id: str, attachment_id: str
    ) -> NS:
        _, rows = self.answers[message_id]
        return NS(statement_response=NS(result=NS(data_array=rows)))


class FakeStatements:
    def __init__(self, results: dict[str, list[list[Any]]]) -> None:
        self.results = results

    def execute_statement(self, *, statement: str, warehouse_id: str, wait_timeout: str) -> NS:
        return NS(result=NS(data_array=self.results[statement]))


class FakeWorkspace:
    def __init__(self, answers: dict | None = None, golden: dict | None = None) -> None:
        self.genie = FakeGenie(answers or {})
        self.statement_execution = FakeStatements(golden or {})


def serialized(space: NS) -> dict[str, Any]:
    return json.loads(space.serialized_space)
