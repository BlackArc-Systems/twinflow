"""Deterministic known-at snapshot reconciliation and quality assessment."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from types import MappingProxyType
from typing import TypeAlias

from twinflow.data.ingest import MAX_IDENTIFIER_LENGTH
from twinflow.data.models import (
    DataDiagnostic,
    DataQualityReport,
    EntityState,
    EventIdentity,
    FreshnessAssessment,
    FreshnessItem,
    FreshnessRule,
    JsonValue,
    OperationalEvent,
    Snapshot,
    SourceBatchLineage,
    immutable_mapping,
)
from twinflow.data.repository import EventStore, snapshot_to_dict

_EventKey: TypeAlias = tuple[str, str]


class SnapshotBuilder:
    """Build content-addressed state while excluding facts learned after the cutoff."""

    def __init__(
        self,
        store: EventStore,
        *,
        freshness_rules: Iterable[FreshnessRule] = (),
        delayed_after_seconds: float = 86_400.0,
    ) -> None:
        self._store = store
        rules = tuple(freshness_rules)
        if not math.isfinite(delayed_after_seconds) or delayed_after_seconds < 0:
            raise ValueError("delayed_after_seconds must be non-negative")
        if any(
            not math.isfinite(rule.maximum_age_seconds) or rule.maximum_age_seconds < 0
            for rule in rules
        ):
            raise ValueError("freshness maximum ages must be non-negative")
        self._freshness_rules = tuple(
            replace(rule, maximum_age_seconds=float(rule.maximum_age_seconds)) for rule in rules
        )
        self._delayed_after_seconds = delayed_after_seconds

    def as_known_at(
        self,
        known_at: datetime,
        *,
        occurred_through: datetime | None = None,
        site_id: str | None = None,
        authority_revision: str | None = None,
        field_authority: Mapping[str, Mapping[str, str]] | None = None,
        decision_profile: tuple[str, str] | None = None,
        historical: bool = False,
        save: bool = False,
    ) -> Snapshot:
        """Build a reproducible snapshot from facts available at `known_at`."""
        known_at = _aware_utc(known_at, "known_at")
        through = _aware_utc(occurred_through or known_at, "occurred_through")
        if site_id is not None and (not site_id.strip() or len(site_id) > MAX_IDENTIFIER_LENGTH):
            raise ValueError("site_id must be a non-empty identifier up to 256 characters")
        if field_authority is not None and not isinstance(field_authority, Mapping):
            raise ValueError("field_authority must map entity types to field owners")
        authority: dict[str, dict[str, str]] = {}
        for kind, fields in (field_authority or {}).items():
            if not isinstance(fields, Mapping) or not fields:
                raise ValueError(
                    "Each field authority entity type must name one or more field owners"
                )
            authority[kind] = dict(fields)
        if authority or authority_revision is not None:
            if not site_id or not authority or not isinstance(authority_revision, str):
                raise ValueError("Field authority requires a site, a revision, and field owners")
            identifiers = [authority_revision, *authority]
            for fields in authority.values():
                identifiers.extend(fields)
                identifiers.extend(fields.values())
            if any(
                not isinstance(item, str) or not item.strip() or len(item) > MAX_IDENTIFIER_LENGTH
                for item in identifiers
            ):
                raise ValueError("Invalid field authority identifier")
        events = self._store.events(
            known_at=known_at, occurred_through=through, site_id=site_id or ""
        )
        active_list, diagnostics = _active_events(
            tuple(sorted(events, key=_event_order)), self._delayed_after_seconds
        )
        active = tuple(sorted(active_list, key=_event_order))
        if site_id:
            entities = _scoped_entities(active, authority, diagnostics)
        else:
            entities = _legacy_entities(active)
        watermarks: dict[str, datetime] = {}
        batches: dict[tuple[str, str, str, str], list[EventIdentity]] = defaultdict(list)
        for event in active:
            watermarks[event.source] = max(
                watermarks.get(event.source, event.ingested_at), event.ingested_at
            )
            if event.batch_id is not None and event.mapping_revision is not None:
                batch = event.site_id, event.source, event.batch_id, event.mapping_revision
                batches[batch].append(event.identity)
        quality = DataQualityReport(len(events), tuple(diagnostics))
        freshness = _assess_freshness(active, known_at, self._freshness_rules)
        provisional = Snapshot(
            snapshot_id="",
            known_at=known_at,
            occurred_through=through,
            source_watermarks=MappingProxyType(dict(watermarks)),
            entities=entities,
            event_identities=tuple(event.identity for event in active),
            quality=quality,
            freshness=freshness,
            site_id=site_id or "",
            authority_revision=authority_revision,
            field_authority=MappingProxyType(
                {kind: MappingProxyType(fields) for kind, fields in authority.items()}
            ),
            freshness_rules=self._freshness_rules,
            decision_profile=decision_profile,
            historical=historical,
            source_batches=tuple(
                SourceBatchLineage(*batch, tuple(identities))
                for batch, identities in sorted(batches.items())
            ),
        )
        digest_input = snapshot_to_dict(provisional)
        digest_input.pop("snapshot_id")
        snapshot_id = (
            "snap-"
            + hashlib.sha256(
                json.dumps(digest_input, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()[:20]
        )
        snapshot = replace(provisional, snapshot_id=snapshot_id)
        if save:
            self._store.save_snapshot(snapshot)
        return snapshot


def _legacy_entities(active: Iterable[OperationalEvent]) -> tuple[EntityState, ...]:
    state: dict[tuple[str, str], dict[str, JsonValue]] = {}
    for event in active:
        key = (event.entity_type, event.entity_id)
        if event.event_type == "entity_deleted":
            state.pop(key, None)
            continue
        entity = state.setdefault(key, {})
        for name, value in event.payload.items():
            if value is None:
                entity.pop(name, None)
            else:
                entity[name] = value
    return tuple(
        EntityState(kind, identifier, immutable_mapping(values))
        for (kind, identifier), values in sorted(state.items())
    )


def _scoped_entities(
    active: Iterable[OperationalEvent],
    authority: Mapping[str, Mapping[str, str]],
    diagnostics: list[DataDiagnostic],
) -> tuple[EntityState, ...]:
    source_states: dict[tuple[str, str], dict[str, dict[str, tuple[JsonValue, EventIdentity]]]] = (
        defaultdict(dict)
    )
    for event in active:
        key = (event.entity_type, event.entity_id)
        states = source_states[key].setdefault(event.source, {})
        if event.event_type == "entity_deleted":
            states.update({name: (None, event.identity) for name in states})
            continue
        states.update({name: (value, event.identity) for name, value in event.payload.items()})
    entities = []
    for (kind, identifier), sources in sorted(source_states.items()):
        fields: dict[str, dict[str, tuple[JsonValue, EventIdentity]]] = defaultdict(dict)
        for source in sorted(sources):
            for name, entry in sources[source].items():
                fields[name][source] = entry
        values: dict[str, JsonValue] = {}
        origins: dict[str, EventIdentity] = {}
        owners = authority.get(kind, {})
        for name, candidates in sorted(fields.items()):
            owner = owners.get(name)
            if owner is not None and owner not in candidates:
                diagnostics.append(
                    DataDiagnostic(
                        "field_authority_missing",
                        "error",
                        f"Source {owner} did not supply {kind} {identifier} field {name}",
                        next(iter(candidates.values()))[1],
                    )
                )
                continue
            if owner is None and len(candidates) > 1:
                diagnostics.append(
                    DataDiagnostic(
                        "field_authority_conflict",
                        "error",
                        f"Multiple sources claim {kind} {identifier} field {name}",
                        next(iter(candidates.values()))[1],
                    )
                )
                continue
            value, identity = (
                candidates[owner] if owner is not None else next(iter(candidates.values()))
            )
            if value is not None:
                values[name] = value
                origins[name] = identity
        if values:
            entities.append(
                EntityState(kind, identifier, immutable_mapping(values), MappingProxyType(origins))
            )
    return tuple(entities)


def _active_events(
    events: tuple[OperationalEvent, ...], delayed_after_seconds: float
) -> tuple[list[OperationalEvent], list[DataDiagnostic]]:
    diagnostics: list[DataDiagnostic] = []
    by_identity: dict[_EventKey, list[OperationalEvent]] = defaultdict(list)
    for event in events:
        by_identity[(event.source, event.event_id)].append(event)
        lag = (event.ingested_at - event.occurred_at).total_seconds()
        if lag < 0:
            diagnostics.append(
                DataDiagnostic(
                    "future_occurrence", "error", "occurred_at follows ingested_at", event.identity
                )
            )
        elif lag > delayed_after_seconds:
            diagnostics.append(
                DataDiagnostic(
                    "delayed_ingestion",
                    "warning",
                    f"ingestion lag is {lag:.0f} seconds",
                    event.identity,
                )
            )
        if not event.payload:
            diagnostics.append(
                DataDiagnostic("empty_payload", "warning", "event payload is empty", event.identity)
            )
    latest: dict[_EventKey, OperationalEvent] = {}
    for key, revisions in by_identity.items():
        latest[key] = max(
            revisions,
            key=lambda item: (_natural_revision(item.source_revision), item.source_revision),
        )
        numeric = sorted(
            int(item.source_revision) for item in revisions if item.source_revision.isdecimal()
        )
        if numeric and any(b - a != 1 for a, b in zip(numeric, numeric[1:], strict=False)):
            diagnostics.append(
                DataDiagnostic("revision_gap", "warning", f"revision gap for {key[0]}:{key[1]}")
            )
    edges: dict[_EventKey, _EventKey] = {}
    rejected: dict[_EventKey, tuple[str, str]] = {}
    for key, event in latest.items():
        if event.supersedes_event_id is None:
            continue
        target = (event.source, event.supersedes_event_id)
        previous = latest.get(target)
        if previous is None:
            rejected[key] = ("unresolved_correction", f"unknown superseded event {target}")
        elif (previous.entity_type, previous.entity_id) != (event.entity_type, event.entity_id):
            rejected[key] = (
                "correction_entity_mismatch",
                "correction targets a different entity",
            )
        else:
            edges[key] = target
    _validate_correction_chains(edges, rejected)
    diagnostics.extend(
        DataDiagnostic(code, "error", message, latest[key].identity)
        for key, (code, message) in sorted(rejected.items())
    )
    suppressed = {target for key, target in edges.items() if key not in rejected}
    active = [
        event for key, event in latest.items() if key not in suppressed and key not in rejected
    ]
    return active, diagnostics


def _validate_correction_chains(
    edges: dict[_EventKey, _EventKey], rejected: dict[_EventKey, tuple[str, str]]
) -> None:
    """Classify every chain once, without recursion or suppressing facts via invalid edges."""
    accepted: set[_EventKey] = set()
    for start in edges:
        path: dict[_EventKey, int] = {}
        key = start
        while key in edges and key not in accepted and key not in rejected:
            if key in path:
                cycle_start = path[key]
                for member, index in path.items():
                    if index >= cycle_start:
                        rejected[member] = ("correction_cycle", "corrections contain a cycle")
                break
            path[key] = len(path)
            key = edges[key]
        if key in rejected:
            for member in path:
                rejected.setdefault(
                    member,
                    ("invalid_correction_ancestor", "correction depends on a rejected correction"),
                )
        else:
            accepted.update(path)


def _natural_revision(value: str) -> tuple[tuple[int, int | str], ...]:
    return tuple(
        (0, int(part)) if part.isdecimal() else (1, part) for part in re.split(r"(\d+)", value)
    )


def _event_order(
    event: OperationalEvent,
) -> tuple[datetime, datetime, str, str, tuple[tuple[int, int | str], ...], str]:
    return (
        event.occurred_at,
        event.ingested_at,
        event.source,
        event.event_id,
        _natural_revision(event.source_revision),
        event.source_revision,
    )


def _assess_freshness(
    events: tuple[OperationalEvent, ...], as_of: datetime, rules: tuple[FreshnessRule, ...]
) -> FreshnessAssessment:
    items: list[FreshnessItem] = []
    for rule in rules:
        matching = [
            event
            for event in events
            if (rule.source is None or event.source == rule.source)
            and (rule.entity_type is None or event.entity_type == rule.entity_type)
        ]
        latest = max((event.occurred_at for event in matching), default=None)
        if latest is None:
            items.append(FreshnessItem(rule.name, "missing", None, None))
            continue
        age = max(0.0, (as_of - latest).total_seconds())
        items.append(
            FreshnessItem(
                rule.name, "fresh" if age <= rule.maximum_age_seconds else "stale", latest, age
            )
        )
    return FreshnessAssessment(as_of, tuple(items))


def _aware_utc(value: datetime, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must include a timezone")
    return value.astimezone(UTC)
