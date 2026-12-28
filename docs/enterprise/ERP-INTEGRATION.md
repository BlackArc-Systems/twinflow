# ERP and agent integration

Use Twinflow to turn an ERP snapshot into reviewable schedules and simulation evidence. The ERP owns orders, inventory, machine master data and business approvals. Twinflow stores the planning inputs, problem, candidate plans and evidence. Start with the [Ridgeview Spring sample](../../examples/erp-import-sample/README.md) to run this flow against a synthetic plant.

## Choose a work surface

| Who | Entry point | Work |
| --- | --- | --- |
| Planner or scheduler | [React workspace](../../web/README.md) | Import a scenario, evaluate and compare options, inspect results and run schedule workflows. |
| ERP integrator | REST under `/api/workspace` or [Python SDK](../../src/twinflow/sdk.py) | Validate a mapped plant, build the scheduling problem and retrieve verified plan candidates, assignments and evidence. |
| ERP agent | [MCP or Python SDK](AGENT-GUIDE.md#mcp) | Discover schemas and tools, test a rush order or machine outage, compare options and return evidence for review. |
| Extension developer | [Adapter guide](../adapters.md) and [engine guide](../engines.md) | Implement a model or engine integration and declare the capabilities it supports. |

## Connect an ERP

1. **Extract one coherent plant view.** Capture the source system and instance, generation if available, extraction time, plant timezone, stable source IDs and row lineage. Include open production orders and operation progress, routings, machine choices, work centers, calendars, labor, material balances, purchase lines and sales order links where applicable.
2. **Map and validate.** Use [`twinflow.erp/1`](ERP-SCHEMA.md). Express durations in seconds and supply timezone-aware instants. Report missing source data with `source_issues` and preserve record keys for reconciliation. Run validation and inspect hard and soft issues before building. Keep event `occurred_at` and `ingested_at` distinct when ingesting [operational events](../data.md).
3. **Build and solve.** Check for a ready build and keep the snapshot, builder, problem and planning-profile references. Start with a limited solve budget. Retain the portfolio, candidate verification states and objective values. Follow `next_offset` when reading assignments.
4. **Evaluate alternatives.** Where the running service advertises support, use a re-solve, rush insertion or simulation. Record the scenario inputs and compare compatible candidates with the same seed and replication count when making paired simulation claims.
5. **Return evidence for review.** Include source ERP IDs, snapshot time and digest, plan and simulation IDs, verification and truncation status, assumptions, and material or calendar gaps. Scheduled operation end times are planning estimates. Shipping, packing, availability and customer promise decisions need the corresponding evidence and ERP approvals.

## Discover the running service

REST paths below are relative to `/api/workspace`. The service exposes its REST request models at `/openapi.json` on the API origin. Configure separate named caller tokens with `read` for discovery and `read,plan` for applications that build or run plans. See [MCP authentication and setup](AGENT-GUIDE.md#mcp).

| Intent | MCP or SDK operation | REST |
| --- | --- | --- |
| Discover capabilities, scopes and limits | `describe_capabilities` | `GET /planning/capabilities` |
| Read the ERP JSON Schema | `erp_schema` | `GET /erp/schema` |
| Validate a mapped snapshot | `validate_snapshot` | `POST /erp/validate` |
| Build a problem | `build_problem_from_erp` | `POST /erp/problems` |
| Solve and inspect candidate status | `solve_portfolio` | `POST /plans/portfolio` |
| Read the trade-off menu | `get_pareto_menu` | `GET /portfolios/{id}/menu` |
| Read committed source and candidate evidence | `get_portfolio_evidence` | `GET /portfolios/{id}/evidence` |
| Replay an original ERP portfolio | `replay_erp_portfolio` | `POST /portfolios/{id}/replay` |
| Read and page through assignments | `get_plan` | `GET /plans/{id}` |
| Re-solve with overrides or insert a rush order | `resolve_with_overrides`, `insert_rush_order` | `POST /plans/{id}/resolve`, `POST /plans/{id}/rush` |
| Compare or simulate | `compare_plans`, `simulate_plan` | `POST /plans/compare`, `POST /plans/{id}/simulate` |

An agent should use the deployed instance's tool catalogue and schemas before constructing payloads. Check `verified` in portfolio statuses. Treat a blocked build or candidate without verification as a result that requires investigation. Supply a distinct `request_key` for each new idempotent operation and reuse it with the same inputs on retry. Read the [agent guide](AGENT-GUIDE.md#idempotency) for error handling and evidence limits.

## Replay a committed ERP portfolio

1. Build a problem from the mapped canonical snapshot and use its returned `problem_id` to solve a
   portfolio. Save the returned `portfolio_id`.
2. Read its evidence by that ID. The response identifies the extract, timezone, as-of instant,
   snapshot, builder, problem, calendars, planning profile, K-table, objective, ordered overrides,
   pipeline selection, seed and effective solve budget. Check each candidate's verification status.
   Use `get_plan` to page through assignments and view their source row lineage.
3. Replay the original portfolio with its ID and a new `request_key`. If the result matches, read the
   returned portfolio's evidence and compare `outcome_digest` and `replay_of`. The digest compares
   candidate content, menu, issues and recommendation and omits elapsed time. If a wall-clock limit
   changes the outcome or the original engine configuration is unavailable, replay returns a conflict
   and publishes no replacement. This applies to original ERP portfolios with recorded lineage.

Operational snapshots have their own source identities and field-authority rules. Connecting one to
this flow requires an adapter that maps the reconciled facts to `twinflow.erp/1` and retains the
source batch, mapping revision and row lineage. The included operational events exercise
reconciliation. They lack the routings, calendars, resources and units needed for that mapping.

## Estimate a rush order

Use `insert_rush_order` with a verified plan ID, an unused order ID, a mapped item and quantity, and
a requested due date with its timezone offset. The [Ridgeview sample](../../examples/erp-import-sample/erp-snapshot.json)
supports one unit of `SPR-001` on routing `RT-SPR-001` with a requested date of
`2026-10-22T17:00:00-05:00`.

The planner checks the source assignments and carries forward holds, frozen operations, and other
constraints in the selected plan. Review the candidate's `verified` flag alongside
`date_estimate.meets_requested_date`. A feasible schedule can finish after the requested date. The
estimated route finish includes modeled outside lead after the last shop operation. Review
`displaced_commitments` for existing jobs whose lateness increased, even if the solver reports no
explicit date relaxations.

This is a provisional finite-capacity estimate. Shipment timing and confidence intervals require
separate evidence. Confirm customer commitments in the ERP.

### Check reported materials

Provide `bom_id` and `material_site_id` inside the rush order. The material check uses that BOM
revision's direct components and the committed extract's reported balances at the named site.
It subtracts outstanding production requirements, including held orders, before comparing the
proposed quantity in the rush item's stock unit. Remaining quantity is measured before the rush.
Required, available, and shortage quantities use the component's stock unit. The response
identifies the source snapshot, BOM revision, and inventory rows.

The check reports `unavailable` if the extract mixes sites or leaves inventory site IDs blank, if a
needed component has no unique balance or compatible unit, or if its open sales lack stock
allocation. Purchase orders and anticipated receipts contribute no supply. The schema records no
inventory hold or reservation ledger, so this calculation is a conservative check of reported
quantities. The owning ERP must establish available-to-promise quantities and reservations.

On the Ridgeview sample, use `BOM-SPR-001` and site `MAIN` with one unit of `SPR-001`. The rush can
meet the requested date on the modeled route while the reported wire balance falls short after
open requirements. Review the capacity and material results together.

## Blackarc Core ERP (Flowline) integration design

The Flowline design defines a Catalog of typed operations, versioned read contracts, a business event stream and an approval inbox. A proposed adapter would read authorized data through the Catalog and read contracts, map a coherent snapshot to `twinflow.erp/1`, and invoke Twinflow through the same public API as any other ERP. Flowline agents can use the same discovery and planning calls with bounded credentials supplied by their host.

| Flow | Adapter responsibility |
| --- | --- |
| Authoritative data into Twinflow | Map typed orders, routings, calendars, resources and material records from Flowline read contracts. Keep entity IDs and versions in source lineage. Map relevant event types to operational events with stable IDs and separate occurrence and ingestion times. |
| Proposed changes into Flowline | Return a typed recommendation linked to the affected production order, snapshot generation and plan ID. Create a Flowline Proposal through its typed operation when the connector implements that path. Apply an approved change through the owning ERP operation after checking the source version and freshness again. |
| Review and replay | Bind records to the requesting Flowline actor and run, record Twinflow evidence IDs and both systems’ audit references, and support replay against the original input version. |

The adapter and approval handoff are planned work. The Ridgeview sample exercises Twinflow's generic mapped snapshot interface. Integrations with frePPLe or other planning engines would also need a versioned mapping and capability contract that records the selected engine, whether it supports the required constraints, and what verification applies to returned results. See the [enterprise release roadmap](ENTERPRISE-RELEASE-ROADMAP.md) for sequencing and acceptance gates.
