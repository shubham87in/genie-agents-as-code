# Genie Agents as Code

**Manage Databricks Genie Agents the way you manage dbt models: generated from your dbt docs, reviewed in pull requests, deployed from CI, and blocked if benchmark accuracy drops.**

Genie Agents (formerly Genie spaces) answer business questions in natural language over Unity Catalog tables. Most teams build them by clicking in the UI, which means instructions drift, nobody reviews changes, and there's no way to tell whether an edit made answers better or worse. This repo treats a Genie Agent as code:

1. **Tables and their descriptions come from dbt.** Models tagged `meta: {genie: true}` become the agent's data sources, and their dbt descriptions become its context. The definition of "revenue" lives in one place.
2. **Instructions, trusted SQL and benchmarks live in `genie/space.yaml`**, reviewed like any other change.
3. **`genie build`** produces the `serialized_space` (version 2) payload and validates it offline: 32-hex IDs, sorted collections, one text instruction, at least 5 example SQLs and 5 benchmarks.
4. **`genie plan` / `genie deploy`** diff against the deployed agent and create or update it through the Genie Management API.
5. **`genie benchmark`** asks every benchmark question through the Conversation API, runs the golden SQL on the same warehouse, and compares **result sets**, not SQL text. CI fails below the accuracy bar.

## Flow

```mermaid
flowchart LR
    D[dbt models<br/>meta.genie: true<br/>descriptions] --> B[genie build<br/>serialized_space v2 + validation]
    Y[genie/space.yaml<br/>instructions · trusted SQL · benchmarks] --> B
    B --> P[genie plan<br/>diff vs deployed agent]
    P -->|merge to main| DEP[genie deploy<br/>create / update agent]
    DEP --> BM[genie benchmark<br/>Conversation API vs golden SQL]
    BM -->|accuracy < 80%| X[CI fails]
```

## Why execution accuracy

Genie can answer correctly with SQL that looks nothing like yours, and wrongly with SQL that looks close. The benchmark compares what comes back: order-insensitive and tolerant of number formatting (the API returns values as strings). When a question fails, the report includes the SQL Genie wrote, which is usually enough to see which instruction or trusted query is missing.

The same benchmark questions are also written into the space's `benchmarks` section, so Genie's built-in evaluation in the UI uses the identical set.

## Quickstart

Offline, with no workspace needed:

```bash
git clone https://github.com/shubham87in/genie-agents-as-code && cd genie-agents-as-code
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest -q        # spec shape, validation, deploy create/update/noop, scoring (against an in-memory fake client)
genie build      # writes build/serialized_space.json
make dbt         # builds the demo models on DuckDB
```

Against a Databricks workspace:

```bash
pip install -e ".[databricks,dbt]"
export DATABRICKS_HOST=... DATABRICKS_TOKEN=... DATABRICKS_HTTP_PATH=... DATABRICKS_WAREHOUSE_ID=...
export GENIE_CATALOG=main GENIE_SCHEMA=nimbus
cd dbt_project && dbt seed --profiles-dir . --target databricks && dbt build --profiles-dir . --target databricks && cd ..
genie plan && genie deploy && genie benchmark
```

`.github/workflows/genie.yml` runs `plan` on pull requests and `deploy` + `benchmark` on main once those secrets are set. Without them it skips.

## Design notes

- **Deterministic IDs** (hash of the item's content) mean redeploying an unchanged config is a no-op, and `plan` shows only real changes.
- **No PII in the Genie layer.** The Genie-facing `dim_customers` model has no names or emails. Governance happens in dbt, before the agent ever sees a table.
- **Thin SDK surface.** Deploy and benchmark use a handful of `databricks-sdk` calls (`list_spaces`, `get_space`, `create_space`, `update_space`, `start_conversation_and_wait`, `get_message_attachment_query_result`, `execute_statement`). Tests run against an in-memory fake with the same shape.
- **Every trusted and golden SQL query was run** against the demo data while building this repo, so the benchmark's ground truth is correct.

## Status

The spec builder, validation, diffing and scoring are covered by tests. Deploy and benchmark code follow the documented Genie Management and Conversation APIs but have not yet run against a live workspace from this repo. The first real run will show whether any field needs adjusting.

## License

MIT
