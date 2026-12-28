from __future__ import annotations

import itertools
import json
import sqlite3
from datetime import UTC, datetime

import pytest

from twinflow.data import (
    ActualRecord,
    EventConflictError,
    ForecastRecord,
    FreshnessRule,
    SnapshotBuilder,
    SQLiteEventStore,
    parse_event,
    score_forecasts,
)
from twinflow.data.models import SourceBatch
from twinflow.data.repository import snapshot_to_dict


def _event(
    event_id: str,
    revision: str,
    occurred: str,
    ingested: str,
    payload: dict[str, object],
    *,
    supersedes: str | None = None,
    source: str = "erp",
    entity_id: str = "o-1",
):
    return parse_event(
        {
            "source": source,
            "event_id": event_id,
            "source_revision": revision,
            "occurred_at": occurred,
            "ingested_at": ingested,
            "entity_type": "order",
            "entity_id": entity_id,
            "event_type": "updated",
            "payload": payload,
            "supersedes_event_id": supersedes,
        }
    )


def test_ingest_is_idempotent_and_preserves_raw_lineage(tmp_path) -> None:
    store = SQLiteEventStore(tmp_path / "events.db")
    event = _event("e-1", "1", "2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z", {"qty": 2})
    assert store.ingest([event]).inserted == 1
    result = store.ingest([event])
    assert result.duplicates == 1
    assert store.raw_record(event.identity) == event.raw_record

    conflicting = parse_event({**json.loads(event.raw_record), "payload": {"qty": 3}})
    with pytest.raises(EventConflictError):
        store.ingest([conflicting])


def test_batch_lineage_upgrade_preserves_preexisting_snapshot_ids(tmp_path) -> None:
    timestamp = "2026-01-01T00:00:00Z"
    original = _event("original", "1", timestamp, timestamp, {"qty": 2})
    event = parse_event({**json.loads(original.raw_record), "site_id": "north"})
    path = tmp_path / "site-events.sqlite"
    store = SQLiteEventStore(path)
    store.ingest([event])
    known_at = datetime.fromisoformat(timestamp)
    original_snapshot = SnapshotBuilder(store).as_known_at(known_at, site_id="north")
    with sqlite3.connect(path) as connection:
        connection.execute("ALTER TABLE operational_events DROP COLUMN batch_id")
        connection.execute("ALTER TABLE operational_events DROP COLUMN mapping_revision")

    upgraded = SQLiteEventStore(path)
    batch = SourceBatch("north", "erp", "imported", "v1", None, "cursor-1")
    receipt = upgraded.ingest_batch(batch, [event])
    assert (receipt.inserted, receipt.duplicates) == (0, 1)
    assert upgraded.source_batch("north", "erp", "imported") == receipt
    assert upgraded.raw_record(event.identity) == event.raw_record
    rebuilt = SnapshotBuilder(upgraded).as_known_at(known_at, site_id="north")
    assert rebuilt.snapshot_id == original_snapshot.snapshot_id
    assert "source_batches" not in snapshot_to_dict(rebuilt)


def test_snapshot_accepts_opaque_revision_labels_with_unicode_digits(tmp_path) -> None:
    timestamp = "2026-01-01T00:00:00Z"
    event = _event("e-1", "²", timestamp, timestamp, {"qty": 2})
    store = SQLiteEventStore(tmp_path / "events.sqlite")
    store.ingest([event])
    snapshot = SnapshotBuilder(store).as_known_at(datetime.fromisoformat(timestamp))
    assert snapshot.event_identities == (event.identity,)
    assert snapshot.entities[0].values["qty"] == 2


