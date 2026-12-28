"""Value objects for normalized operations, snapshots, and validation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import Literal, TypeAlias

JsonValue = None | bool | int | float | str | list["JsonValue"] | dict[str, "JsonValue"]
DiagnosticSeverity = Literal["warning", "error"]
FreshnessStatus = Literal["fresh", "stale", "missing"]
EventIdentity: TypeAlias = tuple[str, str, str] | tuple[str, str, str, str]


@dataclass(frozen=True)
class OperationalEvent:
    source: str
    event_id: str
    source_revision: str
    occurred_at: datetime
    ingested_at: datetime
    entity_type: str
    entity_id: str
    event_type: str
    payload: Mapping[str, JsonValue]
    supersedes_event_id: str | None = None
    raw_record: str = ""
    raw_digest: str = ""
    site_id: str = ""
    batch_id: str | None = None
    mapping_revision: str | None = None

    @property
    def identity(self) -> EventIdentity:
        source = (self.source, self.event_id, self.source_revision)
        return (self.site_id, *source) if self.site_id else source


@dataclass(frozen=True)
class IngestResult:
    inserted: int
    duplicates: int


@dataclass(frozen=True)
class SourceBatch:
    site_id: str
    source: str
    batch_id: str
    mapping_revision: str
    expected_cursor: str | None
    next_cursor: str


@dataclass(frozen=True)
class SourceBatchReceipt:
    batch: SourceBatch
    digest: str
    inserted: int
    duplicates: int


@dataclass(frozen=True)
class SourceBatchLineage:
    site_id: str
    source: str
    batch_id: str
    mapping_revision: str
    event_identities: tuple[EventIdentity, ...]


@dataclass(frozen=True)
class DataDiagnostic:
    code: str
    severity: DiagnosticSeverity
    message: str
    event_identity: EventIdentity | None = None


@dataclass(frozen=True)
class DataQualityReport:
    event_count: int
    diagnostics: tuple[DataDiagnostic, ...]

    @property
    def error_count(self) -> int:
        return sum(item.severity == "error" for item in self.diagnostics)


@dataclass(frozen=True)
class FreshnessRule:
    name: str
    maximum_age_seconds: float
    source: str | None = None
    entity_type: str | None = None


@dataclass(frozen=True)
class FreshnessItem:
    name: str
    status: FreshnessStatus
    latest_occurred_at: datetime | None
    age_seconds: float | None


@dataclass(frozen=True)
class FreshnessAssessment:
    as_of: datetime
    items: tuple[FreshnessItem, ...]

    @property
    def status(self) -> FreshnessStatus | Literal["unconfigured"]:
        if not self.items:
            return "unconfigured"
        statuses = {item.status for item in self.items}
        if "missing" in statuses:
            return "missing"
        return "stale" if "stale" in statuses else "fresh"

    @property
    def ready(self) -> bool:
        return self.status == "fresh"


@dataclass(frozen=True)
class EntityState:
    entity_type: str
    entity_id: str
    values: Mapping[str, JsonValue]
    field_sources: Mapping[str, EventIdentity] = field(default_factory=dict)


@dataclass(frozen=True)
class Snapshot:
    snapshot_id: str
    known_at: datetime
    occurred_through: datetime
    source_watermarks: Mapping[str, datetime]
    entities: tuple[EntityState, ...]
    event_identities: tuple[EventIdentity, ...]
    quality: DataQualityReport
    freshness: FreshnessAssessment
    site_id: str = ""
    authority_revision: str | None = None
    field_authority: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    freshness_rules: tuple[FreshnessRule, ...] = ()
    decision_profile: tuple[str, str] | None = None
    historical: bool = False
    source_batches: tuple[SourceBatchLineage, ...] = ()

    @property
    def ready(self) -> bool:
        return not self.historical and self.quality.error_count == 0 and self.freshness.ready


@dataclass(frozen=True)
class ForecastRecord:
    item_id: str
    decision_at: datetime
    point_date: datetime
    quantiles: Mapping[float, datetime] = field(default_factory=dict)
    segment: str = "all"
    baseline_date: datetime | None = None
    site_id: str = ""
    model_revision: str = ""
    decision_family: str = ""


@dataclass(frozen=True)
class ActualRecord:
    item_id: str
    observed_date: datetime | None = None
    censored_at: datetime | None = None
    known_at: datetime | None = None
    site_id: str = ""
    decision_family: str = ""


@dataclass(frozen=True)
class QuantileCoverage:
    quantile: float
    covered: int
    count: int

    @property
    def empirical_coverage(self) -> float | None:
        return self.covered / self.count if self.count else None


@dataclass(frozen=True)
class BacktestReport:
    forecast_count: int
    matched_count: int
    scored_count: int
    missing_count: int
    censored_count: int
    mean_absolute_error_days: float | None
    median_absolute_error_days: float | None
    quantile_coverage: tuple[QuantileCoverage, ...]
    baseline_count: int
    baseline_mean_absolute_error_days: float | None
    baseline_improvement_fraction: float | None
    segments: Mapping[str, BacktestReport] = field(default_factory=dict)
    evaluation_cutoff: datetime | None = None
    ineligible_count: int = 0
    mean_signed_error_days: float | None = None
    p90_absolute_error_days: float | None = None
    post_cutoff_count: int = 0
    duplicate_forecast_count: int = 0
    interval_coverage: tuple[IntervalCoverage, ...] = ()


@dataclass(frozen=True)
class IntervalCoverage:
    lower: float
    upper: float
    covered: int
    count: int


def immutable_mapping(values: Mapping[str, JsonValue]) -> Mapping[str, JsonValue]:
    """Return a read-only shallow copy for frozen public value objects."""
    return MappingProxyType(dict(values))
