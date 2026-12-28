"""Standalone CLI surface for RM-05 operational data workflows."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar, cast

from twinflow.application.decision_tools import SourceBatchRequest
from twinflow.data import (
    ActualRecord,
    ForecastRecord,
    FreshnessRule,
    SnapshotBuilder,
    SQLiteEventStore,
    backtest_to_dict,
    load_events,
    score_forecasts,
    snapshot_to_dict,
)
from twinflow.data.calibration import (
    CalibrationPolicy,
    CalibrationRequest,
    assess_calibration,
    calibration_report,
    calibration_to_dict,
)
from twinflow.data.demand_forecast import DemandForecastRequest, forecast_demand
from twinflow.data.errors import DataError, DataFormatError

ParserT = TypeVar("ParserT", bound=argparse.ArgumentParser)


def add_data_subcommands(subparsers: argparse._SubParsersAction[ParserT]) -> None:
    """Attach RM-05 commands to an application's subparser collection."""
    data_parser = subparsers.add_parser("data")
    nested = data_parser.add_subparsers(dest="data_command", required=True)
    _configure_commands(nested)


def build_parser() -> argparse.ArgumentParser:
    """Build the standalone `python -m twinflow.cli.data` parser."""
    parser = argparse.ArgumentParser(prog="twinflow-data")
    commands = parser.add_subparsers(dest="command", required=True)
    _configure_commands(commands)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run a data command and return a process exit code."""
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        return int(args.handler(args))
    except (DataError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


def _configure_commands(
    commands: argparse._SubParsersAction[ParserT],
) -> None:
    import_parser = commands.add_parser("import")
    import_parser.add_argument("--db", required=True)
    import_parser.add_argument("input")
    import_parser.set_defaults(handler=_handle_import)

    batch_parser = commands.add_parser("import-batch")
    batch_parser.add_argument("--db", required=True)
    batch_parser.add_argument("input", type=Path)
    batch_parser.set_defaults(handler=_handle_import_batch)

    cursor_parser = commands.add_parser("source-cursor")
    cursor_parser.add_argument("--db", required=True)
    cursor_parser.add_argument("--site-id", required=True)
    cursor_parser.add_argument("--source", required=True)
    cursor_parser.set_defaults(handler=_handle_source_cursor)

    receipt_parser = commands.add_parser("source-batch")
    receipt_parser.add_argument("--db", required=True)
    receipt_parser.add_argument("--site-id", required=True)
    receipt_parser.add_argument("--source", required=True)
    receipt_parser.add_argument("batch_id")
    receipt_parser.set_defaults(handler=_handle_source_batch)

    events_parser = commands.add_parser("events")
    events_parser.add_argument("--db", required=True)
    events_parser.add_argument("--known-at")
    events_parser.add_argument("--occurred-through")
    events_parser.add_argument("--site-id")
    events_parser.set_defaults(handler=_handle_events)

    snapshot_parser = commands.add_parser("snapshot")
    snapshot_parser.add_argument("--db", required=True)
    snapshot_parser.add_argument("--known-at", required=True)
    snapshot_parser.add_argument("--site-id")
    snapshot_parser.add_argument("--occurred-through")
    snapshot_parser.add_argument("--freshness-rules")
    snapshot_parser.add_argument("--field-authority")
    snapshot_parser.add_argument("--save", action="store_true")
    snapshot_parser.set_defaults(handler=_handle_snapshot)

    show_parser = commands.add_parser("show-snapshot")
    show_parser.add_argument("--db", required=True)
    show_parser.add_argument("snapshot_id")
    show_parser.set_defaults(handler=_handle_show_snapshot)

    validate_parser = commands.add_parser("validate-forecasts")
    validate_parser.add_argument("forecasts")
    validate_parser.add_argument("actuals")
    validate_parser.add_argument("--evaluation-cutoff", help="latest known-at time to score")
    validate_parser.add_argument("--calibration-policy", type=Path)
    validate_parser.add_argument("--assessed-at", help="calibration assessment time")
    validate_parser.set_defaults(handler=_handle_validate_forecasts)

    calibration_parser = commands.add_parser("calibrate")
    calibration_parser.add_argument("input", type=Path)
    calibration_parser.set_defaults(handler=_handle_calibrate)

    demand_parser = commands.add_parser("forecast-demand")
    demand_parser.add_argument("input", type=Path)
    demand_parser.set_defaults(handler=_handle_forecast_demand)


def _handle_import(args: argparse.Namespace) -> int:
    result = SQLiteEventStore(args.db).ingest(load_events(args.input))
    _print_json({"inserted": result.inserted, "duplicates": result.duplicates})
    return 0


def _handle_import_batch(args: argparse.Namespace) -> int:
    request = SourceBatchRequest.model_validate_json(args.input.read_bytes())
    batch, events = request.normalized()
    _print_json(asdict(SQLiteEventStore(args.db).ingest_batch(batch, events)))
    return 0


def _handle_source_cursor(args: argparse.Namespace) -> int:
    cursor = SQLiteEventStore(args.db).source_cursor(args.site_id, args.source)
    _print_json({"site_id": args.site_id, "source": args.source, "cursor": cursor})
    return 0


def _handle_source_batch(args: argparse.Namespace) -> int:
    receipt = SQLiteEventStore(args.db).source_batch(args.site_id, args.source, args.batch_id)
    if receipt is None:
        raise ValueError(f"Source batch {args.batch_id!r} not found")
    _print_json(asdict(receipt))
    return 0


def _handle_events(args: argparse.Namespace) -> int:
    events = SQLiteEventStore(args.db).events(
        known_at=_optional_timestamp(args.known_at),
        occurred_through=_optional_timestamp(args.occurred_through),
        site_id=args.site_id,
    )
    _print_json([json.loads(event.raw_record) for event in events])
    return 0


def _handle_snapshot(args: argparse.Namespace) -> int:
    rules = _load_freshness_rules(args.freshness_rules) if args.freshness_rules else ()
    policy = (
        _mapping(json.loads(Path(args.field_authority).read_text(encoding="utf-8")), "authority")
        if args.field_authority
        else {}
    )
    snapshot = SnapshotBuilder(SQLiteEventStore(args.db), freshness_rules=rules).as_known_at(
        _timestamp(args.known_at),
        occurred_through=_optional_timestamp(args.occurred_through),
        site_id=args.site_id,
        authority_revision=_string(policy, "authority_revision") if args.field_authority else None,
        # The builder validates nested entity types, fields and source IDs for every caller.
        field_authority=cast(dict[str, dict[str, str]] | None, policy.get("field_authority")),
        save=bool(args.save),
    )
    _print_json(snapshot_to_dict(snapshot))
    return 0


def _handle_validate_forecasts(args: argparse.Namespace) -> int:
    forecast_bytes = Path(args.forecasts).read_bytes()
    actual_bytes = Path(args.actuals).read_bytes()
    forecast_rows = _json_array(args.forecasts, forecast_bytes)
    actual_rows = _json_array(args.actuals, actual_bytes)
    forecasts = [
        ForecastRecord(
            item_id=_string(row, "item_id"),
            decision_at=_timestamp(_string(row, "decision_at")),
            point_date=_timestamp(_string(row, "point_date")),
            quantiles={
                float(key): _timestamp(str(value))
                for key, value in _mapping(row.get("quantiles", {}), "quantiles").items()
            },
            segment=str(row.get("segment", "all")),
            baseline_date=_timestamp(str(row["baseline_date"]))
            if row.get("baseline_date") is not None
            else None,
            site_id=str(row.get("site_id", "")),
            model_revision=str(row.get("model_revision", "")),
            decision_family=str(row.get("decision_family", "")),
        )
        for row in forecast_rows
    ]
    actuals = [
        ActualRecord(
            item_id=_string(row, "item_id"),
            observed_date=_timestamp(str(row["observed_date"]))
            if row.get("observed_date") is not None
            else None,
            known_at=_optional_timestamp(row.get("known_at")),
            site_id=str(row.get("site_id", "")),
            decision_family=str(row.get("decision_family", "")),
            censored_at=_timestamp(str(row["censored_at"]))
            if row.get("censored_at") is not None
            else None,
        )
        for row in actual_rows
    ]
    cutoff = _optional_timestamp(args.evaluation_cutoff)
    if args.calibration_policy is not None:
        if cutoff is None or args.assessed_at is None:
            raise DataFormatError("Calibration requires --evaluation-cutoff and --assessed-at")
        policy = CalibrationPolicy.model_validate_json(args.calibration_policy.read_bytes())
        assessment = assess_calibration(
            policy,
            forecasts,
            actuals,
            evaluation_cutoff=cutoff,
            assessed_at=_timestamp(args.assessed_at),
        )
        report: dict[str, object] = {"calibration": calibration_to_dict(assessment)}
    else:
        if args.assessed_at is not None:
            raise DataFormatError("--assessed-at requires --calibration-policy")
        report = backtest_to_dict(score_forecasts(forecasts, actuals, evaluation_cutoff=cutoff))
    report["input_sha256"] = {
        "forecasts": hashlib.sha256(forecast_bytes).hexdigest(),
        "actuals": hashlib.sha256(actual_bytes).hexdigest(),
    }
    _print_json(report)
    return 0


def _handle_show_snapshot(args: argparse.Namespace) -> int:
    document = SQLiteEventStore(args.db).snapshot_document(args.snapshot_id)
    if document is None:
        raise DataFormatError("Operational snapshot not found")
    _print_json(json.loads(document))
    return 0


def _handle_forecast_demand(args: argparse.Namespace) -> int:
    request = DemandForecastRequest.model_validate_json(args.input.read_bytes())
    _print_json(forecast_demand(request))
    return 0


def _handle_calibrate(args: argparse.Namespace) -> int:
    request = CalibrationRequest.model_validate_json(args.input.read_bytes())
    _print_json(calibration_report(request))
    return 0


def _load_freshness_rules(path: str) -> tuple[FreshnessRule, ...]:
    return tuple(
        FreshnessRule(
            name=_string(row, "name"),
            maximum_age_seconds=float(row["maximum_age_seconds"]),
            source=str(row["source"]) if row.get("source") is not None else None,
            entity_type=str(row["entity_type"]) if row.get("entity_type") is not None else None,
        )
        for row in _load_json_array(path)
    )


def _load_json_array(path: str) -> list[dict[str, Any]]:
    return _json_array(path, Path(path).read_bytes())


def _json_array(path: str, content: bytes) -> list[dict[str, Any]]:
    try:
        document = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DataFormatError(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(document, list) or not all(isinstance(row, dict) for row in document):
        raise DataFormatError(f"{path} must contain a JSON array of objects")
    return document


def _mapping(value: object, name: str) -> dict[str, object]:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise DataFormatError(f"{name} must be an object")
    return value


def _string(row: dict[str, Any], name: str) -> str:
    value = row.get(name)
    if not isinstance(value, str) or not value:
        raise DataFormatError(f"{name} must be a non-empty string")
    return value


def _timestamp(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise DataFormatError(f"invalid timestamp: {value}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise DataFormatError(f"timestamp must include a timezone: {value}")
    return parsed.astimezone(UTC)


def _optional_timestamp(value: str | None) -> datetime | None:
    return _timestamp(value) if value is not None else None


def _print_json(value: object) -> None:
    print(json.dumps(value, indent=2, sort_keys=True))


if __name__ == "__main__":
    raise SystemExit(main())