def test_site_replay_migrates_legacy_records_and_keeps_equal_ids_independent(tmp_path) -> None:
    occurred = "2026-01-01T00:00:00Z"
    known_at = datetime.fromisoformat(occurred)
    event = _event("e", "1", occurred, occurred, {"qty": 2})
    path = tmp_path / "legacy.sqlite"
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE operational_events (source TEXT, event_id TEXT, source_revision TEXT, "
            "occurred_at TEXT, ingested_at TEXT, entity_type TEXT, entity_id TEXT, "
            "event_type TEXT, "
            "payload_json TEXT, supersedes_event_id TEXT, raw_record TEXT, raw_digest TEXT, "
            "PRIMARY KEY (source,event_id,source_revision))"
        )
        connection.execute(
            "INSERT INTO operational_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                *event.identity,
                known_at.isoformat(),
                known_at.isoformat(),
                "order",
                "o-1",
                "updated",
                '{"qty":2}',
                None,
                event.raw_record,
                event.raw_digest,
            ),
        )

    store = SQLiteEventStore(path)
    first = parse_event({**json.loads(event.raw_record), "site_id": "north"})
    second = parse_event(
        {**json.loads(first.raw_record), "site_id": "south", "payload": {"qty": 9}}
    )
    assert store.ingest([second, first]).inserted == 2
    assert store.raw_record(second.identity) == second.raw_record
    assert store.raw_record(event.identity) == event.raw_record
    builder = SnapshotBuilder(store, freshness_rules=(FreshnessRule("ERP", 60, source="erp"),))
    north = builder.as_known_at(known_at, site_id="north")
    south = builder.as_known_at(known_at, site_id="south")
    assert north.ready and south.ready and north.snapshot_id != south.snapshot_id
    equivalent = SnapshotBuilder(
        store, freshness_rules=(FreshnessRule("ERP", 60.0, source="erp"),)
    ).as_known_at(known_at, site_id="north")
    assert equivalent.snapshot_id == north.snapshot_id
    assert (
        north.snapshot_id
        != SnapshotBuilder(store, freshness_rules=(FreshnessRule("ERP", 90, source="erp"),))
        .as_known_at(known_at, site_id="north")
        .snapshot_id
    )
    assert north.event_identities == (first.identity,)
    assert south.event_identities == (second.identity,)
    assert south.entities[0].values["qty"] == 9
    assert builder.as_known_at(known_at, site_id="empty").freshness.status == "missing"
    assert builder.as_known_at(known_at).event_identities == (event.identity,)


def test_scoped_overlap_requires_field_owners_and_retains_source_lineage(tmp_path) -> None:
    now = "2026-01-01T00:00:00Z"
    original = _event("one", "1", now, now, {"qty": 2, "price": 60})
    erp = parse_event({**json.loads(original.raw_record), "site_id": "shop"})
    mes = parse_event(
        {
            **json.loads(erp.raw_record),
            "source": "mes",
            "payload": {"qty": 9, "state": "held"},
        }
    )
    store = SQLiteEventStore(tmp_path / "events.sqlite")
    store.ingest([mes, erp])
    builder = SnapshotBuilder(store, freshness_rules=(FreshnessRule("ERP", 60, source="erp"),))
    known_at = datetime.fromisoformat(now)
    disputed = builder.as_known_at(known_at, site_id="shop")
    assert not disputed.ready
    assert disputed.quality.diagnostics[0].code == "field_authority_conflict"
    assert disputed.entities[0].values == {"price": 60, "state": "held"}

    snapshot = builder.as_known_at(
        known_at,
        site_id="shop",
        authority_revision="mapping-1",
        field_authority={"order": {"qty": "erp"}},
        save=True,
    )
    assert snapshot.ready and snapshot.entities[0].values["qty"] == 2
    assert snapshot.entities[0].field_sources["qty"] == erp.identity
    assert snapshot.entities[0].field_sources["state"] == mes.identity
    document = json.loads(store.snapshot_document(snapshot.snapshot_id))
    assert document["field_authority"] == {"order": {"qty": "erp"}}
    assert document["entities"][0]["field_sources"]["qty"] == list(erp.identity)
    missing_owner = builder.as_known_at(
        known_at,
        site_id="shop",
        authority_revision="mapping-2",
        field_authority={"order": {"qty": "other-erp"}},
    )
    assert not missing_owner.ready and "qty" not in missing_owner.entities[0].values
    assert missing_owner.quality.diagnostics[0].code == "field_authority_missing"


def test_known_at_prevents_late_correction_leakage(tmp_path) -> None:
    original = _event("bad", "1", "2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z", {"qty": 2})
    correction = _event(
        "fix",
        "1",
        "2026-01-01T00:02:00Z",
        "2026-01-03T00:00:00Z",
        {"qty": 5},
        supersedes="bad",
    )
    store = SQLiteEventStore(tmp_path / "events.db")
    store.ingest([correction, original])
    builder = SnapshotBuilder(store)
    before = builder.as_known_at(datetime(2026, 1, 2, tzinfo=UTC))
    after = builder.as_known_at(datetime(2026, 1, 4, tzinfo=UTC))
    assert before.entities[0].values["qty"] == 2
    assert after.entities[0].values["qty"] == 5
    assert original.identity not in after.event_identities


