"""统一资源接口：查询、导出、登记和动作按模块 key 分派到领域服务。

缺测、替代观测回执和发航复核的登记/动作会触发跨模块联动，
由 `observation_flow` 接管；其余模块仍走服务基类的通用流程。
"""
from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.schemas import ActionPayload, ActionResult, EntryPayload, PageResult
from app.services import observation_flow, service_for

router = APIRouter(prefix="/api", tags=["业务资源"])


def require_service(module: str):
    service = service_for(module)
    if service is None:
        raise HTTPException(status_code=404, detail=f"未知业务模块：{module}")
    return service


@router.get("/{module}", response_model=PageResult[dict])
def list_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> PageResult[dict]:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, total = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=page, size=size)
    return PageResult(items=items, total=total, page=page, size=size)


@router.get("/{module}/export")
def export_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> StreamingResponse:
    service = require_service(module)
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }
    items, _ = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=1, size=1_000_000)
    output = io.StringIO()
    output.write("\ufeff")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["id", *service.LIST_FIELDS, "status"])
    for item in items:
        values = [item.get("id"), *(item.get(field, "") for field in service.LIST_FIELDS),
                  item.get("status", "")]
        writer.writerow([
            "'" + str(value) if str(value or "").startswith(("=", "+", "-", "@")) else value
            for value in values
        ])
    return StreamingResponse(
        iter([output.getvalue()]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{module}.csv"'},
    )


@router.get("/{module}/{entry_id}", response_model=dict)
def get_entry(module: str, entry_id: int) -> dict[str, Any]:
    service = require_service(module)
    entry = service.get_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY} {entry_id} 不存在或已归档")
    return entry


@router.post("/{module}", response_model=ActionResult)
def create_entry(module: str, payload: EntryPayload) -> ActionResult:
    service = require_service(module)
    if module == "observation_gap":
        result = observation_flow.register_gap(payload.values)
        entry = result.get("gap")
        if entry is not None:
            entry = {**entry, "review": result.get("review")}
        return ActionResult(ok=bool(result["ok"]), message=result["message"], entry=entry)
    if module == "substitute_receipt":
        result = observation_flow.register_receipt(payload.values)
        return ActionResult(
            ok=bool(result["ok"]), message=result["message"], entry=result.get("receipt"))
    if module == "water_gauge" and payload.values.get("观测时间"):
        result = observation_flow.record_reading(payload.values)
        entry = result.get("reading")
        if entry is not None:
            entry = {**entry, "reviews": result.get("reviews", [])}
        return ActionResult(ok=bool(result["ok"]), message=result["message"], entry=entry)
    entry, missing = service.create_entry(payload.values)
    if missing:
        return ActionResult(ok=False, message=f"缺少必填字段：{'、'.join(missing)}")
    return ActionResult(ok=True, message=f"{service.ENTITY}已登记", entry=entry)


@router.post("/{module}/{entry_id}/actions", response_model=ActionResult)
def run_action(module: str, entry_id: int, payload: ActionPayload) -> ActionResult:
    service = require_service(module)
    action = payload.action.strip()
    if module == "substitute_receipt" and action == "核验回执":
        receipt, message = observation_flow.verify_receipt(entry_id)
        entry = receipt
        if receipt is not None:
            entry = {
                **receipt,
                "coverage": _receipt_coverage_safe(entry_id),
            }
        return ActionResult(ok=receipt is not None, message=message, entry=entry)
    if module == "dispatch_review" and action == "重新研判":
        review, evaluation, message = observation_flow.reassess(entry_id)
        entry = {**review, "evaluation": evaluation} if review is not None else None
        return ActionResult(ok=review is not None and evaluation is not None,
                            message=message, entry=entry)
    entry, message = service.run_action(entry_id, action)
    return ActionResult(ok=entry is not None, message=message, entry=entry)


def _receipt_coverage_safe(receipt_id: int) -> dict:
    from app.services import water_observation
    return water_observation.receipt_coverage(receipt_id)
