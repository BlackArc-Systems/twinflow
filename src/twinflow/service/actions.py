"""Separate operator review and agent proposal surfaces; delivery is always dry-run."""

from typing import Any, cast

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from twinflow.actions import JsonScalar
from twinflow.application.action_tools import ActionTools
from twinflow.application.workspace import Workspace
from twinflow.service.auth import LOCAL_CALLER, Caller
from twinflow.service.workspace import StrictModel


class ProposalRequest(StrictModel):
    job_id: str = Field(min_length=1, max_length=256)
    action: dict[str, JsonScalar]


class ApprovalRequest(StrictModel):
    reviewed_digest: str = Field(min_length=1, max_length=100)
    reviewer: str | None = Field(default=None, min_length=1, max_length=160)


class DeliverRequest(StrictModel):
    approval_id: str = Field(min_length=1, max_length=256)
    request_key: str = Field(min_length=1, max_length=200)
    current_revision: str = Field(min_length=1, max_length=256)


def action_router(workspace: Workspace) -> APIRouter:
    router = APIRouter(prefix="/api/workspace", tags=["Dry-run action review"])
    tools = ActionTools(workspace)

    def require(http: Request, scope: str, operation: str, proposal_id: str) -> Caller:
        caller = cast(Caller, http.state.caller)
        if not caller.allows(scope):
            workspace.repository.append_audit(
                workspace.now(),
                operation,
                "proposals",
                proposal_id,
                "denied",
                http.state.correlation_id,
                caller_id=caller.caller_id,
            )
            raise HTTPException(403, f"The {scope} scope is required for this action")
        return caller

    @router.get("/proposals")
    def proposals(http: Request) -> list[dict[str, Any]]:
        require(http, "read", "list_dry_run", "proposals")
        return workspace.repository.list("proposals")

    @router.post("/proposals", status_code=201)
    def propose(request: ProposalRequest, http: Request) -> dict[str, Any]:
        caller = require(http, "plan", "propose_dry_run", request.job_id)
        try:
            return tools.propose(
                request.job_id,
                request.action,
                caller_id=caller.caller_id,
                correlation_id=http.state.correlation_id,
            )
        except KeyError as exc:
            raise HTTPException(404, "Experiment not found") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @router.post("/proposals/{proposal_id}/approve", status_code=201)
    def approve(proposal_id: str, request: ApprovalRequest, http: Request) -> dict[str, Any]:
        caller = require(http, "admin", "approve_dry_run", proposal_id)
        reviewer = request.reviewer if caller is LOCAL_CALLER else caller.caller_id
        if reviewer is None:
            raise HTTPException(422, "Enter the reviewer's name in open local mode")
        try:
            return tools.approve(
                proposal_id,
                request.reviewed_digest,
                reviewer,
                caller_id=caller.caller_id,
                correlation_id=http.state.correlation_id,
            )
        except KeyError as exc:
            raise HTTPException(404, "Proposal not found") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @router.post("/proposals/{proposal_id}/dry-run")
    def deliver(proposal_id: str, request: DeliverRequest, http: Request) -> dict[str, Any]:
        caller = require(http, "admin", "deliver_dry_run", proposal_id)
        try:
            return tools.deliver(
                proposal_id,
                request.approval_id,
                request.request_key,
                request.current_revision,
                caller_id=caller.caller_id,
                correlation_id=http.state.correlation_id,
            )
        except KeyError as exc:
            raise HTTPException(404, "Proposal not found") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    return router
