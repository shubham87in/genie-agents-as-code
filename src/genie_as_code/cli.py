"""genie build | plan | deploy | benchmark

build      write build/serialized_space.json from dbt + genie/space.yaml and validate it (offline)
plan       show what deploy would change in the workspace
deploy     create or update the Genie Agent
benchmark  score the deployed agent on the benchmark questions; fails under --min-accuracy
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

from .benchmark import report, score_all
from .deploy import apply, find_space, plan
from .spec import dumps, load_config, serialized_space, validate


def _client() -> Any:
    from databricks.sdk import WorkspaceClient  # optional dependency: pip install '.[databricks]'

    return WorkspaceClient()  # reads DATABRICKS_HOST / DATABRICKS_TOKEN or a config profile


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="genie")
    p.add_argument("cmd", choices=["build", "plan", "deploy", "benchmark"])
    p.add_argument("--space", type=Path, default=Path("genie/space.yaml"))
    p.add_argument("--dbt-project", type=Path, default=Path("dbt_project"))
    p.add_argument("--catalog", default=os.environ.get("GENIE_CATALOG", "main"))
    p.add_argument("--schema", default=os.environ.get("GENIE_SCHEMA", "nimbus"))
    p.add_argument("--warehouse-id", default=os.environ.get("DATABRICKS_WAREHOUSE_ID"))
    p.add_argument("--parent-path", default=os.environ.get("GENIE_PARENT_PATH"))
    p.add_argument("--min-accuracy", type=float, default=0.8)
    args = p.parse_args(argv)

    cfg = load_config(args.space, args.dbt_project, args.catalog, args.schema)
    space = serialized_space(cfg)
    problems = validate(space)
    for msg in problems:
        print(msg, file=sys.stderr)
    if any(m.startswith("error") for m in problems):
        return 1

    if args.cmd == "build":
        out = Path("build/serialized_space.json")
        out.parent.mkdir(exist_ok=True)
        out.write_text(dumps(space))
        print(
            f"{len(cfg.tables)} tables, {len(cfg.example_sqls)} example SQLs, {len(cfg.benchmarks)} benchmarks → {out}"
        )
        return 0

    w = _client()
    if args.cmd == "plan":
        action, space_id, diff = plan(w, cfg.title, space)
        print(f"{action} {space_id or ''}".strip())
        print(diff)
        return 0
    if not args.warehouse_id:
        print("Set DATABRICKS_WAREHOUSE_ID or --warehouse-id", file=sys.stderr)
        return 2
    if args.cmd == "deploy":
        action, space_id = apply(
            w,
            title=cfg.title,
            description=cfg.description,
            warehouse_id=args.warehouse_id,
            parent_path=args.parent_path,
            space=space,
        )
        print(f"{action}: {space_id}")
        return 0

    existing = find_space(w, cfg.title)
    if existing is None:
        print("Agent not found; run `genie deploy` first.", file=sys.stderr)
        return 2
    scores = score_all(w, existing.space_id, args.warehouse_id, cfg.benchmarks)
    text = report(scores, cfg.title)
    Path("build").mkdir(exist_ok=True)
    Path("build/BENCHMARK.md").write_text(text)
    print(text)
    accuracy = sum(s.passed for s in scores) / len(scores)
    return 0 if accuracy >= args.min_accuracy else 1


if __name__ == "__main__":
    sys.exit(main())
