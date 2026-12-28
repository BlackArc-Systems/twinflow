# Capability and support matrix

This is the operator-facing source of truth for what Twinflow 0.5.0 currently supports.
It describes the integrated local workspace, not the future enterprise release. The
runtime capability endpoint is authoritative for actions, limits, mode, and declared
profiles in a running service; the [build status](BUILD-STATUS.md) records implementation
gates; the [release roadmap](ENTERPRISE-RELEASE-ROADMAP.md) contains planned work.

## Check the running service

From a local workspace with the API running:

```bash
curl --fail-with-body http://127.0.0.1:8000/api/workspace/capabilities
curl --fail-with-body http://127.0.0.1:8000/api/workspace/runtime
curl --fail-with-body http://127.0.0.1:8000/api/workspace/tool-contracts
```

`capabilities` reports the mode, advertised actions, runtime limits, supported profiles,
agent workflow, and whether production writeback is available. `runtime` reports the
version, persisted job counts, active-job limit, MCP availability, worker/planning health,
dependency availability, and storage space. `tool-contracts`
describes decision request and response shapes. MCP clients discover tool names and
schemas through `tools/list`; they should inspect `describe_capabilities` before calling
tools. CLI discovery is `twinflow --help`, `twinflow scenario schema`, and the versioned
examples under `examples/`.

## Exact version and compatibility inventory

CI checks these version rows against the runtime and checked-in schemas. Run
`python scripts/support_versions.py --write` after changing a contract version. Re-run the
service probes after upgrading to record the active capabilities and limits.

