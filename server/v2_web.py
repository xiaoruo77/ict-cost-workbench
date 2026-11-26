"""Browser transport for the shared declarative costing service."""
import base64
import binascii
from collections import deque
from functools import lru_cache
import hashlib
import json
import logging
import os
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool


API_PREFIX = "/api/v2/costing"
MAX_SOURCE_BYTES = 10 * 1024 * 1024
MAX_REQUEST_BYTES = 15 * 1024 * 1024
MAX_MAPPING_BYTES = 256 * 1024
FORMATS = {
    "json": "application/json",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pdf": "application/pdf",
}
AUDIT = logging.getLogger("uvicorn.error")
RATE_LIMIT = 120
RATE_WINDOW_SECONDS = 60
RATE_MAX_USERS = 4096
_rate: dict[int, deque[float]] = {}
_rate_lock = Lock()


class DatasetInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    plugin_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_-]*$")
    period: str = Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")
    scenario: str = Field(pattern=r"^(actual|budget|standard|forecast)$")
    files: dict[str, str] | None = Field(default=None, min_length=1, max_length=16)
    files_base64: dict[str, str] | None = Field(default=None, min_length=1, max_length=16)
    mapping: dict[str, Any] | None = Field(default=None, alias="schema")
    label: str = Field(default="", max_length=120)
    idempotency_key: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{8,128}$")

    def source_files(self):
        if (self.files is None) == (self.files_base64 is None):
            raise HTTPException(422, "请提供一组来源文件，选择 files 或 files_base64")
        try:
            files = ({k: base64.b64decode(v, validate=True) for k, v in self.files_base64.items()}
                     if self.files_base64 is not None
                     else {k: v.encode("utf-8") for k, v in self.files.items()})
        except (binascii.Error, ValueError, UnicodeError):
            raise HTTPException(422, "来源文件编码无效") from None
        if sum(map(len, files.values())) > MAX_SOURCE_BYTES:
            raise HTTPException(413, "来源文件合计超过 10 MiB")
        if self.mapping is not None and len(json.dumps(self.mapping).encode("utf-8")) > MAX_MAPPING_BYTES:
            raise HTTPException(413, "字段映射超过 256 KiB")
        return files


class AnalysisInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    dataset_id: str = Field(min_length=1, max_length=80)
    period: str | None = Field(default=None, pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")
    scenario: str | None = Field(default=None, pattern=r"^(actual|budget|standard|forecast)$")
    cost_object: str = Field(default="", max_length=256)


class PeriodComparisonInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    analysis_ids: list[str] = Field(min_length=2, max_length=24)


def _check_rate(user_id):
    now = monotonic()
    cutoff = now - RATE_WINDOW_SECONDS
    with _rate_lock:
        recent = _rate.get(user_id)
        if recent is None:
            if len(_rate) >= RATE_MAX_USERS:
                for key in [key for key, values in _rate.items() if values[-1] <= cutoff]:
                    del _rate[key]
                if len(_rate) >= RATE_MAX_USERS:
                    raise HTTPException(429, "工作区当前请求过多，请稍后重试", headers={"Retry-After": "60"})
            recent = _rate[user_id] = deque()
        while recent and recent[0] <= cutoff:
            recent.popleft()
        if len(recent) >= RATE_LIMIT:
            raise HTTPException(429, "请求过于频繁，请稍后重试", headers={"Retry-After": "60"})
        recent.append(now)


class WorkspaceRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        operation = self.name

        async def audited(request):
            started = monotonic()
            request_id = uuid4().hex
            status = 500
            try:
                response = await handler(request)
                status = response.status_code
                response.headers["Cache-Control"] = "private, no-store"
                response.headers["X-Content-Type-Options"] = "nosniff"
                response.headers["X-Request-ID"] = request_id
                return response
            except HTTPException as exc:
                status = exc.status_code
                exc.headers = {**(exc.headers or {}), "Cache-Control": "private, no-store",
                               "X-Request-ID": request_id}
                raise
            except RequestValidationError:
                status = 422
                raise HTTPException(422, "请求参数无效", headers={
                    "Cache-Control": "private, no-store", "X-Request-ID": request_id,
                }) from None
            finally:
                AUDIT.info(
                    "cost_web request_id=%s operation=%s principal=%s status=%s duration_ms=%d",
                    request_id, operation, getattr(request.state, "costing_principal", "-"),
                    status, int((monotonic() - started) * 1000),
                )

        return audited


def _unique_keys(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("JSON keys must be unique")
        value[key] = item
    return value


def _reject_constant(_value):
    raise ValueError("JSON values must be finite")


async def _parse_request(request, model):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        raise HTTPException(415, "请求需使用 application/json")
    declared_length = request.headers.get("content-length", "")
    if declared_length.isascii() and declared_length.isdigit() and len(declared_length) < 10:
        if int(declared_length) > MAX_REQUEST_BYTES:
            raise HTTPException(413, "请求超过 15 MiB")
    data = bytearray()
    async for chunk in request.stream():
        if len(chunk) > MAX_REQUEST_BYTES - len(data):
            raise HTTPException(413, "请求超过 15 MiB")
        data.extend(chunk)
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_keys,
                           parse_constant=_reject_constant)
        return model.model_validate(value)
    except (ValidationError, ValueError, RecursionError):
        raise HTTPException(422, "JSON 请求不符合参数规范") from None


def _workspace(user, workspace_for):
    owner_root = Path(workspace_for(user["external_id"])).resolve()
    user_directory = owner_root / "costing-v2" / str(user["user_id"])
    if user_directory.parent.is_symlink() or user_directory.is_symlink():
        raise HTTPException(500, "成本工作区配置无效")
    if not user_directory.resolve().is_relative_to(owner_root):
        raise HTTPException(500, "成本工作区配置无效")
    return user_directory


def _run_service(operation, *args, **kwargs):
    from cost_workbench_v2.analysis import RevisionConflict

    try:
        return operation(*args, **kwargs)
    except RevisionConflict:
        raise HTTPException(409, "分析修订不匹配") from None
    except LookupError:
        raise HTTPException(404, "资源不存在或当前账户无权访问") from None
    except (ValueError, ArithmeticError) as exc:
        detail = " ".join(str(exc).split())[:350]
        raise HTTPException(422, detail or "成本数据校验失败") from None
    except OSError:
        raise HTTPException(503, "成本工作区暂时不可用") from None


@lru_cache(maxsize=16)
def _registry(path, builtin):
    from cost_workbench_v2.registry import PluginRegistry

    registry = PluginRegistry(path)
    registry.bootstrap(builtin)
    return registry


def _body_schema(model):
    return {"requestBody": {"required": True, "content": {
        "application/json": {"schema": model.model_json_schema()},
    }}}


def register_v2_web(app, require_user, workspace_for, source_root):
    """Expose costing operations without changing the legacy workbench endpoints."""
    router = APIRouter(prefix=API_PREFIX, route_class=WorkspaceRoute, tags=["成本插件工作区"])

    def workspace_service(request: Request, user=Depends(require_user)):
        import paths
        from cost_workbench_v2.analysis import AnalysisService

        user_id = user["user_id"]
        request.state.costing_principal = hashlib.sha256(str(user_id).encode()).hexdigest()[:12]
        _check_rate(user_id)
        workspace = _workspace(user, workspace_for)
        configured_root = os.getenv("COST_V2_PLUGIN_ROOT")
        plugin_root = Path(configured_root) if configured_root else paths.data_root() / "cost-v2-plugins"
        try:
            registry = _registry(plugin_root.resolve(), source_root / "plugin-builtin")
            return AnalysisService(registry, workspace, source_root=source_root)
        except (ValueError, OSError):
            raise HTTPException(503, "成本工作区暂时不可用") from None

    @router.get("/plugins")
    def plugins(service=Depends(workspace_service)):
        data = _run_service(service.list_plugins)
        return data if isinstance(data, dict) else {"plugins": data}

    @router.get("/plugins/{plugin_id}")
    def schema(plugin_id: str, service=Depends(workspace_service)):
        return _run_service(service.get_plugin_schema, plugin_id)

    @router.get("/datasets")
    def datasets(service=Depends(workspace_service)):
        data = _run_service(service.get_datasets)
        return data if isinstance(data, dict) else {"datasets": data}

    @router.post("/datasets/validate", openapi_extra=_body_schema(DatasetInput))
    async def validate_input(request: Request, service=Depends(workspace_service)):
        payload = await _parse_request(request, DatasetInput)
        files = payload.source_files()
        return await run_in_threadpool(_run_service, service.validate_input,
                                       payload.plugin_id, payload.period, payload.scenario,
                                       files, schema=payload.mapping)

    @router.post("/datasets", status_code=201, openapi_extra=_body_schema(DatasetInput))
    async def import_dataset(request: Request, service=Depends(workspace_service)):
        payload = await _parse_request(request, DatasetInput)
        files = payload.source_files()
        return await run_in_threadpool(
            _run_service, service.import_dataset, payload.plugin_id, payload.period,
            payload.scenario, files, schema=payload.mapping, label=payload.label,
            idempotency_key=payload.idempotency_key,
        )

    @router.post("/analyses", openapi_extra=_body_schema(AnalysisInput))
    async def run_analysis(request: Request, service=Depends(workspace_service)):
        payload = await _parse_request(request, AnalysisInput)
        return await run_in_threadpool(
            _run_service, service.run_cost_analysis, **payload.model_dump(),
        )

    @router.post("/analyses/compare-periods", openapi_extra=_body_schema(PeriodComparisonInput))
    async def compare_periods(request: Request, service=Depends(workspace_service)):
        payload = await _parse_request(request, PeriodComparisonInput)
        return await run_in_threadpool(_run_service, service.compare_periods, payload.analysis_ids)

    @router.get("/analyses/{analysis_id}")
    def analysis(analysis_id: str, revision: str | None = Query(None, max_length=64),
                 service=Depends(workspace_service)):
        return _run_service(service.get_analysis_result, analysis_id, revision=revision)

    @router.get("/analyses/{analysis_id}/variance")
    def variance(analysis_id: str, revision: str | None = Query(None, max_length=64),
                 service=Depends(workspace_service)):
        return _run_service(service.analyze_variance, analysis_id, revision=revision)

    @router.get("/analyses/{analysis_id}/anomalies")
    def anomalies(analysis_id: str, revision: str | None = Query(None, max_length=64),
                  service=Depends(workspace_service)):
        return _run_service(service.detect_anomalies, analysis_id, revision=revision)

    @router.get("/analyses/{analysis_id}/evidence")
    def evidence(analysis_id: str, evidence_id: str | None = Query(None, max_length=96),
                 revision: str | None = Query(None, max_length=64), service=Depends(workspace_service)):
        return _run_service(service.trace_evidence, analysis_id, evidence_id=evidence_id, revision=revision)

    @router.get("/analyses/{analysis_id}/report")
    def report(analysis_id: str, format: str = Query("json", max_length=5),
               revision: str | None = Query(None, max_length=64), service=Depends(workspace_service),
               user=Depends(require_user)):
        mime = FORMATS.get(format)
        if mime is None:
            raise HTTPException(422, "报告格式须为 JSON、XLSX、DOCX 或 PDF")
        target = Path(_run_service(service.export_report, analysis_id, format, revision=revision))
        root = _workspace(user, workspace_for).resolve()
        if (target.is_symlink() or not target.resolve().is_relative_to(root)
                or not target.is_file() or target.suffix != "." + format):
            raise HTTPException(404, "报告文件不可用")
        filename = f"costing-{analysis_id}.{format}"
        return FileResponse(target, filename=filename, media_type=mime)

    app.include_router(router)
