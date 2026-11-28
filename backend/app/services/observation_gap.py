"""缺测待核领域服务：原站一整段没有观测时先登记缺口，再等替代观测。

与普通水位记录的区别：
* 缺测待核描述的是"一段时间没有可用观测"，不是一个水位读数；
* 「数据状态」必须明确是「暂无读数」还是「记录异常」，值班员据此决定等待复测还是追查记录；
* 缺口没有闭环前一直参与航线研判，不能被当作零读数放行。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.observation import (
    format_moment,
    parse_moment,
)
from app.store import store

GAP_STATUSES_OPEN = ("待核实", "代测受理中", "待复测")


def _int_or_none(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class ObservationGapService(BaseModuleService):
    MODULE = "observation_gap"
    ENTITY = "缺测待核"
    OPERATION_TERM = "登记缺测"
    LIST_FIELDS = [
        "监测站点", "缺测开始", "缺测结束", "数据状态",
        "缺测原因", "缺测分钟", "登记编号", "负责人", "备注说明",
    ]
    REQUIRED_FIELDS = ["监测站点", "缺测开始", "缺测结束", "数据状态"]
    STATUS_ORDER = ["待核实", "代测受理中", "待复测", "已闭环", "已撤回"]
    ACTION_RULES = {
        "受理代测": "代测受理中",
        "登记复测": "待复测",
        "复核闭环": "已闭环",
        "提交确认": "待核实",
        "撤回记录": "已撤回",
    }
    NEGATIVE_ACTIONS: list[str] = []
    REF_FIELDS = ["route_id"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing

        start = parse_moment(values.get("缺测开始"))
        end = parse_moment(values.get("缺测结束"))
        if start is None or end is None:
            return None, ["缺测开始/缺测结束（时间格式应为 YYYY-MM-DD HH:MM）"]
        if end <= start:
            return None, ["缺测结束（必须晚于缺测开始）"]

        data_state = str(values.get("数据状态") or "").strip()
        if data_state not in ("暂无读数", "记录异常"):
            return None, ["数据状态（只能是「暂无读数」或「记录异常」）"]

        rows = store.rows(self.MODULE)
        entry: dict[str, Any] = {
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
        }
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["监测站点"] = str(values.get("监测站点") or "").strip()
        entry["缺测开始"] = format_moment(start)
        entry["缺测结束"] = format_moment(end)
        entry["缺测分钟"] = int((end - start).total_seconds() // 60)
        entry["数据状态"] = data_state
        if not str(entry.get("登记编号") or "").strip():
            entry["登记编号"] = f"GAP-{entry['id']:04d}"
        route_id = _int_or_none(values.get("route_id"))
        if route_id is not None:
            entry["route_id"] = route_id
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = data_state == "记录异常"
        entry["复测次数"] = 0
        rows.append(entry)
        return entry, []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if entry.get("status") == "已撤回" and action != "提交确认":
            return None, f"{self.ENTITY}已撤回，不能执行「{action}」"

        entry["status"] = target
        entry["pending"] = target != "已撤回"
        if action == "登记复测":
            entry["复测次数"] = int(entry.get("复测次数", 0) or 0) + 1
        return entry, f"{self.ENTITY}已{action}"

    def gap_window(self, entry: dict[str, Any]) -> tuple[Any, Any] | None:
        start = parse_moment(entry.get("缺测开始"))
        end = parse_moment(entry.get("缺测结束"))
        if start is None or end is None or end <= start:
            return None
        return start, end

    def open_gaps(self, route_id: int | None = None) -> list[dict[str, Any]]:
        gaps = [
            row for row in store.rows(self.MODULE)
            if str(row.get("status")) in GAP_STATUSES_OPEN
        ]
        if route_id is not None:
            gaps = [row for row in gaps if row.get("route_id") == route_id]
        return gaps
