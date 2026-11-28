"""观测覆盖计算：缺测窗口、替代观测回执与逐分钟可通行区间的公共逻辑。

这里的几个约定是整个缺测复核的基础：

* 水位读数只在观测时刻形成一个"点观测"，一个采样点最多覆盖一分钟；
* 替代观测回执代表一段连续代测窗口，实际覆盖分钟取它和缺测窗口的交集；
* 多个来源覆盖同一分钟时只能计一次，重叠部分不得重复累加；
* 没有观测的分钟不是 0 读数，不能据此判定可通行；
* 超警戒读数从观测时刻起，在其后到下一读数（或窗口结束）之间持续生效。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Iterable

TIME_FORMAT = "%Y-%m-%d %H:%M"
TIME_FORMATS = (TIME_FORMAT, "%Y-%m-%d %H:%M:%S", "%Y-%m-%d")

NO_READING_VALUES = {"", "暂无读数", "无读数", "无数据", "—", "-", "未观测"}
ABNORMAL_VALUES = {"记录异常", "异常", "错误", "无效", "乱码"}
OVER_WARNING_VALUES = ("超警戒", "超警", "超汛限")


def parse_moment(value: Any) -> datetime | None:
    """把业务里的时间字符串解析成分钟精度的时间。"""
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in TIME_FORMATS:
        try:
            parsed = datetime.strptime(text, fmt)
            return parsed.replace(second=0, microsecond=0)
        except ValueError:
            continue
    return None


def format_moment(value: datetime | None) -> str:
    return value.strftime(TIME_FORMAT) if value else ""


def duration_minutes(start: datetime, end: datetime) -> int:
    return max(0, int((end - start).total_seconds() // 60))


def point_interval(moment: datetime) -> tuple[datetime, datetime]:
    """一条采样读数按一分钟的点观测计算，避免把单点读数当作整段观测。"""
    return moment, moment + timedelta(minutes=1)


def clip_interval(
    start: datetime, end: datetime, window_start: datetime, window_end: datetime
) -> tuple[datetime, datetime] | None:
    clipped_start = max(start, window_start)
    clipped_end = min(end, window_end)
    if clipped_end <= clipped_start:
        return None
    return clipped_start, clipped_end


def merge_intervals(
    intervals: Iterable[tuple[datetime, datetime]]
) -> list[tuple[datetime, datetime]]:
    ordered = sorted((start, end) for start, end in intervals if end > start)
    merged: list[tuple[datetime, datetime]] = []
    for start, end in ordered:
        if not merged or start > merged[-1][1]:
            merged.append((start, end))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
    return merged


def subtract_window(
    window_start: datetime,
    window_end: datetime,
    covered: Iterable[tuple[datetime, datetime]],
) -> list[tuple[datetime, datetime]]:
    """从窗口里扣掉已覆盖区间，得到没有任何观测的空档。"""
    remaining: list[tuple[datetime, datetime]] = []
    cursor = window_start
    for start, end in merge_intervals(covered):
        if end <= cursor:
            continue
        if start > cursor:
            remaining.append((cursor, min(start, window_end)))
        cursor = max(cursor, end)
        if cursor >= window_end:
            break
    if cursor < window_end:
        remaining.append((cursor, window_end))
    return [(start, end) for start, end in remaining if end > start]


def overlap_minutes(
    left: Iterable[tuple[datetime, datetime]],
    right: Iterable[tuple[datetime, datetime]],
) -> int:
    """两组覆盖区间的重叠分钟，用来证明多站覆盖没有被重复计数。"""
    total = 0
    left_merged = merge_intervals(left)
    right_merged = merge_intervals(right)
    for left_start, left_end in left_merged:
        for right_start, right_end in right_merged:
            start = max(left_start, right_start)
            end = min(left_end, right_end)
            if end > start:
                total += duration_minutes(start, end)
    return total


def intersect_intervals(
    left: Iterable[tuple[datetime, datetime]],
    right: Iterable[tuple[datetime, datetime]],
) -> list[tuple[datetime, datetime]]:
    """两组合并后区间的交集：只有既被观测、又未被阻断的分钟才可通行。"""
    intersections = []
    for left_start, left_end in merge_intervals(left):
        for right_start, right_end in merge_intervals(right):
            start = max(left_start, right_start)
            end = min(left_end, right_end)
            if end > start:
                intersections.append((start, end))
    return merge_intervals(intersections)


def minutes_of(intervals: Iterable[tuple[datetime, datetime]]) -> int:
    return sum(duration_minutes(start, end) for start, end in intervals)


def reading_state(row: dict[str, Any]) -> str:
    """区分"暂无读数"和"记录异常"：前者是没采到数，后者是记录本身不可信。"""
    declared = str(row.get("数据状态") or "").strip()
    level = str(row.get("当前水位") or "").strip()
    if declared in ABNORMAL_VALUES or level in ABNORMAL_VALUES:
        return "记录异常"
    if declared == "暂无读数" or level in NO_READING_VALUES:
        return "暂无读数"
    return "正常"


def is_over_warning(row: dict[str, Any]) -> bool:
    level = str(row.get("当前水位") or "")
    return any(word in level for word in OVER_WARNING_VALUES)


def interval_payload(
    start: datetime, end: datetime, **extra: Any
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "start": format_moment(start),
        "end": format_moment(end),
        "minutes": duration_minutes(start, end),
    }
    payload.update(extra)
    return payload


def merge_blocking(
    segments: Iterable[dict[str, Any]]
) -> list[dict[str, Any]]:
    """按时间合并阻断段，重叠但原因不同的区间保留双方原因。"""
    ordered = sorted(
        (segment for segment in segments if segment["end_dt"] > segment["start_dt"]),
        key=lambda item: item["start_dt"],
    )
    merged: list[dict[str, Any]] = []
    for segment in ordered:
        if merged and segment["start_dt"] < merged[-1]["end_dt"]:
            last = merged[-1]
            last["end_dt"] = max(last["end_dt"], segment["end_dt"])
            for reason in segment["reasons"]:
                if reason not in last["reasons"]:
                    last["reasons"].append(reason)
        else:
            merged.append({
                "start_dt": segment["start_dt"],
                "end_dt": segment["end_dt"],
                "reasons": list(segment["reasons"]),
            })
    return [
        interval_payload(
            item["start_dt"],
            item["end_dt"],
            reasons=item["reasons"],
            passable=False,
        )
        for item in merged
    ]
