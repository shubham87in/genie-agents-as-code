# Changelog

Changes merged to `main`, newest first. Dates are merge dates (UTC). Each entry links to its pull request; earlier work was committed directly before pull requests were used.

## Unreleased

- **Robustness evals and a hardened client** ([#1](https://github.com/shubham87in/genie-agents-as-code/pull/1), 2026-12-15): every benchmark question is asked in 3 phrasings, with execution accuracy and consistency reported and an optional `--min-consistency` gate. The Genie client gains polling with exponential backoff and a timeout, retries, and fetching every result chunk, all tested against the in-memory fake.

## Initial version (2026-12-08)

- Demo dbt project with Genie-tagged models.
- Genie space config and a `serialized_space` builder with validation.
- Deploy (plan/create/update) and an execution-accuracy benchmark.
- Tests with an in-memory workspace fake.
- CI, Genie deploy workflow, Makefile and README.
