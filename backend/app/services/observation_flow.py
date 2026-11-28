"""缺测与替代观测联动：登记缺测、核验回执、自动生成/重研判发航复核。

业务约束集中在这里，路由层只做参数转发：
* 缺测登记后立即生成发航复核，结论先是「尚不能认作可通行」；
* 回执核验通过（已覆盖）时同步更新所属复核的证据；
* 原站超警戒读数（含迟到）入库后挂到尚未完成的复核，并标记待重新研判；
* 只有复核未完成时，迟到的超警戒记录会一直留在复核上可查。
"""
from __future__ import annotations

from typing import Any

from app.services import water_observation
from app.services.dispatch_review import DispatchReviewService
from app.services.observation import parse_moment
from app.services.observation_gap import ObservationGapService
from app.services.substitute_receipt import SubstituteReceiptService
from app.store import store

gap_service = ObservationGapService()
receipt_service = SubstituteReceiptService()
review_service = DispatchReviewService()


def register_gap(values: dict[str, Any]) -> dict[str, Any]:
    gap, missing = gap_service.create_entry(values)
    if gap is None:
        message = (
            f"缺少必填字段：{'、'.join(missing)}"
            if missing and all(field in gap_service.REQUIRED_FIELDS for field in missing)
            else f"登记失败：{'、'.join(missing)}"
        )
        return {"ok": False, "message": message, "gap": None, "review": None}

    review = review_service.create_from_gap(gap)
    evaluation = water_observation.evaluate_gap(gap)
    review["复核结论"] = evaluation.get("conclusion_label", "尚不能认作可通行")
    review["未覆盖区间"] = evaluation.get("uncovered", [])
    review["下一次复测"] = evaluation.get("next_check")
    review["处理结果"] = evaluation.get("summary_text")
    review["待办说明"] = evaluation.get("next_check", {}).get("text", review.get("待办说明"))
    return {"ok": True, "message": "缺测待核已登记，发航复核已生成", "gap": gap, "review": review}


def register_receipt(values: dict[str, Any]) -> dict[str, Any]:
    receipt, missing = receipt_service.create_entry(values)
    if receipt is None:
        return {"ok": False, "message": f"登记失败：{'、'.join(missing)}", "receipt": None}

    review = None
    if receipt.get("gap_id"):
        review = _sync_review_for_gap(int(receipt["gap_id"]))
    return {
        "ok": True,
        "message": "替代观测回执已登记，核验通过后计入覆盖",
        "receipt": water_observation.receipt_coverage(int(receipt["id"])),
        "review": review,
    }


def verify_receipt(receipt_id: int, action: str = "核验回执") -> tuple[dict[str, Any] | None, str]:
    receipt, message = receipt_service.run_action(receipt_id, action)
    if receipt is None:
        return None, message
    if receipt.get("gap_id"):
        _sync_review_for_gap(int(receipt["gap_id"]))
        gap = store.find("observation_gap", receipt["gap_id"])
        if gap is not None and receipt.get("status") == "已覆盖":
            if gap.get("status") == "代测受理中":
                gap["status"] = "待复测"
            gap["待重新研判"] = True
    return receipt, message


def _sync_review_for_gap(gap_id: int) -> dict[str, Any] | None:
    gap = store.find("observation_gap", gap_id)
    if gap is None:
        return None
    reviews = review_service.reviews_for_gap(gap_id)
    if not reviews:
        review = review_service.create_from_gap(gap)
    else:
        review = reviews[-1]
    evaluation = water_observation.evaluate_gap(gap)
    review["复核结论"] = evaluation.get("conclusion_label")
    review["关联回执"] = [
        {
            "receipt_id": item["receipt_id"],
            "替代站点": item["替代站点"],
            "status": item["receipt_status"],
            "实际覆盖分钟": item["actual_minutes"],
            "actual_covered": item["actual_covered"],
        }
        for item in evaluation.get("receipts", [])
    ]
    review["未覆盖区间"] = evaluation.get("uncovered", [])
    review["下一次复测"] = evaluation.get("next_check")
    review["待办说明"] = evaluation.get("next_check", {}).get("text", review.get("待办说明"))
    review["待重新研判"] = True
    return review


def record_reading(values: dict[str, Any]) -> dict[str, Any]:
    from app.services.water_gauge import WaterGaugeService

    gauge_service = WaterGaugeService()
    reading, missing = gauge_service.create_entry(values)
    if reading is None:
        return {"ok": False, "message": f"登记失败：{'、'.join(missing)}", "reading": None,
                "reviews": []}
    attached = water_observation.attach_late_warning(reading)
    message = "水位记录已登记"
    if attached:
        message += f"，已挂到 {len(attached)} 条尚未完成的发航复核，需重新研判"
    return {"ok": True, "message": message, "reading": reading, "reviews": attached}


def reassess(review_id: int, now_token: str | None = None) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str]:
    review = store.find("dispatch_review", review_id)
    if review is None:
        return None, None, f"发航复核 {review_id} 不存在或已归档"
    now = parse_moment(now_token) if now_token else None
    result = water_observation.reassess_review(review, now=now)
    if not result.get("ok"):
        return review, None, str(result.get("message"))
    gap = store.find("observation_gap", review.get("gap_id")) if review.get("gap_id") else None
    if gap is not None:
        gap["待重新研判"] = False
    return review, result.get("evaluation"), "发航复核已重新研判"
