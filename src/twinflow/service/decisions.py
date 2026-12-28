"""Typed transport for twin-building, data, scheduling, and evidence queries."""

from __future__ import annotations

import logging
from typing import Any, Literal, cast

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import Field, model_validator

from twinflow.application.decision_tools import (
    DecisionTools,
    OperationalSnapshotRequest,
    ScheduleRequestError,
    SourceBatchRequest,
)
from twinflow.application.solver_port import MAX_SCHEDULE_SECONDS, UnsupportedSolver
from twinflow.application.workspace import Workspace
from twinflow.data.calibration import CalibrationRequest
from twinflow.data.demand_forecast import DemandForecastRequest
from twinflow.data.errors import DataError, EventConflictError
from twinflow.scheduling import SCHEMA_VERSION
from twinflow.scheduling.seam import OptionalDependencyError
from twinflow.service.auth import Caller
from twinflow.service.workspace import StrictModel

log = logging.getLogger(__name__)


class ValidateRequest(StrictModel):
    content: str = Field(min_length=1, max_length=5_242_880)


class AnswerRequest(StrictModel):
    answers: list[dict[str, str]] = Field(min_length=1, max_length=100)


class EventBatch(StrictModel):
    records: list[dict[str, Any]] = Field(min_length=1, max_length=1000)


class QueryRequest(StrictModel):
    topic: Literal[
        "metrics", "dates", "blockers", "waits", "termination", "assumptions", "process", "schedule"
    ]
    entity_id: str | None = Field(default=None, max_length=256)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=100, ge=1, le=1000)


class ScheduleRequest(StrictModel):
    """`request` is a v2 `SolveRequest`, parsed by the scheduling validator (REQ-083)."""

    request: dict[str, Any]
    backend: str = Field(default="baseline", min_length=1, max_length=200)
    time_limit: float = Field(default=10, gt=0, le=MAX_SCHEDULE_SECONDS, allow_inf_nan=False)

    @model_validator(mode="before")
    @classmethod
    def _refuse_v1_body(cls, data: Any) -> Any:
        """A v1 body carried `problem`; name the version it lacks instead of a bare extra key."""
        if isinstance(data, dict) and "problem" in data:
            raise ValueError(
                "v1 'problem' bodies are not accepted: send 'request', a SolveRequest with "
                f"schema_version {SCHEMA_VERSION!r}"
            )
        return data


class ScheduleUploadPreviewRequest(StrictModel):
    scenario_id: str = Field(min_length=1, max_length=100)
    filename: str = Field(min_length=1, max_length=160)
    content_base64: str = Field(min_length=1, max_length=1_400_000)
    mapping: dict[str, str] | None = None
    time_unit: Literal["second"]
    time_origin: Literal["scenario_snapshot_as_of"]


class ScheduleUploadCommitRequest(ScheduleUploadPreviewRequest):
    mapping: dict[str, str]
    original_file_digest: str = Field(min_length=64, max_length=64)


class ScheduleSolveRequest(StrictModel):
    backend: str = Field(default="baseline", min_length=1, max_length=200)
    time_limit: float = Field(default=10, gt=0, le=MAX_SCHEDULE_SECONDS, allow_inf_nan=False)


def _unsupported_solver(exc: UnsupportedSolver) -> JSONResponse:
    """422 naming the registered solvers, never the refused name (REQ-088, REQ-170)."""
    body = {"code": exc.code, "detail": str(exc), "registered": list(exc.registered)}
    return JSONResponse(body, status_code=422)


class ScheduleSimulationRequest(StrictModel):
    reps: int = Field(default=10, ge=1, le=10)
    seed: int = Field(default=42, ge=0, le=4_294_967_295)
    request_key: str = Field(min_length=1, max_length=200)


