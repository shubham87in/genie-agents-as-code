"""Paraphrase robustness scoring and the hardened Genie client, against the in-memory fake."""

from __future__ import annotations

from pathlib import Path

import pytest
from fakes import FakeClock, FakeWorkspace, TooManyRequests

from genie_as_code import cli
from genie_as_code.benchmark import BenchmarkResult, Score, phrasings, report, score_all, summary
from genie_as_code.client import Backoff, GenieClient, GenieTimeout, is_transient
from genie_as_code.deploy import apply, find_space
from genie_as_code.spec import load_config, serialized_space, validate_benchmarks

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def cfg():
    return load_config(ROOT / "genie/space.yaml", ROOT / "dbt_project", "main", "nimbus")


def make(w, **backoff):
    clock = FakeClock()
    return GenieClient(w, Backoff(**backoff) if backoff else None, sleep=clock.sleep, clock=clock), clock


# --- paraphrases ------------------------------------------------------------------------------------


def test_every_benchmark_has_three_distinct_phrasings(cfg):
    assert all(len(phrasings(b)) == 3 for b in cfg.benchmarks)
    assert validate_benchmarks(cfg.benchmarks) == []


def test_only_canonical_wording_goes_into_the_space(cfg):
    pushed = [q["question"][0] for q in serialized_space(cfg)["benchmarks"]["questions"]]
    assert sorted(pushed) == sorted(b["question"] for b in cfg.benchmarks)


def test_validate_benchmarks_flags_missing_and_duplicate_paraphrases():
    problems = validate_benchmarks(
        [{"question": "A?", "paraphrases": ["a?"]}, {"question": "B?", "paraphrases": ["B2?", "b3?"]}]
    )
    assert any("fewer than 2 paraphrases" in p for p in problems)
    assert any("duplicate benchmark wording" in p for p in problems)


def test_consistency_separates_from_accuracy():
    bench = [
        {"question": "q1", "sql": "g1", "paraphrases": ["q1b", "q1c"]},  # right every time
        {"question": "q2", "sql": "g2", "paraphrases": ["q2b", "q2c"]},  # right once, wrong twice (same wrong)
        {"question": "q3", "sql": "g3", "paraphrases": ["q3b", "q3c"]},  # consistently wrong
    ]
    answers = {
        "q1": ("s", [["10"]]), "q1b": ("s", [["10.0"]]), "q1c": ("s", [["10.00"]]),
        "q2": ("s", [["5"]]), "q2b": ("s", [["7"]]), "q2c": ("s", [["7"]]),
        "q3": ("s", [["1"]]), "q3b": ("s", [["1"]]), "q3c": ("s", [["1"]]),
    }  # fmt: skip
    golden = {"g1": [["10"]], "g2": [["5"]], "g3": [["2"]]}
    client, _ = make(FakeWorkspace(answers, golden))
    results = score_all(client, "sp", "wh", bench)
    s = summary(results)
    assert s["execution_accuracy"] == pytest.approx(4 / 9)
    assert s["canonical_accuracy"] == pytest.approx(2 / 3)
    assert s["all_phrasings_correct"] == pytest.approx(1 / 3)
    assert s["consistency"] == pytest.approx(2 / 3)  # q1 and q3 are consistent, q2 is not
    md = report(results, "T")
    assert "| q2 | 1/3 | ❌ |" in md and "| q3 | 0/3 | ✅ |" in md


def test_no_result_is_never_consistent():
    r = BenchmarkResult("q", [Score("q", False, "x", rows=None), Score("q2", False, "x", rows=None)])
    assert not r.consistent


def test_broken_golden_sql_is_reported_not_fatal():
    client, _ = make(FakeWorkspace({"q": ("s", [["1"]])}, {}))
    results = score_all(client, "sp", "wh", [{"question": "q", "sql": "missing", "paraphrases": []}])
    assert results[0].error and "golden SQL failed" in results[0].error
    assert summary(results)["execution_accuracy"] == 0.0


# --- polling ------------------------------------------------------------------------------------------


def test_polls_with_exponential_backoff_until_completed():
    w = FakeWorkspace({"q": ("SELECT 1", [["1"]])}, pending_polls=4)
    client, clock = make(w, jitter=0.0)
    msg = client.ask("sp", "q")
    assert msg.status == "MessageStatus.COMPLETED"
    assert clock.sleeps == [1.0, 2.0, 4.0, 8.0]


def test_poll_delay_caps_at_one_minute():
    w = FakeWorkspace({"q": ("SELECT 1", [["1"]])}, pending_polls=9)
    client, clock = make(w, jitter=0.0)
    client.ask("sp", "q")
    assert max(clock.sleeps) == 60.0


def test_polling_times_out_after_the_budget():
    w = FakeWorkspace({"q": ("SELECT 1", [["1"]])}, pending_polls=10_000)
    client, clock = make(w, jitter=0.0)
    with pytest.raises(GenieTimeout, match="EXECUTING_QUERY after 600s"):
        client.ask("sp", "q")
    assert clock.now <= 600


