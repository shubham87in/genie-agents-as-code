"""Ask Genie each benchmark question through the Conversation API and score its answer against
the golden SQL, executed on the same warehouse. Execution accuracy, not string matching.

Each benchmark is asked in several phrasings (the question plus its ``paraphrases``). Two numbers:

- **execution accuracy**: share of all asks whose result matches the golden result;
- **consistency**: share of benchmarks where every phrasing returned the same result (right or wrong).

A model that is right on the canonical wording and wrong on a paraphrase is fragile; consistency
makes that visible.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .client import GenieClient, GenieTimeout, _state


@dataclass
class Score:
    question: str
    passed: bool
    note: str
    genie_sql: str | None = None
    rows: list[tuple[Any, ...]] | None = None  # normalized result, None if Genie returned no result


@dataclass
class BenchmarkResult:
    question: str  # canonical wording
    asks: list[Score] = field(default_factory=list)  # one per phrasing, canonical first
    error: str | None = None  # golden SQL failed: the benchmark itself is broken

    @property
    def all_correct(self) -> bool:
        return bool(self.asks) and all(s.passed for s in self.asks)

    @property
    def consistent(self) -> bool:
        """Every phrasing returned a result, and the same one."""
        results = [s.rows for s in self.asks]
        return bool(results) and None not in results and all(r == results[0] for r in results)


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


def ask_genie(client: GenieClient, space_id: str, question: str) -> tuple[str | None, list[list[Any]] | None, str]:
    """(Genie's SQL, its result rows, note). Rows are None when Genie gave no query result."""
    try:
        msg = client.ask(space_id, question)
    except GenieTimeout as exc:
        return None, None, f"timeout: {exc}"
    status = _state(getattr(msg, "status", ""))
    if status != "COMPLETED":
        error = getattr(msg, "error", None)
        return None, None, f"message status {status}" + (f": {getattr(error, 'error', error)}" if error else "")
    for att in getattr(msg, "attachments", None) or []:
        query = getattr(att, "query", None)
        if query is not None and getattr(query, "query", None):
            return query.query, client.attachment_rows(space_id, msg, att.attachment_id), "ok"
    return None, None, "Genie answered without SQL (text only or asked for clarification)"


def phrasings(benchmark: dict[str, Any]) -> list[str]:
    return [benchmark["question"], *benchmark.get("paraphrases", [])]


def score_all(
    client: GenieClient, space_id: str, warehouse_id: str, benchmarks: list[dict[str, Any]]
) -> list[BenchmarkResult]:
    results = []
    for b in benchmarks:
        result = BenchmarkResult(b["question"])
        try:
            expected = normalize(client.execute(b["sql"], warehouse_id))
        except Exception as exc:  # noqa: BLE001 - a broken golden query is reported, not fatal to the run
            result.error = f"golden SQL failed: {exc}"
            results.append(result)
            continue
        for text in phrasings(b):
            genie_sql, got, note = ask_genie(client, space_id, text)
            if got is None:
                result.asks.append(Score(text, False, note, genie_sql))
                continue
            rows = normalize(got)
            ok = rows == expected
            result.asks.append(
                Score(text, ok, "ok" if ok else f"{len(rows)} rows vs {len(expected)} expected", genie_sql, rows)
            )
        results.append(result)
    return results


def summary(results: list[BenchmarkResult]) -> dict[str, float]:
    asks = [s for r in results for s in r.asks] + [Score(r.question, False, "") for r in results if r.error]
    scored = [r for r in results if not r.error]
    return {
        "execution_accuracy": sum(s.passed for s in asks) / len(asks) if asks else 0.0,
        "canonical_accuracy": sum(r.asks[0].passed for r in scored) / len(results) if results else 0.0,
        "all_phrasings_correct": sum(r.all_correct for r in scored) / len(results) if results else 0.0,
        "consistency": sum(r.consistent for r in scored) / len(results) if results else 0.0,
    }


def report(results: list[BenchmarkResult], space_title: str, retried: int = 0) -> str:
    s = summary(results)
    n_asks = sum(len(r.asks) for r in results)
    lines = [
        f"# Genie benchmark: {space_title}",
        "",
        f"{len(results)} questions, {n_asks} asks (each question in {n_asks // max(len(results), 1)} phrasings).",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Execution accuracy (all asks) | **{s['execution_accuracy']:.0%}** |",
        f"| Canonical wording correct | {s['canonical_accuracy']:.0%} |",
        f"| All phrasings correct | {s['all_phrasings_correct']:.0%} |",
        f"| Consistency (same result across phrasings) | **{s['consistency']:.0%}** |",
        "",
        "| Question | Phrasings correct | Consistent | Notes |",
        "|---|---|---|---|",
    ]
    for r in results:
        if r.error:
            lines.append(f"| {r.question} | — | — | {r.error} |")
            continue
        notes = "; ".join(f"“{a.question}”: {a.note}" for a in r.asks if not a.passed)
        lines.append(
            f"| {r.question} | {sum(a.passed for a in r.asks)}/{len(r.asks)} | {'✅' if r.consistent else '❌'} "
            f"| {notes or 'ok'} |"
        )
    misses = [a for r in results for a in r.asks if not a.passed and a.genie_sql]
    if misses:
        lines += ["", "## SQL Genie wrote for failed asks", ""]
        for a in misses:
            lines += [f"**{a.question}**", "```sql", (a.genie_sql or "").strip(), "```", ""]
    if retried:
        lines += ["", f"Transient API errors retried with backoff: {retried}."]
    return "\n".join(lines) + "\n"
