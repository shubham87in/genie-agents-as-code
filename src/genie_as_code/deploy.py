"""Create or update the Genie Agent from the generated spec (Databricks SDK, Genie Management API)."""

from __future__ import annotations

import difflib
import json
from typing import Any


def find_space(w: Any, title: str) -> Any | None:
    token = None
    while True:
        page = w.genie.list_spaces(page_token=token) if token else w.genie.list_spaces()
        for s in getattr(page, "spaces", None) or []:
            if s.title == title:
                return s
        token = getattr(page, "next_page_token", None)
        if not token:
            return None


def plan(w: Any, title: str, space: dict[str, Any]) -> tuple[str, str | None, str]:
    """Return (action, space_id, diff). action is create, update or noop."""
    existing = find_space(w, title)
    new = json.dumps(space, indent=2, sort_keys=True)
    if existing is None:
        return "create", None, new
    current = w.genie.get_space(existing.space_id, include_serialized_space=True)
    old = json.dumps(json.loads(current.serialized_space or "{}"), indent=2, sort_keys=True)
    diff = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), "deployed", "repo"))
    return ("update" if diff else "noop"), existing.space_id, diff


def apply(
    w: Any, *, title: str, description: str, warehouse_id: str, parent_path: str | None, space: dict[str, Any]
) -> tuple[str, str]:
    action, space_id, _ = plan(w, title, space)
    payload = json.dumps(space)
    if action == "create":
        created = w.genie.create_space(
            warehouse_id=warehouse_id,
            serialized_space=payload,
            title=title,
            description=description,
            parent_path=parent_path,
        )
        return action, created.space_id
    if action == "update" and space_id:
        w.genie.update_space(
            space_id, serialized_space=payload, title=title, description=description, warehouse_id=warehouse_id
        )
    return action, space_id or ""