| Contract | Current version | Compatibility source and scope |
|---|---|---|
| Python distribution and runtime | `0.5.0`, Python `>=3.11` | `GET /api/workspace/runtime` returns the running distribution version; package floor is in `pyproject.toml`. |
| Workspace capability document | `1.0` | `GET /api/workspace/capabilities` and MCP `describe_capabilities`. Current profiles: `manufacturing.basic`, `office.basic`, `process.basic`, `supply_chain.basic`. Action names and numeric limits are runtime-dependent. |
| Decision tool contract | `1.0` | `GET /api/workspace/tool-contracts`; includes event and scheduling examples, query topics, freshness profile shape, and limits. MCP tool input/output schemas are published by `tools/list`. |
| Scenario capsule | `0.1` | `twinflow scenario schema` and `src/twinflow/scenario/schema.json`; `schema_version` must be `0.1`. |
| Canonical ERP snapshot | `twinflow.erp/1` | `GET /api/workspace/erp/schema`; `canonical-erp/0` is rejected and needs the documented migration. |
| ERP-built scheduling problem and `SolveRequest` | `2.0`, builder `erp-build-1` | ERP build/tool contract and scheduling JSON Schema; both the published problem and request carry `schema_version: "2.0"`. |
| Process results and portfolio documents | integer schema `1` | `src/twinflow/process/schema/results.schema.json` and `portfolio.schema.json`. These are local file/report contracts. |
| Operational events and retained snapshots | Shared decision contract `1.0`. Event records omit a separate `schema_version` field | `GET /api/workspace/tool-contracts`, REST event/snapshot routes, SDK methods, MCP tools, and `twinflow data`. Snapshot IDs derive from normalized retained evidence and the selected site/cutoffs/policies. |
| Operational decision profiles | Profile IDs are paired with an explicit operator-managed `revision` and `site_id`; no global profile version is implied | `TWINFLOW_OPERATIONAL_PROFILES_FILE` supplies `id`, `revision`, `site_id`, and freshness rules. A request using `decision_profile_id` must provide the same site and cannot also pass ad hoc freshness or authority rules. Historical mode retains evidence and freshness assessment with `status: historical` and `ready: false`; see [operational data contracts](../data.md#operational-snapshot-readiness). |
| Daily demand forecast evidence | `twinflow.demand-forecast/1` | The CLI and workspace retain an input fingerprint, model revision, unit-separated totals and the original forecast and overrides. REST and SDK can reopen exact forecasts by ID. [Demand planning](../data.md#daily-demand-planning). |
| Forecast calibration report | `twinflow.calibration/1` | CLI, REST and SDK share the report format. REST and SDK can reopen retained holdout inputs, policy, and results by ID. [Forecast calibration](../data.md#forecast-calibration). |
| Workspace backup manifest | `2` for current backups. Version `1` is readable with omitted project/process/decision roots | `twinflow admin backup` and `restore`; see [backup and restore](../how-to/back-up-and-restore.md). |

Version numbers do not imply arbitrary cross-version migration. Clients should discover the
live capability and tool contracts, validate input against the published schema, and record
the runtime version and schema versions with the resulting evidence.

## Status definitions

| Status | Meaning |
|---|---|
| **Implemented · local** | Shipped for local use in the version listed above and covered by local contract or workflow checks. Customer acceptance is tracked separately. |
| **Pilot boundary** | It can be exercised in one dedicated trusted workspace under the limits below. It is not a hosted or multi-tenant production service. |
| **Legacy · maintained** | The documented CLI/report path remains available. The former floor-map/run/sweep browser tabs are retired. |
| **Deprecated** | A compatibility path with a documented successor, such as the previous browser floor-map routes. |
| **Roadmap** | Planned capability with its release gate tracked in the enterprise roadmap. |

## Workflow and evidence matrix

| Workflow | Current status | Version and supported scope | Interfaces and operator role | Evidence, calibration, and limits |
|---|---|---|---|---|
| Scenario capsules and branching | Implemented · local; pilot boundary | Capsule schema `0.1`; profiles `manufacturing.basic`, `office.basic`, `process.basic`, `supply_chain.basic` | Workspace UI, REST, Python SDK, MCP; CLI supports `scenario validate`, `run`, `import`, `export` | Scenario IDs, parent links, capsule digests, inputs, seeds, limits, results, and job evidence are recorded. Simulation validity is provisional until compared with actual customer outcomes. |
| Process projects | Implemented · local; pilot boundary | `process.json`, `twin.yaml`, optional state/data/what-if files; forecast, analysis, improve, and portfolio workflows | Projects UI, REST, and `twinflow process` CLI. Python SDK and MCP do not expose the full process-project UI workflow as a single client surface. | Setup versions and run inputs are retained. Default numbers may be guesses; forecast results are conditional and have no customer calibration. |
| Finite-capacity scheduling | Implemented · local; pilot boundary | `SolveRequest` schema `2.0`; deterministic baseline always present; optional OR-Tools CP-SAT for the published finite grammar | Scheduling UI, REST, Python SDK, MCP, and `twinflow schedule`; CP-SAT requires `scheduling` extra | `verified: true` means the independent verifier accepted the supplied constraints. It does not prove optimality unless the solver returns `OPTIMAL`, and it does not certify that the supplied model matches the shop. Unsupported features and blocking issues must be resolved before use. |
| Operational events and snapshots | Implemented · local; pilot boundary | Normalized event records, site-scoped source/revision identity, known-at snapshots, configured freshness rules, field authority, exact retained snapshot retrieval | Operational data UI, REST, Python SDK, MCP, and `twinflow data` CLI. REST, SDK and CLI can retrieve exact import receipts. | Import counts, source mapping revision, cutoff, field authority, field sources, and freshness evidence are retained. A `ready` snapshot passed the configured checks. Customer accuracy and production ERP/MES connectors remain roadmap work. |
| Canonical ERP snapshot and planning profile | Implemented · local; pilot boundary | ERP schema `twinflow.erp/1`; scheduling problem schema `2.0` | Integrations UI, REST, Python SDK, and MCP. No dedicated ERP CLI workflow is advertised. | Validate/build/solve calls retain issues, digests, profile and plan references. No source connector, customer calibration, or live writeback is included. `canonical-erp/0` is refused; see the [v0 to v1 changes](ERP-V0-TO-V1-CHANGES.md). |
| Provisional rush assessment | Implemented · local; pilot boundary | Verified canonical ERP plan, route and outside-service lead, optional BOM and inventory site | Integrations UI, REST, Python SDK and MCP | Compares modeled finish with the requested date, reports displaced commitments, and presents direct material evidence from reported stock. ERP confirmations, purchasing, reservations and held or ambiguous allocations are outside this assessment. [Rush estimates](ERP-INTEGRATION.md#estimate-a-rush-order). |
| Demand planning and forecast calibration | Implemented · local; pilot boundary | Aligned daily input histories, per-series revisions, unit-separated hierarchy, dated holdout | Operational data UI, REST, SDK and CLI | Seasonal and intermittent baselines, planner overrides and rolling-origin error are retained. Saved calibration reports keep the original criteria and outcomes. Passing calibration criteria requests review. Partner approval and capacity or procurement consumption remain planned. |
| Evidence-bound proposals and action review | Implemented · local; pilot boundary | Proposal, reviewed digest, expected revision, approval, request key, dry-run receipt | Action review UI and REST. SDK/MCP can create proposals; MCP does not approve or deliver them. CLI has no action-delivery command. | Approval and dispatch recheck evidence and current revision. The configured sink is forced dry-run and changes no external system. Human identity and production authorization are not provided. |
| Legacy floor simulation and reports | Legacy · maintained | `model.yaml` + plan data; CLI simulation/report workflows | `twinflow validate`, `run`, `balance`, `optimize`, `report`, Python package, and legacy loopback API routes. Old browser floor tabs are retired. | Repeated simulations are deterministic for identical model, inputs, seed, and runtime. Legacy and workspace jobs share the durable queue and offer distinct API responses. See [API notes](../api.md#notes). |
| Service and workspace deployment | Pilot boundary | One local workspace owner, SQLite, bounded in-process workers, named caller tokens | Local loopback is the default. A dedicated network-bound instance requires token/signing configuration and host/origin allowlists. | No human accounts, SSO, tenant RBAC, shared multi-tenant service, distributed queue, or production support/SLO evidence. Public health/readiness probes reveal only process/readiness status. |

### Caller scope

The local loopback mode without a token registry runs as the local caller. In token mode,
tokens identify named service callers; they do not identify people. Where a route has a
declared scope, `read` permits reads, `plan` permits planning changes, and `admin` is
limited to planning-profile and K-table administration. Other workspace routes require
a valid token but do not enforce human, project, or tenant roles. See [API caller
rules](../api.md#who-may-call) and the [agent tool classification](AGENT-GUIDE.md#tool-classification).

## What schedule verification covers

Use `POST /api/workspace/schedules/preflight` with the exact request and backend to discover
gaps before dispatch. It uses the same capability checks as solve. The independent verifier
then checks the returned assignments against the compiled problem and hard overrides.

| Constraint | Verification boundary | Local evidence |
|---|---|---|
| Shifts, exceptions and daylight saving time | The ERP adapter expands time-zone-aware calendars into working intervals. The schedule verifier checks occupation against those intervals. | [ERP calendar tests](../../tests/erp/test_calendars.py) · [Schedule calendar tests](../../tests/scheduling/test_calendar_math.py) |
| Shift pauses and unattended work | The baseline supports both features. CP-SAT preflight refuses either feature. The verifier checks working time and resource occupation for applicable phases. | [Paused ERP work](../../tests/erp/test_paused_offshift.py) · [CP-SAT tests](../../tests/scheduling/test_cpsat.py) |
| Alternate machines, pooled labor and fixtures | The verifier checks eligible machine choices and modeled labor pools and their calendars. Separate fixture and tool inventories need a model before the verifier can account for them. | [Independent verifier tests](../../tests/scheduling/test_verifier.py) |
| Changeovers, restart and frozen commitments | The verifier checks required phases, warm-up after idle time, holds, locks, and the frozen zone against the prior plan. | [Independent verifier tests](../../tests/scheduling/test_verifier.py) |
| Lots, held work and stock | The ERP builder converts dated supply and outstanding requirements into release constraints or holds according to policy. The verifier checks those modeled constraints. Rush material evidence reports availability for the selected BOM and stock site. | [Material netting tests](../../tests/erp/test_materials.py) · [Rush material tests](../../tests/erp/test_rush_materials.py) |
| Outside operations | The ERP adapter models declared outside lead in release times, precedence lags or due times. Supplier calendars, available capacity and delivery commitments need separate evidence. | [Rush routing tests](../../tests/erp/test_rush_job.py) |
| Part-complete work, remaining processing, scrap and rework | The compiled plan uses mapped remaining work and existing in-progress machine occupancy. The verifier checks the resulting schedule. Cross-profile mass balance, scrap and rework reconciliation are release gates. | [ERP build tests](../../tests/erp/test_build.py) · [In-progress scheduling tests](../../tests/scheduling/test_cpsat.py) |

## What is not supported as a production claim

- No public hosted service, tenant isolation, production SSO/RBAC, or public deployment
  artifact is qualified by this repository.
- No customer operation has been calibrated. Scenario outcomes and P50/P90 values remain
  conditional on the supplied model, snapshot, and assumptions.
- There is no production ERP/MES connector or live writeback. Event ingestion consumes
  normalized records; action delivery uses a dry-run sink.
- A schedule is evidence that a candidate passed the verifier under the supplied
  constraints. It is not a promise that the floor can execute the schedule.
- Database N-1 migration and rollback have no qualification gate yet. Back up before a
  source upgrade and rehearse restore in a separate workspace.

For reproducible examples across interfaces, use the [client recipes](CLIENT-RECIPES.md).
For a deployment and incident handoff procedure, see the [operator runbook](README.md#operate-recover-and-hand-off).
