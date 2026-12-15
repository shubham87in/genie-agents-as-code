"""Build a Genie Agent `serialized_space` (version 2) from dbt YAML plus genie/space.yaml.

Format rules (from the Genie Agents API docs): IDs are 32-char lowercase hex, collections are
sorted by id (tables by identifier), and text fields are arrays of strings.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


def stable_id(*parts: str) -> str:
    """Deterministic 32-char hex id, so redeploying the same config produces no diff."""
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:32]


def _lines(text: str) -> list[str]:
    """Genie stores SQL and long text as arrays of lines, each keeping its newline."""
    lines = text.strip().splitlines(keepends=True)
    return [line if line.endswith("\n") else line + "\n" for line in lines[:-1]] + lines[-1:]


@dataclass
class SpaceConfig:
    title: str
    description: str
    instructions: str
    sample_questions: list[str]
    example_sqls: list[dict[str, str]]
    benchmarks: list[dict[str, Any]]  # question, sql, paraphrases
    tables: list[dict[str, Any]] = field(default_factory=list)


def genie_tables(dbt_project: Path, catalog: str, schema: str) -> list[dict[str, Any]]:
    """Every dbt model with meta.genie: true, described from its dbt docs."""
    tables = []
    for path in sorted((dbt_project / "models").rglob("*.yml")):
        for m in (yaml.safe_load(path.read_text()) or {}).get("models", []):
            meta = m.get("meta") or m.get("config", {}).get("meta", {})
            if not meta.get("genie"):
                continue
            cols = "; ".join(
                f"{c['name']}: {c.get('description', '').strip().rstrip('.')}" for c in m.get("columns", [])
            )
            tables.append(
                {
                    "identifier": f"{catalog}.{schema}.{m['name']}",
                    "description": [m.get("description", "").strip(), f"Columns. {cols}"],
                }
            )
    return sorted(tables, key=lambda t: t["identifier"])


def load_config(space_yaml: Path, dbt_project: Path, catalog: str, schema: str) -> SpaceConfig:
    raw = yaml.safe_load(space_yaml.read_text())
    qualified = f"{catalog}.{schema}"

    def q(sql: str) -> str:
        return sql.replace("{schema}", qualified)

    return SpaceConfig(
        title=raw["title"],
        description=raw["description"],
        instructions=raw["instructions"],
        sample_questions=raw["sample_questions"],
        example_sqls=[{"question": e["question"], "sql": q(e["sql"])} for e in raw["example_sqls"]],
        benchmarks=[
            {"question": b["question"], "sql": q(b["sql"]), "paraphrases": list(b.get("paraphrases", []))}
            for b in raw["benchmarks"]
        ],
        tables=genie_tables(dbt_project, catalog, schema),
    )


def serialized_space(cfg: SpaceConfig) -> dict[str, Any]:
    def by_id(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return sorted(items, key=lambda x: x["id"])

    return {
        "version": 2,
        "config": {
            "sample_questions": by_id([{"id": stable_id("sample", s), "question": [s]} for s in cfg.sample_questions]),
        },
        "data_sources": {"tables": cfg.tables},
        "instructions": {
            "text_instructions": [{"id": stable_id("instructions"), "content": _lines(cfg.instructions)}],
            "example_question_sqls": by_id(
                [
                    {"id": stable_id("example", e["question"]), "question": [e["question"]], "sql": _lines(e["sql"])}
                    for e in cfg.example_sqls
                ]
            ),
        },
        "benchmarks": {
            "questions": by_id(
                [
                    {
                        "id": stable_id("benchmark", b["question"]),
                        "question": [b["question"]],
                        "answer": [{"format": "SQL", "content": _lines(b["sql"])}],
                    }
                    for b in cfg.benchmarks
                ]
            ),
        },
    }


def validate(space: dict[str, Any]) -> list[str]:
    """Return problems that would make the API reject the space, plus quality warnings."""
    problems = []
    ids: list[str] = []
    for key in ("sample_questions",):
        ids += [x["id"] for x in space["config"][key]]
    for key in ("text_instructions", "example_question_sqls"):
        ids += [x["id"] for x in space["instructions"][key]]
    ids += [x["id"] for x in space["benchmarks"]["questions"]]
    for i in ids:
        if len(i) != 32 or any(c not in "0123456789abcdef" for c in i):
            problems.append(f"error: id {i!r} is not 32 lowercase hex characters")
    if len(ids) != len(set(ids)):
        problems.append("error: duplicate ids (two identical questions?)")
    if len(space["instructions"]["text_instructions"]) > 1:
        problems.append("error: at most one text instruction is allowed")
    tables = [t["identifier"] for t in space["data_sources"]["tables"]]
    if tables != sorted(tables):
        problems.append("error: tables must be sorted by identifier")
    if not tables:
        problems.append("error: no tables; mark dbt models with meta.genie: true")
    for t in tables:
        if t.count(".") != 2:
            problems.append(f"error: {t} is not catalog.schema.table")
    if len(space["instructions"]["example_question_sqls"]) < 5:
        problems.append("warning: fewer than 5 example SQL queries")
    if len(space["benchmarks"]["questions"]) < 5:
        problems.append("warning: fewer than 5 benchmark questions")
    return problems


def validate_benchmarks(benchmarks: list[dict[str, Any]]) -> list[str]:
    """Paraphrase checks: robustness needs at least two rewordings, all distinct."""
    problems = []
    seen: set[str] = set()
    for b in benchmarks:
        texts = [b["question"], *b.get("paraphrases", [])]
        if len(texts) < 3:
            problems.append(f"warning: {b['question']!r} has fewer than 2 paraphrases")
        for t in texts:
            key = " ".join(t.lower().split())
            if key in seen:
                problems.append(f"error: duplicate benchmark wording {t!r}")
            seen.add(key)
    return problems


def dumps(space: dict[str, Any]) -> str:
    return json.dumps(space, indent=2, sort_keys=False)
