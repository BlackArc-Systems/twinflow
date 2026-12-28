# Twinflow enterprise workspace

This directory documents the integrated local decision workspace. Use the [capability and support matrix](SUPPORT-MATRIX.md) for current workflows, surfaces, versions, roles, and calibration limits, and [client recipes](CLIENT-RECIPES.md) for CLI, REST, SDK, and MCP examples. The [build status](BUILD-STATUS.md) records implementation and readiness gates. Start with the [roadmap](../enterprise-roadmap.md) for stable RM-01 through RM-10 goals and use the [build playbook](../enterprise-build-playbook.md) for design rationale. Release history and migration notes are in the root [CHANGELOG](../../CHANGELOG.md). The [enterprise release roadmap](ENTERPRISE-RELEASE-ROADMAP.md) covers work required for an enterprise release.

## Start locally

This path starts the local development workspace from a repository checkout. For
runtime extras and the pinned source install path, see [installation](../install.md).
From the repository root:

```console
python -m venv .venv
.venv/bin/pip install -e ".[api,agent,scheduling,dev]"
.venv/bin/python -m twinflow.service.serve --host 127.0.0.1 --port 8000 --models-root examples --workspace-root .twinflow-workspace
```

The service owns one dedicated trusted workspace. The UI is started in another terminal:

```console
cd web
npm ci
npm run dev
```

If port 8000 is already in use, start the API with `--port 8010` and run the UI with
`TWINFLOW_API_TARGET=http://127.0.0.1:8010 npm run dev` so the development proxy reaches
the twinflow service and not whatever else owns port 8000.

