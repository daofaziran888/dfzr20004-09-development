"""发航复核领域服务：水位观测缺测或迟到超警戒时，发航结论必须挂起复核。

复核单有两种来源：
* 缺测待核登记后自动生成，结论先是「尚不能认作可通行」，等替代观测回执；
* 迟到的原站超警戒读数录入后自动生成，进入「尚未完成」状态等待人工处理。

「重新研判」只更新结论与证据，不关闭复核；只有「完成复核」才会闭环，
保证迟到的超警戒记录始终能在复核单上查到处理结果。
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from app.services.base import BaseModuleService
from app.services.observation import (
    format_moment,
    is_over_warning,
    parse_moment,
)
from app.store import store


def _int_or_none(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


class DispatchReviewService(BaseModuleService):
    MODULE = "dispatch_review"
    ENTITY = "发航复核"
    OPERATION_TERM = "发起复核"
    LIST_FIELDS = [
        "复核编号", "码头/航段", "复核类型", "触发来源", "复核开始", "复核结束",
        "复核结论", "待办说明", "登记编号", "负责人", "备注说明",
    ]
    REQUIRED_FIELDS = ["码头/航段", "复核类型", "复核开始", "复核结束"]
    STATUS_ORDER = ["尚未完成", "人工处理中", "已完成", "已撤回"]
    ACTION_RULES = {
        "重新研判": "尚未完成",
        "转入人工": "人工处理中",
        "完成复核": "已完成",
        "撤回复核": "已撤回",
    }
    NEGATIVE_ACTIONS: list[str] = []
    REF_FIELDS = ["route_id", "gap_id", "receipt_id"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing
        start = parse_moment(values.get("复核开始"))
        end = parse_moment(values.get("复核结束"))
        if start is None or end is None:
            return None, ["复核开始/复核结束（时间格式应为 YYYY-MM-DD HH:MM）"]
        if end <= start:
            return None, ["复核结束（必须晚于复核开始）"]

        rows = store.rows(self.MODULE)
        entry: dict[str, Any] = {
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
        }
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        if not str(entry.get("复核编号") or "").strip():
            entry["复核编号"] = f"REVIEW-{entry['id']:04d}"
        if not str(entry.get("登记编号") or "").strip():
            entry["登记编号"] = entry["复核编号"]
        entry["复核开始"] = format_moment(start)
        entry["复核结束"] = format_moment(end)
        for ref in self.REF_FIELDS:
            ref_value = _int_or_none(values.get(ref))
            if ref_value is not None:
                entry[ref] = ref_value
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = bool(values.get("abnormal"))
        entry["研判次数"] = 0
        entry["关联回执"] = []
        entry["未覆盖分钟"] = []
        rows.append(entry)
        return entry, []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if entry.get("status") == "已完成" and action != "重新研判":
            return None, "复核已完成，如需再研判请先重新研判"
        entry["status"] = target
        entry["pending"] = target in ("尚未完成", "人工处理中")
        if action == "重新研判":
            entry["研判次数"] = int(entry.get("研判次数", 0) or 0) + 1
        if action == "完成复核":
            entry["abnormal"] = bool(entry.get("abnormal"))
        return entry, f"{self.ENTITY}已{action}"

    def create_from_gap(
        self,
        gap: dict[str, Any],
        *,
        trigger: str = "缺测待核",
        conclusion: str = "尚不能认作可通行",
        todo: str = "",
        review_type: str = "缺测复核",
        abnormal: bool = False,
    ) -> dict[str, Any]:
        start = parse_moment(gap.get("缺测开始"))
        end = parse_moment(gap.get("缺测结束"))
        route = store.find("route", gap.get("route_id")) if gap.get("route_id") else None
        location = (
            f"{route.get('起点港')}→{route.get('终点港')}" if route
            else gap.get("监测站点", "—")
        )
        entry, _ = self.create_entry({
            "码头/航段": f"{location} / {gap.get('监测站点', '—')}",
            "复核类型": review_type,
            "触发来源": f"{trigger} #{gap.get('id')}",
            "复核开始": format_moment(start),
            "复核结束": format_moment(end),
            "复核结论": conclusion,
            "待办说明": todo or "等待替代观测回执，未覆盖分钟不得认作可通行",
            "route_id": gap.get("route_id"),
            "gap_id": gap.get("id"),
            "负责人": gap.get("负责人"),
            "abnormal": abnormal,
        })
        assert entry is not None
        return entry

    def reviews_for_gap(self, gap_id: int) -> list[dict[str, Any]]:
        return [row for row in store.rows(self.MODULE) if row.get("gap_id") == gap_id]

    def open_reviews(self, route_id: int | None = None) -> list[dict[str, Any]]:
        reviews = [
            row for row in store.rows(self.MODULE)
            if row.get("status") in ("尚未完成", "人工处理中")
        ]
        if route_id is not None:
            reviews = [row for row in reviews if row.get("route_id") == route_id]
        return reviews


def late_warning_block(
    reading: dict[str, Any], window_end: Any | None = None
) -> dict[str, Any] | None:
    """迟到超警戒读数从观测时刻起持续生效，直到窗口结束。"""
    observed = parse_moment(reading.get("观测时间"))
    if observed is None or not is_over_warning(reading):
        return None
    end = observed + timedelta(minutes=1)
    if window_end is not None and window_end > observed:
        end = window_end
    return {
        "start_dt": observed,
        "end_dt": end,
        "reasons": [f"迟到超警戒读数：{reading.get('监测站点', '—')} {reading.get('当前水位')}"],
    }
