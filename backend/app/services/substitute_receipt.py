"""替代观测回执领域服务：缺测期间由其他站点代测，回执是唯一可核验的覆盖凭证。

一条回执必须能回答三件事：
1. 替代站是谁（替代站点、替代站类型）；
2. 实际覆盖了哪几分钟（与缺测窗口取交集，不含窗口外的部分）；
3. 回执是否已被接受（只有已接受回执才进入可通行判定）。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.observation import (
    format_moment,
    merge_intervals,
    minutes_of,
    parse_moment,
)
from app.store import store


def _int_or_none(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class SubstituteReceiptService(BaseModuleService):
    MODULE = "substitute_receipt"
    ENTITY = "替代观测回执"
    OPERATION_TERM = "登记回执"
    LIST_FIELDS = [
        "替代站点", "替代站类型", "原站站点", "观测开始", "观测结束",
        "观测方式", "登记编号", "负责人", "备注说明",
    ]
    REQUIRED_FIELDS = ["替代站点", "原站站点", "观测开始", "观测结束"]
    STATUS_ORDER = ["待核验", "已受理", "已覆盖", "覆盖不足", "已退回"]
    ACTION_RULES = {
        "核验回执": "已覆盖",
        "受理代测": "已受理",
        "判定覆盖不足": "覆盖不足",
        "退回回执": "已退回",
    }
    NEGATIVE_ACTIONS = ["覆盖不足", "已退回"]
    REF_FIELDS = ["gap_id", "route_id"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 先解析关联缺测：挂了 gap_id 时，原站站点/航线直接继承，值班员不用重复填。
        gap_id = _int_or_none(values.get("gap_id"))
        gap = store.find("observation_gap", gap_id) if gap_id is not None else None
        if gap is not None:
            values = {
                **values,
                "原站站点": values.get("原站站点") or gap.get("监测站点"),
            }
            if values.get("route_id") in (None, "") and gap.get("route_id") is not None:
                values = {**values, "route_id": gap.get("route_id")}

        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing

        start = parse_moment(values.get("观测开始"))
        end = parse_moment(values.get("观测结束"))
        if start is None or end is None:
            return None, ["观测开始/观测结束（时间格式应为 YYYY-MM-DD HH:MM）"]
        if end <= start:
            return None, ["观测结束（必须晚于观测开始）"]

        rows = store.rows(self.MODULE)
        entry: dict[str, Any] = {
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
        }
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["观测开始"] = format_moment(start)
        entry["观测结束"] = format_moment(end)
        entry["覆盖分钟"] = int((end - start).total_seconds() // 60)
        if not str(entry.get("登记编号") or "").strip():
            entry["登记编号"] = f"SUBS-{entry['id']:04d}"
        if gap is not None:
            entry["gap_id"] = int(gap["id"])
            entry["route_id"] = gap.get("route_id")
            entry["原站站点"] = gap.get("监测站点", entry.get("原站站点"))
        else:
            gap_id_value = _int_or_none(values.get("route_id"))
            if gap_id_value is not None:
                entry["route_id"] = gap_id_value
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if entry.get("status") == "已退回" and action == "核验回执":
            return None, "回执已退回，需重新登记后再核验"
        entry["status"] = target
        entry["pending"] = target in ("待核验", "已受理")
        entry["abnormal"] = target in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"

    def receipt_window(self, entry: dict[str, Any]) -> tuple[Any, Any] | None:
        start = parse_moment(entry.get("观测开始"))
        end = parse_moment(entry.get("观测结束"))
        if start is None or end is None or end <= start:
            return None
        return start, end

    def accepted_receipts(self, gateway_key: str | None = None) -> list[dict[str, Any]]:
        """已核验通过的回执才算作可依据的替代覆盖。"""
        receipts = [
            row for row in store.rows(self.MODULE)
            if row.get("status") == "已覆盖"
        ]
        if gateway_key is not None:
            receipts = [row for row in receipts if row.get("替代站点") == gateway_key]
        return receipts


def combined_coverage(receipts: list[dict[str, Any]]) -> list[tuple[Any, Any]]:
    """多条已接受回执合并后的覆盖区间，重叠部分只算一次。"""
    intervals = []
    for receipt in receipts:
        start = parse_moment(receipt.get("观测开始"))
        end = parse_moment(receipt.get("观测结束"))
        if start is not None and end is not None and end > start:
            intervals.append((start, end))
    return merge_intervals(intervals)


def coverage_minutes(receipts: list[dict[str, Any]]) -> int:
    return minutes_of(combined_coverage(receipts))