def test_timeout_becomes_a_failed_ask_with_a_note():
    w = FakeWorkspace({"q": ("SELECT 1", [["1"]])}, {"g": [["1"]]}, pending_polls=10_000)
    client, _ = make(w, jitter=0.0, timeout=30)
    results = score_all(client, "sp", "wh", [{"question": "q", "sql": "g", "paraphrases": []}])
    assert results[0].asks[0].note.startswith("timeout:")


def test_failed_message_status_is_reported():
    w = FakeWorkspace({"q": ("SELECT 1", [["1"]])}, {"g": [["1"]]}, final_status={"q": "FAILED"})
    client, _ = make(w)
    results = score_all(client, "sp", "wh", [{"question": "q", "sql": "g", "paraphrases": []}])
    assert results[0].asks[0].note == "message status FAILED"


def test_running_statement_is_polled_until_it_succeeds():
    w = FakeWorkspace(golden={"g": [["1"]]})
    w.statement_execution.running_polls = 3
    client, clock = make(w, jitter=0.0)
    assert client.execute("g", "wh") == [["1"]]
    assert clock.sleeps == [1.0, 2.0, 4.0]


# --- retries ------------------------------------------------------------------------------------------


def test_transient_errors_are_retried_with_backoff():
    w = FakeWorkspace({"q": ("SELECT 1", [["1"]])})
    w.faults.inject("start_conversation", TooManyRequests("429"), TimeoutError())
    client, clock = make(w, jitter=0.0)
    client.ask("sp", "q")
    assert client.retried == 2 and clock.sleeps == [1.0, 2.0]


def test_retries_give_up_after_the_limit():
    w = FakeWorkspace({"q": ("SELECT 1", [["1"]])})
    w.faults.inject("start_conversation", *[TooManyRequests("429")] * 4)
    client, _ = make(w, retries=3)
    with pytest.raises(TooManyRequests):
        client.ask("sp", "q")


def test_non_transient_errors_are_not_retried():
    w = FakeWorkspace({"q": ("SELECT 1", [["1"]])})
    w.faults.inject("start_conversation", ValueError("bad request"))
    client, clock = make(w)
    with pytest.raises(ValueError):
        client.ask("sp", "q")
    assert clock.sleeps == []


class HttpError(Exception):
    def __init__(self, code: int) -> None:
        self.status_code = code


@pytest.mark.parametrize(("exc", "transient"), [(HttpError(429), True), (HttpError(503), True), (HttpError(400), False)])
def test_is_transient_by_status_code(exc, transient):
    assert is_transient(exc) is transient


def test_jitter_stays_within_bounds():
    w = FakeWorkspace({"q": ("SELECT 1", [["1"]])}, pending_polls=5)
    client, clock = make(w, jitter=0.1)
    client.ask("sp", "q")
    for got, base in zip(clock.sleeps, [1, 2, 4, 8, 16], strict=True):
        assert 0.9 * base <= got <= 1.1 * base


# --- pagination ---------------------------------------------------------------------------------------


def test_all_result_chunks_are_fetched():
    rows = [[str(i)] for i in range(10)]
    w = FakeWorkspace({"q": ("SELECT i", rows)}, {"g": rows}, chunk_size=3)
    w.faults.inject("get_statement_result_chunk_n", TooManyRequests("429"))
    client, _ = make(w)
    results = score_all(client, "sp", "wh", [{"question": "q", "sql": "g", "paraphrases": []}])
    assert results[0].asks[0].passed and len(results[0].asks[0].rows or []) == 10


def test_find_space_walks_every_page(cfg):
    w = FakeWorkspace(page_size=2)
    client, _ = make(w)
    space = serialized_space(cfg)
    for i in range(5):
        apply(w, title=f"Space {i}", description="", warehouse_id="wh", parent_path=None, space=space)
    w.faults.inject("list_spaces", TooManyRequests("429"))
    assert find_space(w, "Space 4", client.call).space_id == "sp5"
    assert find_space(w, "nope", client.call) is None


# --- CLI ----------------------------------------------------------------------------------------------


def test_cli_benchmark_gates_on_accuracy_and_consistency(cfg, tmp_path, monkeypatch):
    answers, golden = {}, {}
    for i, b in enumerate(cfg.benchmarks):
        golden[b["sql"]] = [[str(i)]]
        for j, text in enumerate(phrasings(b)):
            wrong = i == 0 and j == 2  # one paraphrase of one question answered wrongly
            answers[text] = ("SELECT ...", [["-1" if wrong else str(i)]])
    w = FakeWorkspace(answers, golden)
    apply(w, title=cfg.title, description="", warehouse_id="wh", parent_path=None, space=serialized_space(cfg))
    monkeypatch.setattr(cli, "_client", lambda: w)
    monkeypatch.setattr(cli, "GenieClient", lambda w: make(w)[0])
    out = tmp_path / "b.md"
    base = ["benchmark", "--space", str(ROOT / "genie/space.yaml"), "--dbt-project", str(ROOT / "dbt_project")]
    base += ["--warehouse-id", "wh", "--out", str(out)]
    assert cli.main([*base, "--min-accuracy", "0.9"]) == 0  # 17/18 asks correct
    assert "Consistency (same result across phrasings) | **83%**" in out.read_text()
    assert cli.main([*base, "--min-consistency", "0.9"]) == 1
