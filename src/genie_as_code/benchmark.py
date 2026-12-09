"""Ask Genie each benchmark question through the Conversation API and score its answer against
the golden SQL, executed on the same warehouse. Execution accuracy, not string matching."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class Score:
    question: str
    passed: bool
    note: str
    genie_sql: str | None = None


def _cell(v: Any) -> Any:
    if v is None:
        return None
    try:
        return round(float(v), 2)
    except (TypeError, ValueError):
        return str(v)


def normalize(rows: list[list[Any]] | None) -> list[tuple[Any, ...]]:
    """Order-insensitive, type-tolerant comparison (the API returns every value as a string)."""
    return sorted((tuple(_cell(v) for v in r) for r in rows or []), key=repr)


def _rows(statement_response: Any) -> list[list[Any]]:
    result = getattr(statement_response, "result", None)
    return list(getattr(result, "data_array", None) or [])


def ask_genie(w: Any, space_id: str, question: str) -> tuple[str | None, list[list[Any]] | None, str]:
    msg = w.genie.start_conversation_and_wait(space_id, question)
    if str(getattr(msg, "status", "")).split(".")[-1] != "COMPLETED":
        return None, None, f"message status {msg.status}"
    for att in getattr(msg, "attachments", None) or []:
        query = getattr(att, "query", None)
        if query is not None and getattr(query, "query", None):
            res = w.genie.get_message_attachment_query_result(
                space_id, msg.conversation_id, msg.message_id, att.attachment_id
            )
            return query.query, _rows(res.statement_response), "ok"
    return None, None, "Genie answered without SQL (text only or asked for clarification)"


def run_golden(w: Any, warehouse_id: str, sql: str) -> list[list[Any]]:
    resp = w.statement_execution.execute_statement(statement=sql, warehouse_id=warehouse_id, wait_timeout="50s")
    return _rows(resp)


def score_all(w: Any, space_id: str, warehouse_id: str, benchmarks: list[dict[str, str]]) -> list[Score]:
    scores = []
    for b in benchmarks:
        genie_sql, got, note = ask_genie(w, space_id, b["question"])
        if got is None:
            scores.append(Score(b["question"], False, note, genie_sql))
            continue
        expected = run_golden(w, warehouse_id, b["sql"])
        ok = normalize(got) == normalize(expected)
        scores.append(
            Score(b["question"], ok, "ok" if ok else f"{len(got)} rows vs {len(expected)} expected", genie_sql)
        )
    return scores


def report(scores: list[Score], space_title: str) -> str:
    acc = sum(s.passed for s in scores) / len(scores) if scores else 0.0
    lines = [
        f"# Genie benchmark: {space_title}",
        "",
        f"Execution accuracy: **{acc:.0%}** ({sum(s.passed for s in scores)}/{len(scores)})",
        "",
        "| Question | Result | Note |",
        "|---|---|---|",
    ]
    lines += [f"| {s.question} | {'✅' if s.passed else '❌'} | {s.note} |" for s in scores]
    misses = [s for s in scores if not s.passed and s.genie_sql]
    if misses:
        lines += ["", "## SQL Genie wrote for failed questions", ""]
        for s in misses:
            lines += [f"**{s.question}**", "```sql", s.genie_sql.strip() if s.genie_sql else "", "```", ""]
    return "\n".join(lines) + "\n"