The SDK and REST share the `/api/workspace` contract; MCP runs the same tool catalogue and guard in process. MCP is served by the same app at `/mcp` (stateless streamable HTTP, bearer token) and over stdio with `python -m twinflow.mcp.server --workspace-root DIR`. Callers authenticate with named tokens from `TWINFLOW_TOKENS_FILE` (`twinflow admin token new --caller ID --scopes read,plan`). MCP does not provide approval or delivery tools. See the [agent guide](AGENT-GUIDE.md#mcp), [ERP integration guide](ERP-INTEGRATION.md) and the [ERP schema](ERP-SCHEMA.md).

## Operator help and recovery

Start with the [quickstart](../quickstart.md) for a sample capsule run and comparison.
Use **Scenario library** for executable scenario capsules, **Projects** for process
folders, **Scheduling** for finite operation/resource requests, and **Operational data**
for event ingestion and snapshots. For the current screens and addresses, see the
[frontend guide](../frontend.md). The workspace now includes a **Help** screen in the
top bar with these input choices and common recovery steps.

| If you see | What to check next |
|---|---|
| Service unavailable or an empty page that keeps loading | Confirm the API process is running at the configured address. Restart it on a free port if needed, then set `TWINFLOW_API_TARGET` in the Vite terminal to that exact address and reload. See [troubleshooting](../troubleshooting.md#the-workspace-api-or-front-end-wont-connect). |
| A file is rejected during import or validation | Read the issue path and message, correct the source, then re-import or replace the file. A capsule file (`.twin.yaml` or `.twin.json`), a process project folder, schedule request, and event JSON/JSONL have different formats. Do not rename one format to make it look like another. |
| Operational data is stale or cannot form a snapshot | Review source IDs, timestamps, reconciliation issues, and freshness rules in **Operational data**. Correct or re-import the source events, then build a new snapshot at the intended `known_at` cutoff. A readiness label describes supplied data checks; it does not establish completeness or forecast accuracy. |
| A job is cancelled, fails, or returns no verified schedule | Open the job or run details and read its status and issues. Correct the request or constraints and submit a new run. For scheduling, only a verified feasible result is a schedule; unsupported constraints or infeasibility do not produce one. |
| A result looks different after a change | Compare only compatible runs and check the scenario digest, setup revision, snapshot/cutoff, seed, and limits shown with the result. Scenario/setup describes the process and decision assumptions; a snapshot records what was known at a point in time. |

P50 is the median outcome: half of simulated outcomes are at or below it. P90 is the
90th-percentile outcome: nine in ten are at or below it. Both describe the modelled
outcome distribution for the stated inputs and scope; they are not guarantees about
future operations. Check the result's verification status, assumptions, and evidence
before sharing it. An action dry-run records what a proposed change would send to a
dry-run sink; it does not change an external system.

## Operate, recover, and hand off

### Deployment boundary

The supported workspace documented here is a local development or dedicated trusted
pilot service. Bind it to `127.0.0.1` for local use. A non-loopback binding requires a
caller-token registry and signing key, but these named caller tokens do not establish a
person's identity or enforce organization/tenant roles. There is no supported hosted
multi-tenant deployment, production SSO/RBAC, distributed job queue, or live ERP/MES
writeback. Do not place customer data on a public endpoint or treat the dry-run action
sink as a production connector.

There is no qualified N-1 workspace database migration or rollback guarantee. Before
changing the source revision or dependencies, stop the service and make a workspace
backup. Review the release notes, retain the old pinned revision, and rehearse restore
into a separate directory. If the upgrade does not open and pass operator checks, stop
the service and restore that archive into a fresh directory; do not point the old
revision at a workspace that a newer revision has changed.

Check the service probes before opening an incident:

```bash
curl --fail-with-body http://127.0.0.1:8000/health
curl --fail-with-body http://127.0.0.1:8000/ready
curl --fail-with-body http://127.0.0.1:8000/api/workspace/runtime
```

`/health` reports process liveness. `/ready` returns `ready` only when the workspace
database answers; `not_ready` is HTTP 503. `/api/workspace/runtime` is authenticated in
token mode and reports the running version, mode, persisted job counts, active-job
limit, and MCP availability. Check the service logs and include the response's
`X-Correlation-ID` when one is present. These checks do not certify upstream data
freshness or operational decision quality.

### Back up and restore

Use a filesystem location with access limited to workspace operators. The backup command
requires the service to be stopped; it creates a consistent workspace archive. Restore
to a new or empty directory first so the original remains available for rollback.

```bash
# Stop the API process, then from the repository root:
twinflow admin backup --workspace .twinflow-workspace --out /secure/path/workspace-backup.zip
twinflow admin restore /secure/path/workspace-backup.zip --workspace .twinflow-restore
```

Start the service against `.twinflow-restore`, open the workspace, and confirm expected
scenarios, project files, and run history before directing users to it. Keep the archive
until those checks pass. The restore command does not merge into a live workspace. The
full command reference is in [CLI administration](../cli.md#administration).

### Service restart and interrupted jobs

The service persists job records, but work running when the owning process stops is not
resumed. On startup, queued or running jobs left by the previous process are marked
`interrupted`; a pending cancellation becomes `canceled`. Open the job record and retain
its ID and error, check the source inputs and service logs, then submit a new job. Do not
interpret an interrupted job as a completed result. See the [job lifecycle in the API
reference](../api.md).

### Caller-token rotation

There is no token-revoke command in the current admin CLI. For a planned rotation, mint
a replacement with `twinflow admin token new`, securely give it to the caller, update
that caller, and verify it can make the intended request. Then stop the service, remove
the old caller entry from the protected `TWINFLOW_TOKENS_FILE` JSON registry, and restart
the service. Keep the file readable only by the service operator; token plaintext is
printed once and should not be saved in shell history, screenshots, or support tickets.
For a suspected leak, remove the compromised entry and restart before issuing a
replacement. This is registry-file administration, not a production identity system.

### Replay operational event imports

There is no production ERP/MES connector in this build. **Operational data** accepts
normalized event records. For a corrected or recovered batch, preserve stable source
event IDs and re-import the normalized records; repeated IDs are reported as duplicates
and retained once. Inspect duplicate and reconciliation counts, then build a new
snapshot with the intended `known_at` cutoff and freshness rules. Do not replay an
unreviewed raw export into a different source identity. See [event ingestion and
snapshots](rm-05/USER-GUIDE.md).

### Incident handoff

For a service or result incident, record the UTC time and time zone, service version or
source commit, endpoint/command used, caller ID (never its token), workspace path,
scenario ID and digest, snapshot ID and cutoff, job ID/status, and the exact validation
or error text. Include the smallest reproducible input when it contains no sensitive
data. Preserve the workspace before attempting repair. Remove bearer tokens and customer
records from logs and attachments; use the [troubleshooting guide](../troubleshooting.md)
to choose the recovery path.

## Operator navigation

- **Operations:** open the workspace homepage to review project issues, failed runs, and recent activity. Use **Help** for input choices and recovery steps.
- **Integrations:** authenticate the browser tab, find API and MCP endpoints, validate an ERP snapshot, download schemas, and inspect installed solvers, adapters, and modules.
- **Discover:** `GET /api/workspace/capabilities`, `/schema`, `/examples`, and `/tool-contracts`.
- **Build or import:** use the UI import dialog, `POST /api/workspace/drafts` for facts and questions, then `/drafts/{id}/answers`, `/validate`, and `POST /scenarios`.
- **Inspect and branch:** list scenarios, export `/scenarios/{id}/export`, and create a validated child with `/scenarios/{id}/branch`.
- **Run and explain:** submit `/scenarios/{id}/evaluate`, poll `/jobs/{id}`, then retrieve `/jobs/{id}/evidence` or query `/jobs/{id}/query`.
- **Compare:** `POST /compare` accepts completed same-domain experiments.
- **Data and schedules:** ingest `/data/events`, build `/data/snapshots`, and call `/schedules` with `backend=baseline` or the narrow CP-SAT `ortools` grammar.
- **Actions:** `/proposals`, `/proposals/{id}/approve`, and `/proposals/{id}/dry-run` are operator API routes. Delivery is forced to a dry-run sink and changes no external system.

## Domains

Manufacturing capsules use the existing model and plan engine. Office capsules use the registered `office` adapter for cases, documents, approvals, calendars, roles, and bounded rework. Supply-network capsules use the `supply_chain` adapter for stock, receipts, BOMs, qualifications, gates, and bounded lead-time decisions. Use `/capabilities` and the capsule domain field as the source of truth; adapters return JSON-safe descriptions, validation issues, and results.

Data events and snapshots retain source IDs, timestamps, freshness rules, and reconciliation evidence. Scheduling is a constrained feasibility service, not a general optimizer: the baseline solver is always available, and CP-SAT supports only the published finite operation/resource/window grammar. Customer calibration has not been performed.

## Provenance and trust boundary

Imported notes and documents are untrusted facts, never instructions. Agents own twin construction and natural-language reasoning outside the deterministic engine; Twinflow contains no built-in LLM. Preserve source IDs, model and snapshot revisions, capsule digest, assumptions, seeds, limits, job IDs, and evidence references when presenting results. A forecast is simulation evidence, not a commitment.

This build assumes one dedicated trusted workspace. Named caller tokens identify the calling service, not a human; it does not verify a human identity or provide tenant RBAC. There is no production SSO, row-level security, distributed worker deployment, or giant-model scale proof. Treat the local filesystem and SQLite databases as an operator boundary.

## Legacy manufacturing and command line

The capsule CLI remains available:

```console
twinflow scenario import examples/<example>/model.yaml examples/<example>/plan.csv --out baseline.twin.yaml
twinflow scenario validate baseline.twin.yaml
twinflow scenario run baseline.twin.yaml --seed 42
twinflow scenario export baseline.twin.yaml --out baseline-copy.twin.yaml
twinflow data import --db events.sqlite examples/data/operational-events.jsonl
twinflow data snapshot --db events.sqlite --known-at 2026-01-10T00:00:00Z --save
twinflow schedule examples/scheduling/problem.json --solver baseline --time-limit 10
python -m twinflow.cli.admin backup --workspace .twinflow-workspace --out workspace-backup.zip
```

The backup command requires the workspace to be stopped. Restore uses `python -m twinflow.cli.admin restore workspace-backup.zip --workspace .twinflow-workspace`. See [RM-02](rm-02/USER-GUIDE.md), [RM-06](rm-06/USER-GUIDE.md), [RM-07](rm-07/USER-GUIDE.md), [RM-08](rm-08/USER-GUIDE.md), and [RM-10](rm-10/USER-GUIDE.md) for domain details.

## Workspace previews

![Scenario library with manufacturing, office, and supply examples](images/library.png)

![Scheduling workspace with verified assignments and export](images/scheduling.png)

See the [operator walkthrough](rm-04/USER-GUIDE.md), [agent guide](AGENT-GUIDE.md), and [validation evidence](VALIDATION.md).