def decision_router(workspace: Workspace, tools: DecisionTools) -> APIRouter:
    router = APIRouter(prefix="/api/workspace", tags=["Decision tools"])

    def require_workspace_scope(http: Request, scope: str) -> Caller:
        caller = cast(Caller, http.state.caller)
        if not caller.allows(scope):
            raise HTTPException(403, f"The {scope} scope is required for this operation")
        return caller

    @router.get("/tool-contracts")
    def contracts() -> dict[str, Any]:
        return tools.contracts()

    @router.post("/validate")
    def validate(request: ValidateRequest) -> dict[str, Any]:
        return tools.validate(request.content)

    @router.post("/drafts/{draft_id}/answers")
    def answer(draft_id: str, request: AnswerRequest) -> dict[str, Any]:
        try:
            return workspace.answer_draft(draft_id, request.answers)
        except KeyError as exc:
            raise HTTPException(404, "Building brief not found") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post("/data/events", status_code=201)
    def ingest(request: EventBatch, http: Request) -> dict[str, int]:
        require_workspace_scope(http, "plan")
        try:
            return tools.ingest(request.records)
        except EventConflictError as exc:
            raise HTTPException(409, str(exc)) from exc
        except (DataError, ValueError, TypeError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post("/data/snapshots", status_code=201)
    def snapshot(request: OperationalSnapshotRequest, http: Request) -> dict[str, Any]:
        require_workspace_scope(http, "plan")
        try:
            return tools.snapshot(request)
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post("/data/source-batches", status_code=201)
    def ingest_source_batch(request: SourceBatchRequest, http: Request) -> dict[str, Any]:
        caller = require_workspace_scope(http, "plan")
        try:
            result = tools.ingest_source_batch(request)
        except EventConflictError as exc:
            raise HTTPException(409, str(exc)) from exc
        except (DataError, ValueError, TypeError) as exc:
            raise HTTPException(422, str(exc)) from exc
        workspace.repository.append_audit(
            workspace.now(),
            "ingest_source_batch",
            "operational_batches",
            result["digest"],
            "accepted",
            http.state.correlation_id,
            caller_id=caller.caller_id,
        )
        return result

    @router.get("/data/source-cursor")
    def source_cursor(
        http: Request,
        site_id: str = Query(min_length=1, max_length=256),
        source: str = Query(min_length=1, max_length=256),
    ) -> dict[str, str | None]:
        require_workspace_scope(http, "read")
        return tools.operational_source_cursor(site_id, source)

    @router.get("/data/source-batches")
    def source_batch(
        http: Request,
        site_id: str = Query(min_length=1, max_length=256),
        source: str = Query(min_length=1, max_length=256),
        batch_id: str = Query(min_length=1, max_length=256),
    ) -> dict[str, Any]:
        require_workspace_scope(http, "read")
        receipt = tools.operational_source_batch(site_id, source, batch_id)
        if receipt is None:
            raise HTTPException(404, "Source batch not found")
        return receipt

    @router.get("/data/snapshots")
    def snapshots(http: Request) -> list[dict[str, Any]]:
        require_workspace_scope(http, "read")
        return workspace.repository.list("snapshots")

    @router.get("/data/snapshots/{snapshot_id}")
    def get_snapshot(snapshot_id: str, http: Request) -> dict[str, Any]:
        require_workspace_scope(http, "read")
        try:
            return tools.operational_snapshot(snapshot_id)
        except KeyError as exc:
            raise HTTPException(404, "Operational snapshot not found") from exc

    @router.post("/data/demand-forecasts", status_code=201)
    def forecast_demand(request: DemandForecastRequest, http: Request) -> dict[str, object]:
        caller = require_workspace_scope(http, "plan")
        try:
            record = tools.demand_forecast(request)
        except (ValueError, OverflowError) as exc:
            raise HTTPException(422, str(exc)) from exc
        workspace.repository.append_audit(
            workspace.now(),
            "forecast_demand",
            "demand_forecasts",
            str(record["id"]),
            "accepted",
            http.state.correlation_id,
            caller_id=caller.caller_id,
        )
        return record

    @router.get("/data/demand-forecasts/{forecast_id}")
    def get_demand_forecast(forecast_id: str, http: Request) -> dict[str, Any]:
        require_workspace_scope(http, "read")
        try:
            return tools.get_demand_forecast(forecast_id)
        except KeyError as exc:
            raise HTTPException(404, "Demand forecast not found") from exc

    @router.post("/data/calibrations", status_code=201)
    def calibrate(request: CalibrationRequest, http: Request) -> dict[str, object]:
        caller = require_workspace_scope(http, "plan")
        try:
            record = tools.calibrate(request)
        except (ValueError, OverflowError) as exc:
            raise HTTPException(422, str(exc)) from exc
        workspace.repository.append_audit(
            workspace.now(),
            "calibrate_forecast",
            "forecast_calibrations",
            str(record["id"]),
            "accepted",
            http.state.correlation_id,
            caller_id=caller.caller_id,
        )
        return record

    @router.get("/data/calibrations/{calibration_id}")
    def get_calibration(calibration_id: str, http: Request) -> dict[str, Any]:
        require_workspace_scope(http, "read")
        try:
            return tools.get_calibration(calibration_id)
        except KeyError as exc:
            raise HTTPException(404, "Calibration report not found") from exc

    @router.post("/jobs/{job_id}/query")
    def query(job_id: str, request: QueryRequest) -> dict[str, Any]:
        try:
            return tools.query(
                job_id, request.topic, request.entity_id, offset=request.offset, limit=request.limit
            )
        except KeyError as exc:
            raise HTTPException(404, "Experiment or scenario not found") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    def schedule_reply(
        request: ScheduleRequest, *, preflight: bool
    ) -> dict[str, Any] | JSONResponse:
        try:
            operation = tools.schedule_preflight if preflight else tools.schedule
            return operation(request.request, request.backend, request.time_limit)
        except ScheduleRequestError as exc:
            detail = [issue.model_dump(mode="json") for issue in exc.issues]
            raise HTTPException(422, detail) from exc
        except UnsupportedSolver as exc:
            return _unsupported_solver(exc)
        except OptionalDependencyError as exc:
            raise HTTPException(503, str(exc)) from exc
        except (ValueError, TypeError, KeyError) as exc:
            # Solver and backend internals are not a client contract; never echo them.
            log.warning("schedule request failed: %s", type(exc).__name__, exc_info=exc)
            raise HTTPException(422, "The schedule request could not be solved") from exc

    @router.post("/schedules", status_code=201, response_model=None)
    def schedule(request: ScheduleRequest, http: Request) -> dict[str, Any] | JSONResponse:
        require_workspace_scope(http, "plan")
        return schedule_reply(request, preflight=False)

    @router.post("/schedules/preflight", response_model=None)
    def preflight_schedule(
        request: ScheduleRequest, http: Request
    ) -> dict[str, Any] | JSONResponse:
        require_workspace_scope(http, "plan")
        return schedule_reply(request, preflight=True)

    @router.post("/schedule-uploads/preview")
    def preview_schedule_upload(
        request: ScheduleUploadPreviewRequest, http: Request
    ) -> dict[str, Any]:
        require_workspace_scope(http, "read")
        try:
            return workspace.preview_schedule_upload(
                request.scenario_id, request.filename, request.content_base64, request.mapping
            )
        except KeyError as exc:
            raise HTTPException(404, "Scenario not found") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post("/schedule-uploads/commit", status_code=201)
    def commit_schedule_upload(
        request: ScheduleUploadCommitRequest, http: Request
    ) -> dict[str, Any]:
        require_workspace_scope(http, "plan")
        try:
            return workspace.commit_schedule_upload(
                request.scenario_id,
                request.filename,
                request.content_base64,
                request.original_file_digest,
                request.mapping,
            )
        except KeyError as exc:
            raise HTTPException(404, "Scenario not found") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get("/schedule-snapshots/{snapshot_id}")
    def schedule_snapshot(snapshot_id: str, http: Request) -> dict[str, Any]:
        require_workspace_scope(http, "read")
        try:
            return workspace.repository.get("schedule_snapshots", snapshot_id)
        except KeyError as exc:
            raise HTTPException(404, "Schedule snapshot not found") from exc

    @router.post("/schedule-snapshots/{snapshot_id}/simulate-baseline", status_code=202)
    def simulate_schedule_baseline(
        snapshot_id: str, request: ScheduleSimulationRequest, http: Request
    ) -> dict[str, Any]:
        require_workspace_scope(http, "plan")
        try:
            return workspace.submit_schedule_baseline(
                snapshot_id, request.reps, request.seed, request.request_key
            )
        except KeyError as exc:
            raise HTTPException(404, "Schedule snapshot not found") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post("/schedule-snapshots/{snapshot_id}/solve", response_model=None)
    def solve_schedule_snapshot(
        snapshot_id: str, request: ScheduleSolveRequest, http: Request
    ) -> dict[str, Any] | JSONResponse:
        require_workspace_scope(http, "plan")
        try:
            return workspace.solve_schedule_snapshot(
                snapshot_id, request.backend, request.time_limit
            )
        except UnsupportedSolver as exc:
            return _unsupported_solver(exc)
        except KeyError as exc:
            raise HTTPException(404, "Schedule snapshot not found") from exc
        except OptionalDependencyError as exc:
            raise HTTPException(503, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.get("/schedule-plans/{plan_id}")
    def schedule_plan(plan_id: str, http: Request) -> dict[str, Any]:
        require_workspace_scope(http, "read")
        try:
            return workspace.repository.get("schedule_plans", plan_id)
        except KeyError as exc:
            raise HTTPException(404, "Schedule plan not found") from exc

    @router.get("/schedules")
    def schedules(http: Request) -> list[dict[str, Any]]:
        require_workspace_scope(http, "read")
        return workspace.repository.list("schedules")

    return router
