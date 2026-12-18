# Genie Agents as Code

[![ci](https://github.com/shubham87in/genie-agents-as-code/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/shubham87in/genie-agents-as-code/actions/workflows/ci.yml)

**Manage Databricks Genie Agents the way you manage dbt models: generated from your dbt docs, reviewed in pull requests, deployed from CI, and blocked if benchmark accuracy drops.**

Genie Agents (formerly Genie spaces) answer business questions in natural language over Unity Catalog tables. Most teams build them by clicking in the UI, which means instructions drift, nobody reviews changes, and there's no way to tell whether an edit made answers better or worse. This repo treats a Genie Agent as code:

1. **Tables and their descriptions come from dbt.** Models tagged `meta: {genie: true}` become the agent's data sources, and their dbt descriptions become its context. The definition of "revenue" lives in one place.
2. **Instructions, trusted SQL and benchmarks live in `genie/space.yaml`**, reviewed like any other change.
3. **`genie build`** produces the `serialized_space` (version 2) payload and validates it offline: 32-hex IDs, sorted collections, one text instruction, at least 5 example SQLs and 5 benchmarks.
4. **`genie plan` / `genie deploy`** diff against the deployed agent and create or update it through the Genie Management API.
5. **`genie benchmark`** asks every benchmark question, in three phrasings, through the Conversation API, runs the golden SQL on the same warehouse, and compares **result sets**, not SQL text. It reports execution accuracy and **consistency** across phrasings; CI fails below the bar.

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

## Robustness: same question, three phrasings

A space that answers "What is revenue by product?" correctly but "How much revenue did each product make?" wrongly will fail a real user. Each benchmark in `genie/space.yaml` has two `paraphrases`; `genie benchmark` asks all three and reports:

| Metric | Meaning |
|---|---|
| Execution accuracy | Share of all asks (6 questions × 3 phrasings = 18) whose result matches the golden result |
| Canonical wording correct | The original question only (the old single-phrasing number) |
| All phrasings correct | Questions answered correctly in every phrasing |
| Consistency | Questions where every phrasing returned the same result, right or wrong |

`--min-accuracy` (default 0.8) gates on execution accuracy and `--min-consistency` (default 0, off) on consistency. Only the canonical wording is pushed into the space's own `benchmarks`, so the paraphrases stay held out. `genie build` checks that each benchmark has at least two distinct paraphrases.

### Client hardening

`src/genie_as_code/client.py` follows the [Genie API best practices](https://learn.microsoft.com/azure/databricks/genie-agents/conversation-api):

- **Polling.** `start_conversation`, then `get_message` until a conclusive status (`COMPLETED`, `FAILED`, `CANCELLED`, `QUERY_RESULT_EXPIRED`). The first poll waits 1 s and the delay doubles up to one minute; polling stops after 10 minutes with a timeout, which is scored as a failed ask with a note.
- **Retries.** The API doesn't retry for you. 429, 5xx, timeouts and connection errors are retried up to 5 times with exponential backoff and ±10% jitter, on every call (list, get, create, update, ask, results). Other errors are raised at once.
- **Pagination.** `list_spaces` is walked page by page. Query results and golden SQL results are read chunk by chunk (`next_chunk_index` → `get_statement_result_chunk_n`). A statement still running after the 50 s wait is polled with the same backoff.

All of it is tested against the in-memory fake with an injected clock: messages that stay in progress, results split into chunks, paged spaces, and injected 429s.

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
- **Thin SDK surface.** Deploy and benchmark use a handful of `databricks-sdk` calls (`list_spaces`, `get_space`, `create_space`, `update_space`, `start_conversation`, `get_message`, `get_message_attachment_query_result`, `execute_statement`, `get_statement`, `get_statement_result_chunk_n`). Tests run against an in-memory fake with the same shape.
- **Every trusted and golden SQL query was run** against the demo data while building this repo, so the benchmark's ground truth is correct.

## Status

The spec builder, validation, diffing, paraphrase scoring, polling, retries and pagination are covered by tests against an in-memory fake. The SDK method names and fields were checked against `databricks-sdk` 0.176.0. Deploy and benchmark have **not yet run against a live workspace** from this repo, so there are no benchmark numbers yet. To produce them, set `DATABRICKS_HOST`, `DATABRICKS_TOKEN` and `DATABRICKS_WAREHOUSE_ID`, then run `genie deploy && genie benchmark --out docs/benchmark-$(date +%F).md`, or add them as repository secrets for `.github/workflows/genie.yml`.

## License

MIT
