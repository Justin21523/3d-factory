"""AI Workbench write-back routes (/api/workbench/v1). See src/asset_factory/workbench_patch.py for the rules.

Only for the local Workbench API: exact loopback Host, no Origin (browsers always send one on cross-site calls),
and a custom header on every POST.
"""
from __future__ import annotations

from typing import Annotated, Any, Literal, Union

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from src.asset_factory.workbench_patch import API_VERSION, OPERATIONS, SPEED_MAX, SPEED_MIN, WorkbenchError, WorkbenchStore

PREFIX = "/api/workbench/v1"
Revision = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
PatchId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]
Num = Annotated[float, Field(allow_inf_nan=False)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NodeTransform(_Strict):
    op: Literal["set_node_transform"]
    node: str = Field(min_length=1, max_length=256)
    translation: Annotated[list[Num], Field(min_length=3, max_length=3)] | None = None
    rotation_quat: Annotated[list[Num], Field(min_length=4, max_length=4)] | None = None
    scale: Annotated[list[Num], Field(min_length=3, max_length=3)] | None = None


class AnimationSpeed(_Strict):
    op: Literal["set_animation_speed"]
    animation: str = Field(min_length=1, max_length=256)
    speed: Num


class ValidateRequest(_Strict):
    base_revision: Revision
    operations: list[Annotated[Union[NodeTransform, AnimationSpeed], Field(discriminator="op")]] = Field(min_length=1, max_length=256)


class PatchRequest(ValidateRequest):
    patch_id: PatchId


class RollbackRequest(_Strict):
    base_revision: Revision
    patch_id: PatchId
    target_version: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=2000)


def _guard(request: Request) -> None:
    port = (request.scope.get("server") or ("", 0))[1]
    if request.headers.get("host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
        raise WorkbenchError(403, "host_not_allowed", "只接受本機位址")
    if "origin" in request.headers:
        raise WorkbenchError(403, "origin_not_allowed", "不接受瀏覽器直接呼叫")
    if request.method == "POST" and request.headers.get("x-workbench-client") != "1":
        raise WorkbenchError(403, "client_header_required", "缺少 X-Workbench-Client")


def mount_workbench(app: FastAPI, artifacts_root: str) -> None:
    store = WorkbenchStore(artifacts_root)
    app.state.workbench_store = store
    r = APIRouter(prefix=PREFIX, dependencies=[Depends(_guard)])

    @app.exception_handler(WorkbenchError)
    async def _error(_req: Request, e: WorkbenchError) -> JSONResponse:
        return JSONResponse({"code": e.code, "detail": e.message, **e.extra}, status_code=e.status)

    @r.get("/capabilities")
    def capabilities() -> dict[str, Any]:
        return {"api_version": API_VERSION, "operations": list(OPERATIONS), "speed_range": [SPEED_MIN, SPEED_MAX], "features": ["validate", "patches", "rollback"]}

    @r.get("/assets/{category}/{asset_id}")
    def describe(category: str, asset_id: str) -> dict[str, Any]:
        return store.describe(category, asset_id)

    @r.post("/assets/{category}/{asset_id}/validate")
    def validate(category: str, asset_id: str, body: ValidateRequest) -> dict[str, Any]:
        return store.validate(category, asset_id, body.base_revision, _ops(body))

    @r.post("/assets/{category}/{asset_id}/patches", status_code=201)
    def patches(category: str, asset_id: str, body: PatchRequest) -> dict[str, Any]:
        return store.apply(category, asset_id, body.base_revision, body.patch_id, _ops(body))

    @r.post("/assets/{category}/{asset_id}/rollback", status_code=201)
    def rollback(category: str, asset_id: str, body: RollbackRequest) -> dict[str, Any]:
        return store.rollback(category, asset_id, body.base_revision, body.patch_id, body.target_version, body.reason)

    app.include_router(r)


def _ops(body: ValidateRequest) -> list[dict[str, Any]]:
    return [o.model_dump(exclude_none=True) for o in body.operations]
