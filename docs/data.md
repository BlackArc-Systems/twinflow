# Data contracts

![Blank table sheets moving along a line into a glass cube and leaving as stacked tiles](images/headers/data.webp)

Every piece of data that goes into twinflow or comes out of it, with a real example of
each. If you are wiring twinflow to another system, this is the page you need.

## What goes in

Two files make a complete client: a **model** ([modeling.md](modeling.md)) and a
**plan** (below). Nothing else.

### The production plan

A table, the first worksheet of an `.xlsx`, or a `.csv` with the same columns. It drives
which work orders are released, when, and any work already on the floor at the start.

**Required columns**

| Column | Type | Meaning |
|---|---|---|
| `work_order_id` | text | A unique id for the order |
| `part` | text | The finished part (must exist in the model's `part_types`) |
| `qty` | integer | How many to make |
| `start_date` | number | Release time, in seconds from run start |
| `due_date` | number | When it is due, in seconds from run start |

**Optional columns**

| Column | Type | Meaning |
|---|---|---|
| `priority` | integer | Rush priority. A higher number jumps the dispatch queue at every center. Blank or absent = 0 (normal). See [active-control.md](active-control.md). |
| `initial_wip_location` | text | Seed work already on the floor at this work center (t=0) |
| `initial_wip_qty` | integer | How much initial WIP |
| `initial_wip_remaining_time` | number | Remaining process time on that WIP |
| `completed_good_qty` | integer | Accepted quantity already completed for the order; it counts toward demand and is not released again |

The three `initial_wip_*` columns are all-or-nothing: populate all three or none.

```csv
work_order_id,part,qty,start_date,due_date,priority
WO-1001,carton,500,0,3600,0
WO-1002,carton,250,600,5400,0
RUSH-9,carton,50,600,99999,9
```

**Fail-closed rules** (the loader rejects, naming the 1-indexed row): an unknown part, a
missing required column, a non-numeric quantity, a partially populated initial-WIP row,
or a formula cell (a cell starting with `=` is never evaluated).

## What comes out

Every run writes a folder `runs/<run-id>/` with JSON artifacts and Parquet event/resource
tables. Multi-replication runs also include aggregate intervals.

### `events.parquet`: the event log

One row per firing (one operation at one work center). Event-based KPIs use this table;
resource occupancy is recorded separately in `resource_usage.parquet`.

| Column | Meaning |
|---|---|
| `location_id` | The work center that fired |
| `part_id` | The part produced |
| `lot_id` | The lot (links a firing back to its order) |
| `process_name` | `transform`, `rework`, or `scrap` |
| `qty` | Quantity in this firing |
| `queue_arrival_time` | When the job joined this center's queue |
| `material_ready_time` | When required material became available (nullable) |
| `actual_start` | When processing began |
| `actual_end` | When processing finished |
| `release_time` | When the finished bundle left (held until downstream took it) |
| `outcome` | The firing outcome |
| `setup_seconds` | Changeover time charged before this firing |

The wait breakdown reads straight off these: `busy = actual_end - actual_start`,
`blocked = release_time - actual_end`, and the idle remainder is `starved`.

### `resource_usage.parquet`: physical resource occupancy

One row per firing's machine/labor time attribution, with columns `location_id`,
`machine_id`, `labor_pool`, `labor_skill`, `setup_start`, `run_start`, `run_end`,
`release_time`, `setup_seconds`, `run_seconds`, and `labor_seconds`. This preserves
shared-machine identity and makes resource hours auditable independently from firing
events.

### `inventory.parquet`: inventory over time

One row per stock-level change (written next to `events.parquet`). Present even when a
floor has no stocks (then it is empty).

| Column | Meaning |
|---|---|
| `stock` | The stock name |
| `t` | Time of the change |
| `level` | On-hand level **after** the change (so the log is a step function) |
| `delta` | Signed change (negative consume, positive replenish, ordered qty on an order row) |
| `kind` | `seed`, `consume`, `replenish`, or `order` |

`twinflow.instrumentation.inventory.compute_inventory_kpis` turns this into average level,
stockout seconds, orders placed, and total ordered per stock. See [supply-chain.md](supply-chain.md).

### `kpis.json`: machine-readable KPIs

A versioned sidecar of objective-agnostic KPIs: signed lateness per order, labor hours
by pool and skill, machine hours by physical machine, run hours, setup hours (separate),
and WIP over time. The in-process `KpiSet` and HTML report also use location-level busy
hours; those report values and calendar availability are not fields in `kpis.json`. See
[running.md](running.md) for definitions. `intervals.json` contains aggregate intervals
for supported metrics across replications, not every KPI field.

### `intervals.json`: the confidence bands

Each headline KPI as a `{mean, lo, hi, p50, n}` interval across replications, plus the
`reps` count and confidence `level`. This is the honest range, read this, not a single
number. See [running.md](running.md).

### `run_meta.json`: the reproducibility stamp

Hashes of the model and plan, the seed, the engine and Python versions, and the exact
dependency set, enough to re-create the run to the number. The in-process `RunResult`
also carries a live `run_meta` dict with `run_id`, `seed`, `replication_index`,
`stock_levels` (ending inventory), and `downtime_seconds_by_machine` (machine downtime
from any [breakdowns](active-control.md)).

## Wiring to another system

You do not have to hand-write any of these. Point a connector at your ERP/MES export and
map its columns onto the plan contract above, see [adapters.md](adapters.md). The event
log's schema is shared by real and simulated runs, which is what makes
[plan-vs-actual reconciliation](adapters.md) possible.

## Operational snapshot readiness

Configure named readiness profiles in a JSON file referenced by
`TWINFLOW_OPERATIONAL_PROFILES_FILE` when starting the service. For the stdio MCP server, pass
`--operational-profiles PATH`. Keep this operator configuration with the other deployment
settings so it is available after a restore. Use a new revision when changing the source rules.

```json
[
  {
    "id": "dispatch",
    "revision": "dispatch-1",
    "site_id": "shop",
    "freshness_rules": [
      {
        "name": "Open order feed",
        "source": "erp",
        "entity_type": "order",
        "maximum_age_seconds": 3600
      }
    ]
  }
]
```

On **Operational data**, enter `shop` as the site and select **dispatch**. An API or MCP client
can request the same profile with `site_id: "shop"` and `decision_profile_id: "dispatch"`.
The snapshot records the profile revision, the applied rules and source watermarks. A request
that selects a profile cannot supply its own rules or field owners. To assess a past cutoff
through REST or MCP, set `historical: true`. Historical snapshots retain their evidence and
freshness assessment with `ready: false`. The workspace uses historical mode when you enter
a cutoff. See the [operational replay guide](enterprise/rm-05/USER-GUIDE.md).

## Cursor-based imports

Use `POST /api/workspace/data/source-batches` to import a mapped source feed incrementally.
Each batch names `site_id`, `source`, `batch_id`, `mapping_revision`, `expected_cursor`,
`next_cursor`, and up to 1,000 normalized `records`. Each record must carry the named site
and source. Use a null expected cursor for the first batch. An empty batch can advance a
cursor after an empty source page.

Twinflow commits the events and the cursor together. Resend the same batch after a lost
response to recover its digest and counts. A stale cursor or an immutable record conflict
returns HTTP 409 and leaves the previous cursor in place. Read it using
`GET /api/workspace/data/source-cursor?site_id=shop&source=erp`. The Python SDK exposes the
same calls as `ingest_source_batch()` and `operational_source_cursor()`. Use a caller with
the `plan` scope to import and the `read` scope to inspect the cursor.

For an offline store, run `twinflow data import-batch --db ops.sqlite batch.json` and
`twinflow data source-cursor --db ops.sqlite --site-id shop --source erp`.

Snapshots include a `source_batches` entry for the active events first imported by each
tracked batch. Each entry keeps the original mapping revision and event identities.
Look up the receipt using `GET /api/workspace/data/source-batches` with `site_id`, `source`,
and `batch_id`, the SDK's `operational_source_batch()`, or
`twinflow data source-batch --db ops.sqlite --site-id shop --source erp BATCH_ID`.

## Forecast calibration

Use a dated holdout and an explicit threshold file to evaluate a model revision for a
decision family. Each versioned forecast row names the site, decision family, model revision,
item, decision time, and point forecast. Each actual names the site, decision family, and item.
Only forecasts made after training and by the evaluation cutoff enter the calibration score.
An outcome must have occurred and been known by the cutoff to count.

Run `twinflow data calibrate examples/data/forecast-calibration.json` to reproduce the
local holdout example. Submit the same document to `POST /api/workspace/data/calibrations`
or `TwinflowClient.calibrate()` to retain the assessment with its inputs. Readers can
reopen it by exact ID through REST or `TwinflowClient.get_calibration()`. The assessment
describes the recorded `assessed_at` time. A report is stale at assessment if that time falls
after the evaluation cutoff plus the policy's validity period. A result awaiting review
still needs sign-off.
In the workspace, open **Data & administration → Operational data → Forecast calibration**,
then assess the example
or select the report request file and choose **Assess and save report**. Use the saved report
link to reopen or export the same assessment later.

```json
{
  "site_id": "shop",
  "decision_family": "rush-order",
  "model_revision": "model-v1",
  "policy_revision": "criteria-v1",
  "training_through": "2026-10-31T23:59:59Z",
  "valid_for_days": 30,
  "minimum_scored": 50,
  "minimum_outcome_coverage": 0.9,
  "maximum_absolute_bias_days": 1,
  "maximum_p90_error_days": 5,
  "minimum_interval_coverage": 0.85,
  "lower_interval_quantile": 0.05,
  "minimum_baseline_improvement": 0
}
```

The report labels unsupported, provisional, stale, and awaiting-review evidence. The
thresholds above illustrate the format. Agree production thresholds and the review
procedure with the responsible planners before accepting the results.

## Daily demand planning

Run `twinflow data forecast-demand examples/data/demand-forecast.json` to compare a
seasonal forecast with the last observed daily value on a held-out week. All input series
end on the declared `history_through` date. Supply an explicit zero for a day with measured
zero demand. A missing observation needs reconciliation before it enters this daily history.
The fixture also reports bias and quantity-weighted absolute error at seven rolling origins.
Relative error is undefined when the observed quantity across those origins is zero.

Each future override names a day, site, item, quantity, owner, and reason. Totals reconcile
from the post-override item forecasts and keep units separate. The report records the
input fingerprint and revision. Methods include `naive`, `moving_average`,
`seasonal_naive` and `intermittent`. These are demand projections for review. Inventory
availability, purchases and production decisions require their own input records and checks.