def test_snapshot_is_deterministic_under_reordering_and_revisions(tmp_path) -> None:
    events = [
        _event("e", "2", "2026-01-01T00:00:00Z", "2026-01-01T02:00:00Z", {"qty": 4}),
        _event("e", "1", "2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z", {"qty": 3}),
        _event("status", "1", "2026-01-02T00:00:00Z", "2026-01-02T00:01:00Z", {"status": "open"}),
    ]
    expected: tuple[str, dict[str, object]] | None = None
    for index, shuffled in enumerate(itertools.permutations(events)):
        store = SQLiteEventStore(tmp_path / f"events-{index}.db")
        store.ingest(shuffled)
        snapshot = SnapshotBuilder(store).as_known_at(datetime(2026, 1, 3, tzinfo=UTC))
        observed = (snapshot.snapshot_id, dict(snapshot.entities[0].values))
        expected = observed if expected is None else expected
        assert observed == expected
    assert expected is not None and expected[1] == {"qty": 4, "status": "open"}


def test_invalid_correction_chain_preserves_original_fact(tmp_path) -> None:
    store = SQLiteEventStore(tmp_path / "events.db")
    when = "2026-01-01T00:00:00Z"
    original = _event("original", "1", when, when, {"qty": 2})
    invalid = _event("invalid", "1", when, when, {"qty": 9}, supersedes="original", entity_id="o-2")
    child = _event("child", "1", when, when, {"qty": 10}, supersedes="invalid", entity_id="o-2")
    store.ingest([child, original, invalid])

    snapshot = SnapshotBuilder(store).as_known_at(datetime(2026, 1, 2, tzinfo=UTC))

    assert snapshot.event_identities == (original.identity,)
    assert snapshot.entities[0].values == {"qty": 2}
    assert {item.code for item in snapshot.quality.diagnostics} == {
        "correction_entity_mismatch",
        "invalid_correction_ancestor",
    }


def test_snapshot_freshness_distinguishes_unconfigured_missing_stale_and_fresh(tmp_path) -> None:
    store = SQLiteEventStore(tmp_path / "events.db")
    as_of = datetime(2026, 1, 2, tzinfo=UTC)
    builder = SnapshotBuilder(store, freshness_rules=[FreshnessRule("orders", 3600, source="erp")])
    assert SnapshotBuilder(store).as_known_at(as_of).freshness.status == "unconfigured"
    assert not SnapshotBuilder(store).as_known_at(as_of).ready
    assert builder.as_known_at(as_of).freshness.status == "missing"
    old = "2026-01-01T00:00:00Z"
    store.ingest([_event("old", "1", old, old, {"qty": 2})])
    assert builder.as_known_at(as_of).freshness.status == "stale"
    recent = "2026-01-01T23:45:00Z"
    store.ingest([_event("recent", "1", recent, recent, {"qty": 3})])
    assert builder.as_known_at(as_of).ready


def test_occurrence_cutoff_and_freshness_are_explicit(tmp_path) -> None:
    store = SQLiteEventStore(tmp_path / "events.db")
    store.ingest([_event("e", "1", "2026-01-02T00:00:00Z", "2026-01-01T00:00:00Z", {"qty": 1})])
    snapshot = SnapshotBuilder(
        store, freshness_rules=[FreshnessRule("orders", 3600, source="erp")]
    ).as_known_at(
        datetime(2026, 1, 3, tzinfo=UTC), occurred_through=datetime(2026, 1, 1, tzinfo=UTC)
    )
    assert not snapshot.entities
    assert snapshot.freshness.items[0].status == "missing"
    assert not snapshot.ready


