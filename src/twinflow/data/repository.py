"""SQLite repository for immutable operational records and snapshots."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from typing import Protocol

from twinflow.data.errors import EventConflictError, EventValidationError, SnapshotConflictError
from twinflow.data.ingest import parse_event
from twinflow.data.models import (
    EventIdentity,
    IngestResult,
    OperationalEvent,
    Snapshot,
    SourceBatch,
    SourceBatchReceipt,
)

_EVENT_COLUMNS = (
    "source,event_id,source_revision,occurred_at,ingested_at,entity_type,"
    "entity_id,event_type,payload_json,supersedes_event_id,raw_record,raw_digest"
)
_EVENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS operational_events (
    site_id TEXT NOT NULL, source TEXT NOT NULL, event_id TEXT NOT NULL,
    source_revision TEXT NOT NULL, occurred_at TEXT NOT NULL, ingested_at TEXT NOT NULL,
    entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL, supersedes_event_id TEXT, raw_record TEXT NOT NULL,
    raw_digest TEXT NOT NULL, batch_id TEXT, mapping_revision TEXT,
    PRIMARY KEY (site_id,source,event_id,source_revision)
)"""


class EventStore(Protocol):
    """Replaceable persistence boundary for normalized operational records."""

    def ingest(self, events: Iterable[OperationalEvent]) -> IngestResult: ...

    def events(
        self,
        *,
        known_at: datetime | None = None,
        occurred_through: datetime | None = None,
        site_id: str | None = None,
    ) -> tuple[OperationalEvent, ...]: ...

    def raw_record(self, identity: EventIdentity) -> str | None: ...

    def save_snapshot(self, snapshot: Snapshot) -> None: ...

    def snapshot_document(self, snapshot_id: str) -> str | None: ...


