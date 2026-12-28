"""Named Operations filters, private to the caller in a trusted workspace."""

from __future__ import annotations

import hashlib
import json
from typing import Literal, cast

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import Field, field_validator

from twinflow.application.workspace import Workspace
from twinflow.service.auth import Caller
from twinflow.service.workspace import StrictModel

_KIND = "operation_views"


class ViewRequest(StrictModel):
    name: str = Field(min_length=1, max_length=80)
    queue: Literal["all", "projects", "risks", "runs"]
    project: str | None = Field(default=None, min_length=1, max_length=200)

    @field_validator("name")
    @classmethod
    def clean_name(cls, name: str) -> str:
        if not name.strip() or not name.isprintable():
            raise ValueError("Enter a printable view name.")
        return name.strip()


class SavedView(ViewRequest):
    id: str


class ViewPage(StrictModel):
    rows: list[SavedView]
    before: int | None


def operation_views_router(workspace: Workspace) -> APIRouter:
    router = APIRouter(prefix="/api/workspace/operation-views", tags=["Operations"])
    repo = workspace.repository

    def caller(http: Request, scope: str) -> str:
        user = cast(Caller, http.state.caller)
        if not user.allows(scope):
            repo.append_audit(
                workspace.now(),
                "operation_views",
                _KIND,
                "",
                "denied",
                http.state.correlation_id,
                caller_id=user.caller_id,
            )
            raise HTTPException(403, f"The {scope} scope is required for saved views.")
        return user.caller_id

    @router.get("")
    def views(
        http: Request,
        response: Response,
        before: int | None = Query(default=None, gt=0, le=2**63 - 1),
        project: str | None = Query(default=None, min_length=1, max_length=200),
    ) -> ViewPage:
        owner = caller(http, "read")
        response.headers["Cache-Control"] = "private, no-store"
        filters = [(("$.caller_id",), None, owner)]
        if project is not None:
            filters.append((("$.project",), None, project))
        rows, cursor = repo.page(_KIND, filters=filters, before=before, limit=50)
        return ViewPage(rows=[SavedView.model_validate(row["view"]) for row in rows], before=cursor)

    @router.post("", status_code=201)
    def save(http: Request, request: ViewRequest) -> SavedView:
        owner = caller(http, "plan")
        if request.project is not None:
            try:
                repo.get("projects", request.project)
            except KeyError as exc:
                raise HTTPException(404, "Project is unavailable.") from exc
        # An atomic repository create rejects a duplicate name in the same scope.
        identity = json.dumps([owner, request.project, request.name.casefold()])
        view_id = hashlib.sha256(identity.encode()).hexdigest()
        view = SavedView(id=view_id, **request.model_dump())
        try:
            repo.create(
                _KIND,
                view_id,
                {
                    "caller_id": owner,
                    "project": request.project,
                    "view": view.model_dump(),
                },
            )
        except ValueError as exc:
            if str(exc) == "Record already exists":
                raise HTTPException(409, "Choose a different view name for this project.") from exc
            raise HTTPException(409, str(exc)) from exc
        repo.append_audit(
            workspace.now(),
            "save_operation_view",
            _KIND,
            view_id,
            "saved",
            http.state.correlation_id,
            caller_id=owner,
        )
        return view

    @router.delete("/{view_id}", status_code=204)
    def remove(view_id: str, http: Request) -> Response:
        owner = caller(http, "plan")
        if not repo.remove_operation_view(view_id, owner):
            raise HTTPException(404, "This saved view is unavailable.")
        repo.append_audit(
            workspace.now(),
            "remove_operation_view",
            _KIND,
            view_id,
            "removed",
            http.state.correlation_id,
            caller_id=owner,
        )
        return Response(status_code=204)

    return router
