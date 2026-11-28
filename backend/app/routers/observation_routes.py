"""缺测待核 / 替代观测回执 / 发航复核的专用路由。

这些接口承担"登记时联动"和"重新研判"两类跨模块动作，
统一走 `observation_flow`，避免在路由里写业务判断。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from app.schemas import ActionResult
from app.services import observation_flow, water_observation

router = APIRouter(prefix="/api", tags=["缺测与替代观测"])


class GapPayload(BaseModel):
    values: dict[str, Any]


class ReceiptPayload(BaseModel):
    values: dict[str, Any]


class ReadingPayload(BaseModel):
    values: dict[str, Any]


class ReassessPayload(BaseModel):
    now: str | None = None


@router.post("/observation_gap/register", response_model=ActionResult)
def register_gap(payload: GapPayload) -> ActionResult:
    result = observation_flow.register_gap(payload.values)
    entry = result.get("gap")
    if entry is not None:
        entry = {**entry, "review": result.get("review")}
    return ActionResult(ok=bool(result["ok"]), message=result["message"], entry=entry)


@router.post("/substitute_receipt/register", response_model=ActionResult)
def register_receipt(payload: ReceiptPayload) -> ActionResult:
    result = observation_flow.register_receipt(payload.values)
    return ActionResult(
        ok=bool(result["ok"]), message=result["message"], entry=result.get("receipt"))


@router.post("/substitute_receipt/{receipt_id}/verify", response_model=ActionResult)
def verify_receipt(receipt_id: int, payload: ReassessPayload | None = None) -> ActionResult:
    receipt, message = observation_flow.verify_receipt(receipt_id)
    entry = (
        water_observation.receipt_coverage(receipt_id)
        if receipt is not None else None
    )
    return ActionResult(ok=receipt is not None, message=message, entry=entry)


@router.post("/water_gauge/record", response_model=ActionResult)
def record_reading(payload: ReadingPayload) -> ActionResult:
    result = observation_flow.record_reading(payload.values)
    entry = result.get("reading")
    if entry is not None:
        entry = {**entry, "reviews": result.get("reviews", [])}
    return ActionResult(ok=bool(result["ok"]), message=result["message"], entry=entry)


@router.post("/dispatch_review/{review_id}/reassess", response_model=ActionResult)
def reassess(review_id: int, payload: ReassessPayload | None = None) -> ActionResult:
    review, evaluation, message = observation_flow.reassess(
        review_id, payload.now if payload else None)
    entry = None
    if review is not None:
        entry = {**review, "evaluation": evaluation}
    return ActionResult(ok=review is not None and evaluation is not None,
                        message=message, entry=entry)


@router.get("/observation_gap/{gap_id}/receipts")
def gap_receipts(gap_id: int) -> dict[str, Any]:
    gap = water_observation.store.find("observation_gap", gap_id)
    return {
        "gap_id": gap_id,
        "found": gap is not None,
        "receipts": water_observation.receipts_for_gap(gap_id),
    }


@router.get("/substitute_receipt/{receipt_id}/coverage")
def receipt_coverage(receipt_id: int) -> dict[str, Any]:
    return water_observation.receipt_coverage(receipt_id)


@router.get("/observation_gap/{gap_id}/evaluation")
def gap_evaluation(gap_id: int) -> dict[str, Any]:
    gap = water_observation.store.find("observation_gap", gap_id)
    if gap is None:
        return {"found": False, "gap_id": gap_id}
    return water_observation.evaluate_gap(gap)


@router.get("/pipeline/route/{route_id}/observation")
def route_observation(route_id: int) -> dict[str, Any]:
    return water_observation.evaluate_route_observation(route_id)