class SQLiteEventStore:
    """Local durable store; each operation owns and closes its connection."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def ingest(self, events: Iterable[OperationalEvent]) -> IngestResult:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            return self._ingest_events(connection, events)

    def ingest_batch(
        self, batch: SourceBatch, events: Iterable[OperationalEvent]
    ) -> SourceBatchReceipt:
        """Commit the facts, receipt and next source cursor together."""
        rows = tuple(events)
        scope = (batch.site_id, batch.source)
        if not all(
            value.strip()
            for value in (*scope, batch.batch_id, batch.mapping_revision, batch.next_cursor)
        ):
            raise EventValidationError("Source batch identifiers and next cursor must be non-empty")
        if batch.next_cursor == batch.expected_cursor:
            raise EventValidationError("Next cursor must advance the committed source cursor")
        if len(rows) > 1000 or any((event.site_id, event.source) != scope for event in rows):
            raise EventValidationError(
                "Submit at most 1000 events from the declared site and source"
            )
        digest = hashlib.sha256(
            json.dumps(
                [asdict(batch), sorted((event.identity, event.raw_digest) for event in rows)],
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            previous = connection.execute(
                "SELECT digest, inserted, duplicates FROM operational_batches "
                "WHERE site_id=? AND source=? AND batch_id=?",
                (*scope, batch.batch_id),
            ).fetchone()
            if previous is not None:
                if previous[0] != digest:
                    raise EventConflictError(
                        "Source batch ID already committed with different inputs"
                    )
                return SourceBatchReceipt(batch, digest, previous[1], previous[2])
            position = connection.execute(
                "SELECT cursor FROM operational_source_cursors WHERE site_id=? AND source=?",
                scope,
            ).fetchone()
            if batch.expected_cursor != (position[0] if position else None):
                raise EventConflictError(
                    "Source cursor changed. Resume from the last committed cursor"
                )
            counts = self._ingest_events(connection, rows, batch)
            connection.execute(
                "INSERT INTO operational_batches "
                "(site_id,source,batch_id,digest,inserted,duplicates,batch_json) "
                "VALUES (?,?,?,?,?,?,?)",
                (
                    *scope,
                    batch.batch_id,
                    digest,
                    counts.inserted,
                    counts.duplicates,
                    json.dumps(asdict(batch)),
                ),
            )
            connection.execute(
                "INSERT INTO operational_source_cursors (site_id,source,cursor) VALUES (?,?,?) "
                "ON CONFLICT(site_id,source) DO UPDATE SET cursor=excluded.cursor",
                (*scope, batch.next_cursor),
            )
        return SourceBatchReceipt(batch, digest, counts.inserted, counts.duplicates)

    def source_batch(self, site_id: str, source: str, batch_id: str) -> SourceBatchReceipt | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT batch_json,digest,inserted,duplicates FROM operational_batches "
                "WHERE site_id=? AND source=? AND batch_id=?",
                (site_id, source, batch_id),
            ).fetchone()
        if row is None:
            return None
        return SourceBatchReceipt(SourceBatch(**json.loads(row[0])), row[1], row[2], row[3])

    def source_cursor(self, site_id: str, source: str) -> str | None:
        """Read the position of one source feed for restart or reconciliation."""
        with self._connection() as connection:
            row = connection.execute(
                "SELECT cursor FROM operational_source_cursors WHERE site_id=? AND source=?",
                (site_id, source),
            ).fetchone()
        return row[0] if row is not None else None

    @staticmethod
    def _ingest_events(
        connection: sqlite3.Connection,
        events: Iterable[OperationalEvent],
        batch: SourceBatch | None = None,
    ) -> IngestResult:
        inserted = 0
        duplicates = 0
        for event in events:
            row = connection.execute(
                "SELECT raw_digest FROM operational_events "
                "WHERE site_id=? AND source=? AND event_id=? AND source_revision=?",
                (event.site_id, event.source, event.event_id, event.source_revision),
            ).fetchone()
            if row is not None:
                if row[0] != event.raw_digest:
                    raise EventConflictError(
                        f"event identity has different content: {event.identity}"
                    )
                duplicates += 1
                continue
            connection.execute(
                f"INSERT INTO operational_events (site_id,{_EVENT_COLUMNS},"  # noqa: S608
                "batch_id,mapping_revision) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    event.site_id,
                    event.source,
                    event.event_id,
                    event.source_revision,
                    event.occurred_at.isoformat(),
                    event.ingested_at.isoformat(),
                    event.entity_type,
                    event.entity_id,
                    event.event_type,
                    json.dumps(dict(event.payload), sort_keys=True, separators=(",", ":")),
                    event.supersedes_event_id,
                    event.raw_record,
                    event.raw_digest,
                    batch.batch_id if batch else None,
                    batch.mapping_revision if batch else None,
                ),
            )
            inserted += 1
        return IngestResult(inserted=inserted, duplicates=duplicates)

    def events(
        self,
        *,
        known_at: datetime | None = None,
        occurred_through: datetime | None = None,
        site_id: str | None = None,
    ) -> tuple[OperationalEvent, ...]:
        clauses = []
        values = []
        if known_at is not None:
            clauses.append("ingested_at <= ?")
            values.append(known_at.isoformat())
        if occurred_through is not None:
            clauses.append("occurred_at <= ?")
            values.append(occurred_through.isoformat())
        if site_id is not None:
            clauses.append("site_id = ?")
            values.append(site_id)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT site_id,raw_record,raw_digest,batch_id,mapping_revision "  # noqa: S608
                "FROM operational_events" + where,
                values,
            ).fetchall()
        events = []
        for site, raw, digest, batch_id, mapping_revision in rows:
            record = json.loads(raw)
            # Legacy imports could carry unrelated fields named site_id.
            record.pop("site_id", None)
            event = parse_event(record)
            events.append(
                replace(
                    event,
                    site_id=site,
                    raw_record=raw,
                    raw_digest=digest,
                    batch_id=batch_id,
                    mapping_revision=mapping_revision,
                )
            )
        return tuple(events)

    def raw_record(self, identity: EventIdentity) -> str | None:
        """Return the immutable canonical source record for lineage inspection."""
        with self._connection() as connection:
            row = connection.execute(
                "SELECT raw_record FROM operational_events "
                "WHERE site_id=? AND source=? AND event_id=? AND source_revision=?",
                identity if len(identity) == 4 else ("", *identity),
            ).fetchone()
        return str(row[0]) if row is not None else None

    def save_snapshot(self, snapshot: Snapshot) -> None:
        document = json.dumps(snapshot_to_dict(snapshot), sort_keys=True, separators=(",", ":"))
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT document FROM operational_snapshots WHERE snapshot_id=?",
                (snapshot.snapshot_id,),
            ).fetchone()
            if row is not None and row[0] != document:
                raise SnapshotConflictError(
                    f"snapshot ID has different content: {snapshot.snapshot_id}"
                )
            if row is None:
                connection.execute(
                    "INSERT INTO operational_snapshots(snapshot_id,document) VALUES (?,?)",
                    (snapshot.snapshot_id, document),
                )

    def snapshot_document(self, snapshot_id: str) -> str | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT document FROM operational_snapshots WHERE snapshot_id=?", (snapshot_id,)
            ).fetchone()
        return str(row[0]) if row is not None else None

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path)
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            names = {row[1] for row in connection.execute("PRAGMA table_info(operational_events)")}
            if names and "site_id" not in names:
                connection.execute("ALTER TABLE operational_events RENAME TO operational_events_v1")
                connection.execute(_EVENT_SCHEMA)
                connection.execute(
                    f"INSERT INTO operational_events (site_id,{_EVENT_COLUMNS}) "  # noqa: S608
                    f"SELECT '',{_EVENT_COLUMNS} FROM operational_events_v1"
                )
                connection.execute("DROP TABLE operational_events_v1")
            elif names and "batch_id" not in names:
                connection.execute("ALTER TABLE operational_events ADD COLUMN batch_id TEXT")
                connection.execute(
                    "ALTER TABLE operational_events ADD COLUMN mapping_revision TEXT"
                )
            connection.execute(_EVENT_SCHEMA)
            connection.execute(
                "CREATE INDEX IF NOT EXISTS operational_events_cutoff "
                "ON operational_events(ingested_at, occurred_at)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS operational_events_site_cutoff "
                "ON operational_events(site_id, ingested_at, occurred_at)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS operational_snapshots ("
                "snapshot_id TEXT PRIMARY KEY, document TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS operational_batches ("
                "site_id TEXT NOT NULL, source TEXT NOT NULL, batch_id TEXT NOT NULL, "
                "digest TEXT NOT NULL, inserted INTEGER NOT NULL, duplicates INTEGER NOT NULL, "
                "batch_json TEXT NOT NULL, PRIMARY KEY (site_id,source,batch_id))"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS operational_source_cursors ("
                "site_id TEXT NOT NULL, source TEXT NOT NULL, cursor TEXT NOT NULL, "
                "PRIMARY KEY (site_id,source))"
            )


def snapshot_to_dict(snapshot: Snapshot) -> dict[str, object]:
    """Convert a snapshot and nested value objects to a JSON-ready dictionary."""
    return {
        "snapshot_id": snapshot.snapshot_id,
        **({"site_id": snapshot.site_id} if snapshot.site_id else {}),
        **(
            {
                "decision_profile": dict(
                    zip(("id", "revision"), snapshot.decision_profile, strict=True)
                )
            }
            if snapshot.decision_profile
            else {}
        ),
        **({"status": "historical"} if snapshot.historical else {}),
        **(
            {
                "authority_revision": snapshot.authority_revision,
                "field_authority": {
                    kind: dict(fields) for kind, fields in snapshot.field_authority.items()
                },
            }
            if snapshot.authority_revision is not None
            else {}
        ),
        "known_at": snapshot.known_at.isoformat(),
        "occurred_through": snapshot.occurred_through.isoformat(),
        "source_watermarks": {
            key: value.isoformat() for key, value in snapshot.source_watermarks.items()
        },
        "entities": [
            {
                "entity_type": entity.entity_type,
                "entity_id": entity.entity_id,
                "values": dict(entity.values),
                **(
                    {
                        "field_sources": {
                            name: list(identity) for name, identity in entity.field_sources.items()
                        }
                    }
                    if entity.field_sources
                    else {}
                ),
            }
            for entity in snapshot.entities
        ],
        "event_identities": [list(identity) for identity in snapshot.event_identities],
        **(
            {
                "source_batches": [
                    {
                        "site_id": batch.site_id,
                        "source": batch.source,
                        "batch_id": batch.batch_id,
                        "mapping_revision": batch.mapping_revision,
                        "event_identities": [list(identity) for identity in batch.event_identities],
                    }
                    for batch in snapshot.source_batches
                ]
            }
            if snapshot.source_batches
            else {}
        ),
        "quality": {
            "event_count": snapshot.quality.event_count,
            "error_count": snapshot.quality.error_count,
            "diagnostics": [
                {
                    "code": item.code,
                    "severity": item.severity,
                    "message": item.message,
                    "event_identity": list(item.event_identity) if item.event_identity else None,
                }
                for item in snapshot.quality.diagnostics
            ],
        },
        "freshness": {
            "as_of": snapshot.freshness.as_of.isoformat(),
            "status": snapshot.freshness.status,
            "ready": snapshot.freshness.ready,
            **(
                {"rules": [asdict(rule) for rule in snapshot.freshness_rules]}
                if snapshot.freshness_rules
                else {}
            ),
            "items": [
                {
                    "name": item.name,
                    "status": item.status,
                    "latest_occurred_at": item.latest_occurred_at.isoformat()
                    if item.latest_occurred_at
                    else None,
                    "age_seconds": item.age_seconds,
                }
                for item in snapshot.freshness.items
            ],
        },
        "ready": snapshot.ready,
    }
