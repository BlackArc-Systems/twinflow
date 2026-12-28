# Client recipes: discover, validate, run, recover, inspect

These recipes use the bundled `cnc-shop` fixture and one local workspace. They show the
same lifecycle through CLI, REST, Python SDK, and MCP. Each surface has different job
semantics: CLI runs synchronously into a local output folder; workspace clients receive
a persisted job ID. For full typed request schemas, use the live capability and tool
contracts or the [REST reference](../api.md).

Start the service and web app with the [local install steps](../install.md#local-development-from-a-checkout).
Run these commands from the repository root unless the snippet says otherwise. In
token mode, set a bearer token in a protected environment variable; do not paste tokens
into shell history or support reports.

## CLI

Discover commands and capsule schema, validate the bundled capsule, and run it to a
new output directory:

```bash
twinflow --help
twinflow scenario schema
twinflow scenario validate examples/cnc-shop/cnc-shop.twin.yaml
twinflow scenario run examples/cnc-shop/cnc-shop.twin.yaml \
  --reps 5 --seed 42 --summary --out /tmp/twinflow-cnc-run
```

On success, validation exits 0 and the run prints its summary plus the path to
`/tmp/twinflow-cnc-run/result.json`. Inspect that file for the full result. CLI runs are
synchronous, so there is no persisted workspace job to poll. If a process stops before
it writes a complete result, check for the incomplete output, then run again with a new
empty `--out` directory. Keep the same inputs and seed to reproduce the same run.

For a bad capsule, `scenario validate` exits nonzero and prints the issue path and fix;
`scenario run` refuses a capsule that does not validate. The legacy floor commands
(`twinflow validate`, `run`, `balance`) consume `model.yaml` and plan files, not a
capsule. See the [CLI reference](../cli.md).

## REST

Discover current profiles, limits, and fixtures:

```bash
curl --fail-with-body http://127.0.0.1:8000/api/workspace/capabilities
curl --fail-with-body http://127.0.0.1:8000/api/workspace/examples
```

Validate the same local capsule. This small Python command writes the request as JSON
so multiline YAML is encoded safely for `curl`:

```bash
python -c 'import json,pathlib; print(json.dumps({"content": pathlib.Path("examples/cnc-shop/cnc-shop.twin.yaml").read_text()}))' \
  > /tmp/twinflow-validate.json
curl --fail-with-body -X POST http://127.0.0.1:8000/api/workspace/validate \
  -H 'content-type: application/json' --data-binary @/tmp/twinflow-validate.json
```

The valid response contains `valid: true`, an empty `issues` list, and a capsule digest.
Load the fixture, then submit a bounded evaluation:

```bash
curl --fail-with-body -X POST http://127.0.0.1:8000/api/workspace/examples/load \
  -H 'content-type: application/json' -d '{"example_id":"cnc-shop"}'
```

Copy the returned `id` into `SCENARIO_ID` and submit the job. The same request key and
inputs replay the same job record:

```bash
SCENARIO_ID='<id from load response>'
curl --fail-with-body -X POST \
  "http://127.0.0.1:8000/api/workspace/scenarios/$SCENARIO_ID/evaluate" \
  -H 'content-type: application/json' \
  -d '{"request_key":"docs-cnc-baseline-42","reps":5,"seed":42}'
curl --fail-with-body "http://127.0.0.1:8000/api/workspace/jobs/<job-id>"
curl --fail-with-body \
  "http://127.0.0.1:8000/api/workspace/jobs/<job-id>/evidence?offset=0&limit=100"
```

Poll the job until it is `completed`, `failed`, `canceled`, or `interrupted`. If it is
`interrupted`, preserve that job ID and error, verify the inputs and service, then submit
the same scenario with a **new** request key. Reusing the old key correctly returns the
old job. A semantically invalid capsule returns `valid: false` and path issues from
`/validate`; import/evaluate refusals use HTTP 422/409 respectively. An incompatible
comparison returns HTTP 409 with mismatch reasons. Every response carries
`X-Correlation-ID`; include that value when handing a REST failure to support.

## Python SDK

`TwinflowClient` is a standard-library wrapper over the REST contract. Run the executable
example from the repository root after starting the API:

```bash
python docs/how-to/files/python-sdk/sdk_demo.py http://127.0.0.1:8000
```

The script loads `cnc-shop`, evaluates a baseline and two-person branch with the same
seed, compares completed jobs, and prints the metrics and candidate-minus-baseline
difference. Its checked fixture output and error handling are in [Use the Python
SDK](../how-to/use-the-python-sdk.md); the full discover → validate → import → branch →
evaluate → poll → compare → evidence flow is in the [executable agent guide](AGENT-GUIDE.md#executable-sdk-workflow).

For a failed request, catch `TwinflowError` and retain `.status` and the service response.
For a network timeout, call `job(job_id)` to check the persisted job before retrying.
For `interrupted`, submit a new `request_key`; the old request key is intentionally
idempotent and will not start a second job. `query(job_id, "dates", offset=0, limit=100)`
and the `evidence` endpoint return bounded evidence pages.

## MCP

Connect to `/mcp` with the `agent` extra, or use the stdio server under the local OS
account. Call tools in this order:

1. `describe_capabilities`, `scenario_schema`, and `list_examples` to discover actual
   profiles, limits, sample names, and schemas.
2. `load_example` with `{"name":"cnc-shop"}` or `validate_scenario` with capsule text.
   A validation result has `valid`, `digest` (when valid), and `issues`.
3. `evaluate` with `scenario_id`, a unique `request_key`, `reps`, and `seed`.
4. Poll with `get_job` until a terminal status. If interrupted, inspect the returned
   error and retry with a new request key.
5. Read records with `query_evidence` using `job_id`, `topic`, `offset`, and `limit`;
   use `compare` only with compatible completed job IDs.

MCP calls return structured content and an `isError` flag. Keep the tool name, status,
and tool error body for support. Read-only calls require `read`; state-changing calls
require `plan` unless the tool is marked `admin`. MCP does not approve or deliver action
proposals. The complete tool catalogue and exact scopes are in the [agent guide](AGENT-GUIDE.md).

## Operational fixture replay across clients

This smoke uses the checked-in `examples/data/operational-events.jsonl` fixture and runs
the same normalized events through three independent stores: the CLI's SQLite database,
the SDK against a local ASGI service workspace, and the MCP stdio server's workspace.
It adds the same `plant-east` scope and authority mapping to each event batch. Install the
`api` and `agent` extras, then run:

```bash
python scripts/smoke_client_replay.py
```

The replay builds and retrieves two snapshots through each surface. At
`2026-01-04T00:00:00Z`, the MES freshness rule is stale, the event identities and source
watermarks remain inspectable, each resolved field includes its site-scoped source
identity, and the corrected stock quantity is 100. At `2025-12-31T23:59:59Z`, both
configured sources are missing and the entity list is empty. The script checks that each
client reports these states and produces the same content-derived snapshot IDs for each
cutoff. Expected terminal output is:

```text
CLI, SDK/REST, and MCP replayed identical stale and missing snapshots.
Retained source watermarks, event identities, and field sources were verified.
```

The runtime owns persisted profile IDs and revisions; the script deliberately uses the
same explicit policy inputs on each client so local JSON file state does not affect the
comparison. For canonical ERP planning lineage and replay, follow [Replay a committed ERP
portfolio](ERP-INTEGRATION.md#replay-a-committed-erp-portfolio). Operational event to
canonical ERP mapping remains an adapter responsibility.

The same smoke exercises the SDK/REST and MCP proposal workflows with the bundled Office
capsule. Each client discovers its capabilities, refuses a proposal with missing evidence,
waits for a seeded evaluation, and reuses the same job when retrying the request key.
It then checks the proposal's caller, scenario fingerprint, exact job reference, and dry-run
mode. The elapsed times printed by the smoke measure local fixture execution.

## Expected evidence and refusal shapes

| Surface | Successful run | Recovery or refusal |
|---|---|---|
| CLI | JSON summary plus `result.json` path; inspect the full JSON file | Validation issues print paths; use a new empty output directory to rerun after interruption |
| REST | `202` job with ID and status; `GET /jobs/{id}` reaches a terminal status; evidence pages include `total` and `next_offset` | `422` invalid input, `409` semantic conflict/compare mismatch; refusal includes a correlation ID |
| Python SDK | Job dictionaries, metrics, and compare delta; see the checked SDK fixture output | `TwinflowError.status` and text preserve the service refusal; interrupted work needs a new request key |
| MCP | Structured job/result payload; `query_evidence` pages evidence with a next offset | `isError: true` plus structured error details; interrupted work needs a new request key |

For schema versions and supported use cases, see the [capability and support
matrix](SUPPORT-MATRIX.md). For data backup, restart, rotation, and incident handoff,
see the [operator runbook](README.md#operate-recover-and-hand-off).
