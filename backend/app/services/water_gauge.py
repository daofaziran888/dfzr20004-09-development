"""水位监测领域服务：记录站点读数，并区分"暂无读数"与"记录异常"。

水位的读数是点观测：一条记录只在观测时刻形成一个一分钟的观测点。
缺测窗口、替代观测回执和逐分钟可通行区间由 `observation.py` 的公共逻辑计算，
这里只负责把读数按站点整理好，交给航线研判使用。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.observation import (
    format_moment,
    is_over_warning,
    parse_moment,
    point_interval,
    reading_state,
    ABNORMAL_VALUES,
    NO_READING_VALUES,
)
from app.store import store


class WaterGaugeService(BaseModuleService):
    MODULE = "water_gauge"
    ENTITY = "水位记录"
    OPERATION_TERM = "记录水位"
    LIST_FIELDS = [
        "监测站点", "当前水位", "警戒水位", "观测时间", "数据状态",
        "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["监测站点", "当前水位", "警戒水位"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"记录水位": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = []

    REF_FIELDS = ["route_id"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing

        declared = str(values.get("数据状态") or "").strip()
        if declared and declared not in ("正常", *NO_READING_VALUES, *ABNORMAL_VALUES):
            return None, ["数据状态（只能是「正常」「暂无读数」或「记录异常」）"]

        observed = parse_moment(values.get("观测时间"))
        if observed is not None:
            values = {**values, "观测时间": format_moment(observed)}

        entry, missing = super().create_entry(values)
        if entry is None:
            return None, missing
        entry["数据状态"] = declared or (reading_state(values))
        entry["abnormal"] = entry["数据状态"] == "记录异常"
        return entry, []

    def readings_for_station(
        self, station: str, *, route_id: int | None = None
    ) -> list[dict[str, Any]]:
        rows = [
            row for row in store.rows(self.MODULE)
            if row.get("监测站点") == station and row.get("status") != "已撤回"
        ]
        if route_id is not None:
            rows = [row for row in rows if row.get("route_id") == route_id]
        return sorted(rows, key=lambda row: str(row.get("观测时间") or ""))

    def observed_intervals(
        self, station: str, *, route_id: int | None = None
    ) -> list[tuple[Any, Any]]:
        """该站点可信读数的点观测区间；暂无读数/记录异常不构成覆盖。"""
        intervals = []
        for row in self.readings_for_station(station, route_id=route_id):
            if reading_state(row) != "正常":
                continue
            observed = parse_moment(row.get("观测时间"))
            if observed is not None:
                intervals.append(point_interval(observed))
        return intervals

    def over_warning_readings(
        self, station: str | None = None, *, route_id: int | None = None
    ) -> list[dict[str, Any]]:
        rows = []
        for row in store.rows(self.MODULE):
            if row.get("status") == "已撤回":
                continue
            if station is not None and row.get("监测站点") != station:
                continue
            if route_id is not None and row.get("route_id") != route_id:
                continue
            if is_over_warning(row):
                rows.append(row)
        return rows
