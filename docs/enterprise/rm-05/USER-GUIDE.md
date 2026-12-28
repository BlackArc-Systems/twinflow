# RM-05 User Guide

The RM-05 module stores normalized operational facts locally, rebuilds what was knowable at a
historical decision time, and measures dated forecasts after outcomes mature. It uses only the
Python standard library and writes to a SQLite database you choose.

## Try the complete example

From the repository root:

```bash
export PYTHONPATH="$PWD/src"
python -m twinflow.cli.data import --db /tmp/twinflow-operations.db \
  examples/data/operational-events.jsonl
python -m twinflow.cli.data events --db /tmp/twinflow-operations.db \
  --known-at 2026-01-02T23:59:59Z
python -m twinflow.cli.data snapshot --db /tmp/twinflow-operations.db \
  --known-at 2026-01-04T00:00:00Z \
  --freshness-rules examples/data/freshness-rules.json --save
python -m twinflow.cli.data validate-forecasts \
  examples/data/forecasts.json examples/data/actuals.json
```

The `events` command returns retained source records. The snapshot command prints reconciled
entity state, both cutoffs, event lineage, quality diagnostics, source watermarks, freshness,
and a content-derived snapshot ID. Repeating an import reports duplicates; it does not append
copies. Reusing the same source/event/revision identity with different content fails.

Use `--occurred-through` when the business event horizon differs from the knowledge cutoff.
The known-at cutoff always governs ingestion time. For example, the fixture's stock correction
occurred January 2 but was learned January 3, so a January 2 snapshot retains the original
quantity and a January 4 snapshot applies the correction.

## Site-scoped snapshots and field authority

An event may carry a top-level `site_id`. It becomes part of the event identity with
`source`, `event_id`, and `source_revision`, so the same source event IDs can be used at
separate sites without collisions. The `events` and `snapshot` APIs and CLI accept a site
filter. When `site_id` is omitted, snapshot construction selects only legacy unscoped
events; it does not combine records from all sites.

A site snapshot can also name an `authority_revision` and `field_authority`. The map is
entity type → field → owning source. A source's field value is included only when that
source is the configured owner. If multiple sources claim a field with no owner declared,
the field is withheld, `field_authority_conflict` is recorded as an error, and the
snapshot is not ready. The snapshot retains its authority revision and the source of each
resolved field.

For the included fixture, the mapping could assign order fields to `demo-erp` and
operation fields to `demo-mes`:

```json
{
  "authority_revision": "plant-east-map-1",
  "field_authority": {
    "order": {"quantity": "demo-erp", "status": "demo-erp", "promised_date": "demo-erp"},
    "operation": {"order_id": "demo-mes", "completed_quantity": "demo-mes", "status": "demo-mes"},
    "stock": {"quantity": "demo-erp", "unit": "demo-erp"}
  }
}
```

Pass this object as `field_authority` with the matching `site_id` and an authority
revision. The REST snapshot request accepts these fields directly, the Python SDK
`build_snapshot` method accepts them as keyword arguments, and MCP
`build_operational_snapshot` accepts them as tool arguments. The CLI takes a JSON file
with the two keys through `--field-authority`; see the [data command reference](../../cli.md#twinflow-data-importeventssnapshotshowsnapshotvalidate-forecasts).

Saved snapshots can be retrieved by exact ID with `GET /api/workspace/data/snapshots/{snapshot_id}`,
SDK `operational_snapshot(snapshot_id)`, or MCP `get_operational_snapshot`. For a locally
saved snapshot, use `twinflow data show-snapshot --db DB SNAPSHOT_ID`.

## Python API

```python
from datetime import UTC, datetime
from twinflow.data import FreshnessRule, SQLiteEventStore, SnapshotBuilder, load_events

store = SQLiteEventStore("operations.db")
result = store.ingest(load_events("events.jsonl"))
builder = SnapshotBuilder(
    store,
    freshness_rules=[FreshnessRule("MES WIP", 3600, source="mes", entity_type="operation")],
)
snapshot = builder.as_known_at(datetime(2026, 1, 4, tzinfo=UTC), save=True)
```

`EventStore` is the storage protocol for another repository implementation. `raw_record()` on
the SQLite implementation retrieves canonical source lineage by `(source, event_id,
source_revision)`. `snapshot_document()` retrieves an immutable saved snapshot JSON document.

For validation, construct `ForecastRecord` and `ActualRecord` values and call
`score_forecasts()`. An actual with only `censored_at` is counted as censored. An absent actual
or an actual with neither outcome field is counted as missing. Neither contributes to an error
or coverage denominator. Baseline improvement is `(baseline MAE - forecast MAE) / baseline
MAE` on the paired subset and is `null` when no usable baseline exists or baseline MAE is zero.
Set `evaluation_cutoff` to freeze the evidence available to a backtest. An actual can carry
`known_at` for late reports and corrections. `site_id` distinguishes reused identifiers across
sites, and conflicting outcomes at the same revision time are rejected. The report gives
signed error as predicted date minus observed date and includes P90 absolute error.

## Operational limits

The generic reducer merges event payload fields and recognizes `entity_deleted`. A real source
connector must define source ownership, references, units, and event mapping before use. This
increment does not fit models, select holdouts, estimate grouped uncertainty, approve decision
models, monitor drift, or establish customer acceptance. A `ready` snapshot only means its
configured local quality and freshness checks passed.
