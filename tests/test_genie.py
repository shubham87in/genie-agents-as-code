import copy
from pathlib import Path

import pytest
from fakes import FakeClock, FakeWorkspace, serialized

from genie_as_code.benchmark import normalize, report, score_all
from genie_as_code.cli import main
from genie_as_code.client import GenieClient
from genie_as_code.deploy import apply, plan
from genie_as_code.spec import load_config, serialized_space, validate

ROOT = Path(__file__).resolve().parents[1]


def client(w):
    clock = FakeClock()
    return GenieClient(w, sleep=clock.sleep, clock=clock)


@pytest.fixture
def cfg():
    return load_config(ROOT / "genie/space.yaml", ROOT / "dbt_project", "main", "nimbus")


def test_tables_come_from_dbt_models_marked_for_genie(cfg):
    ids = [t["identifier"] for t in cfg.tables]
    assert ids == ["main.nimbus.dim_customers", "main.nimbus.fct_orders"]
    assert "status = 'completed'" in cfg.tables[1]["description"][0]


def test_space_is_valid_and_matches_documented_shape(cfg):
    space = serialized_space(cfg)
    assert validate(space) == []
    assert space["version"] == 2
    ex = space["instructions"]["example_question_sqls"][0]
    assert isinstance(ex["question"], list) and isinstance(ex["sql"], list)
    bench = space["benchmarks"]["questions"][0]
    assert bench["answer"][0]["format"] == "SQL"
    ids = [x["id"] for x in space["instructions"]["example_question_sqls"]]
    assert ids == sorted(ids)
    assert "{schema}" not in str(space)
    assert any("main.nimbus.fct_orders" in "".join(e["sql"]) for e in space["instructions"]["example_question_sqls"])


def test_ids_are_deterministic(cfg):
    assert serialized_space(cfg) == serialized_space(copy.deepcopy(cfg))


def test_validate_catches_bad_specs(cfg):
    space = serialized_space(cfg)
    space["instructions"]["text_instructions"].append({"id": "XYZ", "content": ["x"]})
    space["data_sources"]["tables"].reverse()
    problems = validate(space)
    assert any("32 lowercase hex" in p for p in problems)
    assert any("at most one text instruction" in p for p in problems)
    assert any("sorted by identifier" in p for p in problems)


def test_deploy_creates_then_noops_then_updates(cfg):
    w = FakeWorkspace()
    space = serialized_space(cfg)
    kwargs = {"title": cfg.title, "description": cfg.description, "warehouse_id": "wh", "parent_path": None}
    assert apply(w, space=space, **kwargs)[0] == "create"
    assert plan(w, cfg.title, space)[0] == "noop"
    changed = copy.deepcopy(space)
    changed["instructions"]["text_instructions"][0]["content"].append("Fiscal year starts in February.\n")
    assert apply(w, space=changed, **kwargs)[0] == "update"
    assert serialized(w.genie.spaces["sp1"]) == changed
    assert w.genie.calls == ["create", "update"]


def test_benchmark_scores_by_execution_not_text(cfg):
    b = [{**x, "paraphrases": []} for x in cfg.benchmarks[:3]]
    answers = {
        b[0]["question"]: ("SELECT sum(amount_usd) ...", [["1234.5"]]),  # same number, different SQL: pass
        b[1]["question"]: ("SELECT count(*) ...", [["999"]]),  # wrong number: fail
        b[2]["question"]: (None, None),  # no SQL: fail
    }
    golden = {b[0]["sql"]: [["1234.50"]], b[1]["sql"]: [["412"]], b[2]["sql"]: [["EMEA"]]}
    results = score_all(client(FakeWorkspace(answers, golden)), "sp1", "wh", b)
    assert [r.asks[0].passed for r in results] == [True, False, False]
    assert "without SQL" in results[2].asks[0].note
    md = report(results, cfg.title)
    assert "| Execution accuracy (all asks) | **33%** |" in md and "SELECT count(*)" in md


def test_normalize_ignores_order_and_number_formatting():
    assert normalize([["EMEA", "10.0"], ["NA", "5"]]) == normalize([["NA", 5], ["EMEA", "10"]])


def test_cli_build_writes_spec(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["build", "--space", str(ROOT / "genie/space.yaml"), "--dbt-project", str(ROOT / "dbt_project")]) == 0
    assert (tmp_path / "build/serialized_space.json").exists()