def test_equivalent_source_time_offsets_share_cutoff_semantics(tmp_path) -> None:
    store = SQLiteEventStore(tmp_path / "events.db")
    store.ingest(
        [
            _event(
                "e",
                "1",
                "2025-12-31T19:00:00-05:00",
                "2025-12-31T19:01:00-05:00",
                {"qty": 1},
            )
        ]
    )
    included = SnapshotBuilder(store).as_known_at(datetime(2026, 1, 1, 0, 1, tzinfo=UTC))
    excluded = SnapshotBuilder(store).as_known_at(datetime(2026, 1, 1, 0, 0, 30, tzinfo=UTC))
    assert included.entities[0].values["qty"] == 1
    assert not excluded.entities


def test_backtest_scores_mature_rows_and_retains_unknowns() -> None:
    forecasts = [
        ForecastRecord(
            "a",
            datetime(2026, 1, 1, tzinfo=UTC),
            datetime(2026, 1, 5, tzinfo=UTC),
            {0.9: datetime(2026, 1, 8, tzinfo=UTC)},
            baseline_date=datetime(2026, 1, 10, tzinfo=UTC),
        ),
        ForecastRecord("b", datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 7, tzinfo=UTC)),
        ForecastRecord("c", datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 7, tzinfo=UTC)),
    ]
    report = score_forecasts(
        forecasts,
        [
            ActualRecord("a", observed_date=datetime(2026, 1, 6, tzinfo=UTC)),
            ActualRecord("b", censored_at=datetime(2026, 2, 1, tzinfo=UTC)),
        ],
    )
    assert (report.scored_count, report.censored_count, report.missing_count) == (1, 1, 1)
    assert report.mean_absolute_error_days == 1
    assert report.quantile_coverage[0].empirical_coverage == 1
    assert report.baseline_improvement_fraction == pytest.approx(0.75)


def test_backtest_uses_the_outcome_revision_known_at_cutoff_and_site() -> None:
    def day(value: int) -> datetime:
        return datetime(2026, 1, value, tzinfo=UTC)

    forecasts = [
        ForecastRecord("same", day(1), day(5), segment="flow", site_id="east"),
        ForecastRecord("same", day(1), day(5), segment="flow", site_id="west"),
        ForecastRecord("same", day(9), day(10), site_id="east"),
    ]
    actuals = [
        ActualRecord("same", observed_date=day(6), known_at=day(8), site_id="east"),
        ActualRecord("same", observed_date=day(4), known_at=day(5), site_id="east"),
        ActualRecord("same", observed_date=day(7), known_at=day(8), site_id="west"),
    ]
    report = score_forecasts(forecasts, actuals, evaluation_cutoff=day(7))
    assert report.evaluation_cutoff == day(7)
    assert report.scored_count == 1 and report.missing_count == 1 and report.ineligible_count == 1
    assert report.post_cutoff_count == 1
    assert report.mean_signed_error_days == 1
    assert report.p90_absolute_error_days == 1
    assert report.segments["flow"].scored_count == 1


def test_backtest_rejects_conflicting_outcome_revisions() -> None:
    def date(value: int) -> datetime:
        return datetime(2026, 1, value, tzinfo=UTC)

    with pytest.raises(ValueError, match="Conflicting outcome revisions"):
        score_forecasts(
            [ForecastRecord("item", date(1), date(4))],
            [
                ActualRecord("item", observed_date=date(4), known_at=date(6)),
                ActualRecord("item", observed_date=date(5), known_at=date(6)),
            ],
        )


def test_forecast_replays_do_not_reweight_paired_baselines_or_interval_coverage() -> None:
    def date(value: int) -> datetime:
        return datetime(2026, 1, value, tzinfo=UTC)

    item = ForecastRecord(
        "item",
        date(1),
        date(6),
        {0.05: date(2), 0.95: date(9)},
        baseline_date=date(10),
        segment="shop",
        model_revision="candidate-1",
    )
    actual = ActualRecord("item", observed_date=date(5), known_at=date(6))
    scored = score_forecasts([item, item], [actual, actual], evaluation_cutoff=date(7))
    assert scored.duplicate_forecast_count == 1
    assert scored.scored_count == scored.baseline_count == 1
    interval = scored.segments["shop"].interval_coverage[0]
    assert (interval.lower, interval.upper, interval.covered, interval.count) == (0.05, 0.95, 1, 1)
    with pytest.raises(ValueError, match="Conflicting forecasts"):
        score_forecasts(
            [
                item,
                ForecastRecord("item", date(1), date(7), model_revision="candidate-1"),
            ],
            [actual],
        )
