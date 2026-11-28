"""航线观测研判：把缺测待核、替代观测回执和原站读数拼成逐分钟的可通行结论。

核心规则（与 `observation.py` 的约定一致）：
* 没有观测的分钟不能按零读数判为可通行；
* 替代观测只有「已覆盖」的核验回执才计入覆盖，已受理/待核验回执只作为待办证据；
* 原站读数本身只覆盖观测那一分钟，和替代回执重叠时只算一次；
* 原站超警戒读数（包括迟到的）从观测时刻起阻断后续分钟，直到窗口结束；
* 每条缺测都挂一份发航复核，「重新研判」更新证据和结论，但不会跳过人工闭环。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.observation import (
    clip_interval,
    duration_minutes,
    format_moment,
    intersect_intervals,
    interval_payload,
    is_over_warning,
    merge_blocking,
    merge_intervals,
    minutes_of,
    parse_moment,
    point_interval,
    reading_state,
    subtract_window,
)
from app.store import store

OPEN_GAP_STATUSES = ("待核实", "代测受理中", "待复测")
PASSABLE = "可通行"
NOT_PASSABLE = "尚不能认作可通行"


def _route_label(route_id: int | None) -> dict[str, str]:
    route = store.find("route", route_id) if route_id else None
    if not route:
        return {"from": "—", "to": "—", "label": "—"}
    return {
        "from": str(route.get("起点港", "—")),
        "to": str(route.get("终点港", "—")),
        "label": f"{route.get('起点港', '—')}→{route.get('终点港', '—')}",
    }


def _gap_window(gap: dict[str, Any]) -> tuple[datetime, datetime] | None:
    start = parse_moment(gap.get("缺测开始"))
    end = parse_moment(gap.get("缺测结束"))
    if start is None or end is None or end <= start:
        return None
    return start, end


def _accepted_receipts(gap: dict[str, Any]) -> list[dict[str, Any]]:
    """关联该缺测的回执：优先按 gap_id，其次按站点+航线+时间重叠兜底。"""
    gap_start, gap_end = _gap_window(gap) or (None, None)
    receipts = []
    for row in store.rows("substitute_receipt"):
        linked = row.get("gap_id") == gap.get("id")
        if not linked and gap_start is not None:
            same_station = row.get("原站站点") == gap.get("监测站点")
            same_route = row.get("route_id") == gap.get("route_id")
            start = parse_moment(row.get("观测开始"))
            end = parse_moment(row.get("观测结束"))
            time_overlap = (
                start is not None and end is not None
                and start < gap_end and end > gap_start
            )
            linked = bool(same_station and same_route and time_overlap)
        if linked:
            receipts.append(row)
    return receipts


def _source_payload(
    source: dict[str, Any], start: datetime, end: datetime, gap_start: datetime, gap_end: datetime
) -> dict[str, Any]:
    clipped = clip_interval(start, end, gap_start, gap_end)
    minutes = duration_minutes(*clipped) if clipped else 0
    payload = dict(source)
    payload.update({
        "window": interval_payload(start, end),
        "actual_covered": interval_payload(*clipped) if clipped else None,
        "actual_minutes": minutes,
        "counts_as_coverage": bool(payload.get("counts_as_coverage")) and minutes > 0,
    })
    return payload


def _original_reading_sources(
    gap: dict[str, Any], gap_start: datetime, gap_end: datetime
) -> list[dict[str, Any]]:
    sources = []
    station = gap.get("监测站点")
    for row in store.rows("water_gauge"):
        if row.get("status") == "已撤回" or row.get("监测站点") != station:
            continue
        if gap.get("route_id") is not None and row.get("route_id") != gap.get("route_id"):
            continue
        if reading_state(row) != "正常":
            continue
        observed = parse_moment(row.get("观测时间"))
        if observed is None:
            continue
        point_start, point_end = point_interval(observed)
        if point_end <= gap_start or point_start >= gap_end:
            continue
        source = {
            "source_type": "原站读数",
            "reading_id": row.get("id"),
            "替代站点": None,
            "原站站点": station,
            "观测时间": row.get("观测时间"),
            "当前水位": row.get("当前水位"),
            "counts_as_coverage": True,
        }
        sources.append(_source_payload(source, point_start, point_end, gap_start, gap_end))
    return sources


def _receipt_sources(
    gap: dict[str, Any], gap_start: datetime, gap_end: datetime
) -> list[dict[str, Any]]:
    sources = []
    for row in _accepted_receipts(gap):
        start = parse_moment(row.get("观测开始"))
        end = parse_moment(row.get("观测结束"))
        if start is None or end is None or end <= start:
            continue
        source = {
            "source_type": "替代观测回执",
            "receipt_id": row.get("id"),
            "receipt_status": row.get("status"),
            "替代站点": row.get("替代站点"),
            "替代站类型": row.get("替代站类型"),
            "观测方式": row.get("观测方式"),
            "counts_as_coverage": row.get("status") == "已覆盖",
        }
        payload = _source_payload(source, start, end, gap_start, gap_end)
        if payload["actual_minutes"] == 0 and row.get("status") == "已覆盖":
            payload["note"] = "回执窗口与缺测窗口无交集，不构成覆盖"
        sources.append(payload)
    return sources


def _late_warning_readings(
    gap: dict[str, Any], gap_start: datetime, gap_end: datetime
) -> list[dict[str, Any]]:
    """窗口内（含迟到入库）的原站超警戒读数，全部作为复核证据保留。"""
    warnings = []
    station = gap.get("监测站点")
    for row in store.rows("water_gauge"):
        if row.get("status") == "已撤回" or row.get("监测站点") != station:
            continue
        if gap.get("route_id") is not None and row.get("route_id") != gap.get("route_id"):
            continue
        if not is_over_warning(row):
            continue
        observed = parse_moment(row.get("观测时间"))
        if observed is None or not (gap_start <= observed < gap_end):
            continue
        warnings.append({
            "reading_id": row.get("id"),
            "监测站点": station,
            "观测时间": row.get("观测时间"),
            "当前水位": row.get("当前水位"),
            "警戒水位": row.get("警戒水位"),
            "数据状态": reading_state(row),
            "late": True,
        })
    return warnings


def _over_warning_blocks(
    late_warnings: list[dict[str, Any]], gap_start: datetime, gap_end: datetime
) -> list[dict[str, Any]]:
    blocks = []
    for warning in late_warnings:
        observed = parse_moment(warning["观测时间"])
        if observed is None:
            continue
        block_start = max(observed, gap_start)
        if block_start >= gap_end:
            continue
        blocks.append({
            "start_dt": block_start,
            "end_dt": gap_end,
            "reasons": [
                f"原站迟到超警戒读数：{warning['监测站点']} {warning['观测时间']} "
                f"{warning['当前水位']}，复测前不能认作可通行"
            ],
        })
    return blocks


def _segments(
    gap_start: datetime,
    gap_end: datetime,
    passable: list[tuple[datetime, datetime]],
    blockers: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    boundaries = {gap_start, gap_end}
    for start, end in passable:
        boundaries.update((start, end))
    for blocker in blockers:
        boundaries.update((blocker["start_dt"], blocker["end_dt"]))
    ordered = sorted(boundaries)

    def reason_at(start: datetime) -> list[str]:
        return [
            reason for blocker in blockers
            if blocker["start_dt"] <= start < blocker["end_dt"]
            for reason in blocker["reasons"]
        ]

    def is_passable(start: datetime, end: datetime) -> bool:
        return any(left <= start and end <= right for left, right in passable)

    segments: list[dict[str, Any]] = []
    for start, end in zip(ordered, ordered[1:]):
        if end <= start:
            continue
        segment_passable = is_passable(start, end)
        reasons = [] if segment_passable else reason_at(start)
        state = PASSABLE if segment_passable else "阻断"
        last = segments[-1] if segments else None
        if (
            last and last["_start_dt"] == start
            and last["passable"] == segment_passable
            and last["reasons"] == reasons
        ):
            last["_end_dt"] = end
            continue
        segments.append({
            "_start_dt": start,
            "_end_dt": end,
            "start": format_moment(start),
            "end": format_moment(end),
            "minutes": duration_minutes(start, end),
            "passable": segment_passable,
            "state": state,
            "reasons": reasons,
        })
    # 合并相邻同状态同原因的分段
    merged: list[dict[str, Any]] = []
    for segment in segments:
        if (
            merged and merged[-1]["_end_dt"] == segment["_start_dt"]
            and merged[-1]["passable"] == segment["passable"]
            and merged[-1]["reasons"] == segment["reasons"]
        ):
            merged[-1]["_end_dt"] = segment["_end_dt"]
            merged[-1]["end"] = segment["end"]
            merged[-1]["minutes"] = duration_minutes(
                merged[-1]["_start_dt"], merged[-1]["_end_dt"])
        else:
            merged.append(segment)
    for segment in merged:
        segment.pop("_start_dt", None)
        segment.pop("_end_dt", None)
    return merged


def evaluate_gap(gap: dict[str, Any]) -> dict[str, Any]:
    """单条缺测的逐分钟研判结果。"""
    window = _gap_window(gap)
    if window is None:
        return {
            "gap_id": gap.get("id"),
            "station": gap.get("监测站点"),
            "found": False,
            "message": "缺测开始/结束时间无效，无法研判",
        }
    gap_start, gap_end = window
    station = str(gap.get("监测站点") or "—")

    sources = _receipt_sources(gap, gap_start, gap_end) + _original_reading_sources(
        gap, gap_start, gap_end)
    coverage_intervals: list[tuple[datetime, datetime]] = []
    for source in sources:
        if source["counts_as_coverage"] and source["actual_covered"]:
            coverage_intervals.append((
                parse_moment(source["actual_covered"]["start"]),
                parse_moment(source["actual_covered"]["end"]),
            ))
    coverage = merge_intervals(coverage_intervals)
    raw_minutes = sum(source["actual_minutes"] for source in sources if source["counts_as_coverage"])

    uncovered_intervals = subtract_window(gap_start, gap_end, coverage)
    late_warnings = _late_warning_readings(gap, gap_start, gap_end)
    blockers = [
        {
            "start_dt": start,
            "end_dt": end,
            "reasons": [
                f"未覆盖分钟 {format_moment(start)}-{format_moment(end)}："
                "没有观测，不能按零读数判为可通行"
            ],
        }
        for start, end in uncovered_intervals
    ]
    blockers.extend(_over_warning_blocks(late_warnings, gap_start, gap_end))

    not_passable = merge_blocking(blockers)
    blocked_intervals = [
        (parse_moment(item["start"]), parse_moment(item["end"]))
        for item in not_passable
    ]
    passable_intervals = intersect_intervals(coverage, subtract_window(
        gap_start, gap_end, blocked_intervals))

    passable_payload = [
        interval_payload(
            start, end,
            state=PASSABLE,
            basis=[
                f"替代观测覆盖：{source['替代站点']}（回执 #{source['receipt_id']}）"
                for source in sources
                if source["counts_as_coverage"] and source["actual_covered"]
                and parse_moment(source["actual_covered"]["start"]) <= start
                and parse_moment(source["actual_covered"]["end"]) >= end
            ],
        )
        for start, end in passable_intervals
    ]
    segments = _segments(gap_start, gap_end, passable_intervals, blockers)

    late_warning_count = len(late_warnings)
    conclusion = NOT_PASSABLE if not_passable or not passable_intervals else PASSABLE
    partial = bool(passable_intervals) and bool(not_passable)
    conclusion_label = (
        "部分区间尚不能认作可通行" if partial
        else conclusion
    )
    next_check = {
        "module": "water_gauge",
        "module_name": "水位监测",
        "path": "/water_gauge",
        "action": "记录水位",
        "station": station,
        "suggested_time": format_moment(gap_end),
        "text": (
            f"在水位监测登记{station} {format_moment(gap_end)} 的复测读数"
            f"（记录水位），用于解除 {format_moment(gap_start)}-{format_moment(gap_end)} 的复核"
        ),
    }
    review_rows = [
        {
            "id": row.get("id"),
            "复核编号": row.get("复核编号"),
            "status": row.get("status"),
            "复核结论": row.get("复核结论"),
        }
        for row in store.rows("dispatch_review")
        if row.get("gap_id") == gap.get("id") and row.get("status") != "已撤回"
    ]

    return {
        "found": True,
        "gap_id": gap.get("id"),
        "gap_status": gap.get("status"),
        "station": station,
        "data_state": gap.get("数据状态"),
        "data_state_note": (
            "暂无读数表示这段时间没有采到数，等待复测"
            if str(gap.get("数据状态")) == "暂无读数"
            else "记录异常表示已有记录不可信，需要追查后再研判"
        ),
        "window": interval_payload(gap_start, gap_end),
        "sources": sources,
        "receipts": [source for source in sources if source["source_type"] == "替代观测回执"],
        "coverage": [interval_payload(start, end) for start, end in coverage],
        "coverage_minutes": minutes_of(coverage),
        "raw_source_minutes": raw_minutes,
        "deduplicated_minutes": max(0, raw_minutes - minutes_of(coverage)),
        "uncovered": [
            interval_payload(
                start, end,
                state=NOT_PASSABLE,
                reason="没有观测的分钟不能按零读数判为可通行",
            )
            for start, end in uncovered_intervals
        ],
        "uncovered_minutes": minutes_of(uncovered_intervals),
        "late_warnings": late_warnings,
        "late_warning_count": late_warning_count,
        "passable": passable_payload,
        "passable_minutes": minutes_of(passable_intervals),
        "not_passable": not_passable,
        "not_passable_minutes": minutes_of(blocked_intervals),
        "segments": segments,
        "conclusion": conclusion,
        "conclusion_label": conclusion_label,
        "partial": partial,
        "next_check": next_check,
        "reviews": review_rows,
        "summary_text": _summary_text(
            station, gap, conclusion_label, passable_intervals, not_passable,
            late_warning_count),
    }


def _summary_text(
    station: str,
    gap: dict[str, Any],
    conclusion: str,
    passable: list[tuple[datetime, datetime]],
    not_passable: list[dict[str, Any]],
    late_warning_count: int,
) -> str:
    passable_text = "、".join(
        f"{format_moment(start)}-{format_moment(end)}" for start, end in passable
    ) or "无"
    blocked_text = "、".join(
        f"{item['start']}-{item['end']}（{'；'.join(item['reasons'])}）"
        for item in not_passable
    ) or "无"
    late_text = f"；含 {late_warning_count} 条迟到超警戒读数" if late_warning_count else ""
    return (
        f"{station} 缺测 {gap.get('缺测开始')}-{gap.get('缺测结束')}："
        f"可通行 {passable_text}；{conclusion} {blocked_text}{late_text}"
    )


def evaluate_route_observation(route_id: int) -> dict[str, Any]:
    route = store.find("route", route_id)
    if route is None:
        return {"found": False, "route_id": route_id, "gaps": []}
    gaps = [
        row for row in store.rows("observation_gap")
        if row.get("route_id") == route_id and row.get("status") in OPEN_GAP_STATUSES
    ]
    evaluations = [evaluate_gap(gap) for gap in gaps]
    label = _route_label(route_id)
    not_passable_minutes = sum(item.get("not_passable_minutes", 0) for item in evaluations)
    passable_minutes = sum(item.get("passable_minutes", 0) for item in evaluations)
    uncovered_minutes = sum(item.get("uncovered_minutes", 0) for item in evaluations)
    open_review_ids = sorted({
        review["id"]
        for item in evaluations
        for review in item.get("reviews", [])
        if review.get("status") in ("尚未完成", "人工处理中")
    })
    return {
        "found": True,
        "route_id": route_id,
        "route_from": label["from"],
        "route_to": label["to"],
        "route_label": label["label"],
        "gaps": evaluations,
        "summary": {
            "gap_count": len(evaluations),
            "passable_minutes": passable_minutes,
            "not_passable_minutes": not_passable_minutes,
            "uncovered_minutes": uncovered_minutes,
            "late_warning_count": sum(
                item.get("late_warning_count", 0) for item in evaluations),
            "open_review_ids": open_review_ids,
            "safe_to_navigate": not evaluations or not_passable_minutes == 0,
            "conclusion": (
                NOT_PASSABLE if not_passable_minutes > 0 or not evaluations
                else PASSABLE
            ),
        },
        "next_check": evaluations[0]["next_check"] if evaluations else None,
    }


def receipts_for_gap(gap_id: int) -> list[dict[str, Any]]:
    gap = store.find("observation_gap", gap_id)
    if gap is None:
        return []
    window = _gap_window(gap)
    if window is None:
        return []
    gap_start, gap_end = window
    return _receipt_sources(gap, gap_start, gap_end)


def receipt_coverage(receipt_id: int) -> dict[str, Any]:
    """单独查询一条回执：替代站是谁、和缺测窗口的实际交集有多少分钟。"""
    receipt = store.find("substitute_receipt", receipt_id)
    if receipt is None:
        return {"found": False, "receipt_id": receipt_id}

    start = parse_moment(receipt.get("观测开始"))
    end = parse_moment(receipt.get("观测结束"))
    if start is None or end is None or end <= start:
        return {"found": False, "receipt_id": receipt_id, "message": "回执观测时间无效"}

    gap = store.find("observation_gap", receipt.get("gap_id")) if receipt.get("gap_id") else None
    gap_start, gap_end = _gap_window(gap) if gap else (None, None)
    if gap_start is not None:
        clipped = clip_interval(start, end, gap_start, gap_end)
    else:
        clipped = (start, end)
    return {
        "found": True,
        "receipt_id": receipt.get("id"),
        "替代站点": receipt.get("替代站点"),
        "替代站类型": receipt.get("替代站类型"),
        "原站站点": receipt.get("原站站点"),
        "status": receipt.get("status"),
        "counts_as_coverage": receipt.get("status") == "已覆盖",
        "window_minutes": duration_minutes(start, end),
        "actual_covered": interval_payload(*clipped) if clipped else None,
        "实际覆盖分钟": duration_minutes(*clipped) if clipped else 0,
        "gap": {
            "id": gap.get("id"),
            "station": gap.get("监测站点"),
            "window": interval_payload(gap_start, gap_end),
        } if gap else None,
    }


def attach_late_warning(reading: dict[str, Any]) -> list[dict[str, Any]]:
    """超警戒读数入库时，自动挂到覆盖该时刻、尚未闭环的发航复核上。"""
    if not is_over_warning(reading):
        return []
    observed = parse_moment(reading.get("观测时间"))
    if observed is None:
        return []
    attached = []
    for review in store.rows("dispatch_review"):
        if review.get("status") not in ("尚未完成", "人工处理中"):
            continue
        gap = store.find("observation_gap", review.get("gap_id")) if review.get("gap_id") else None
        if gap is None:
            continue
        window = _gap_window(gap)
        if window is None:
            continue
        gap_start, gap_end = window
        if not (gap_start <= observed < gap_end):
            continue
        if gap.get("监测站点") != reading.get("监测站点"):
            continue
        evidence = review.setdefault("迟到超警戒记录", [])
        if any(item.get("reading_id") == reading.get("id") for item in evidence):
            continue
        evidence.append({
            "reading_id": reading.get("id"),
            "监测站点": reading.get("监测站点"),
            "观测时间": reading.get("观测时间"),
            "当前水位": reading.get("当前水位"),
        })
        review["待重新研判"] = True
        review["待办说明"] = "收到原站迟到超警戒读数，请重新研判"
        attached.append(review)
    return attached


def reassess_review(review: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """重新研判一条发航复核：更新证据、逐分钟区间和处理结果。"""
    gap = store.find("observation_gap", review.get("gap_id")) if review.get("gap_id") else None
    if gap is None:
        return {"ok": False, "message": "复核未关联缺测记录，无法研判", "review": review}

    evaluation = evaluate_gap(gap)
    if not evaluation.get("found"):
        return {"ok": False, "message": evaluation.get("message", "研判失败"), "review": review}

    moment = (now or datetime.now()).replace(second=0, microsecond=0)
    review["复核结论"] = evaluation["conclusion_label"]
    review["关联回执"] = [
        {
            "receipt_id": item["receipt_id"],
            "替代站点": item["替代站点"],
            "status": item["receipt_status"],
            "实际覆盖分钟": item["actual_minutes"],
            "actual_covered": item["actual_covered"],
        }
        for item in evaluation["receipts"]
    ]
    review["可通行区间"] = evaluation["passable"]
    review["阻断区间"] = evaluation["not_passable"]
    review["未覆盖区间"] = evaluation["uncovered"]
    review["迟到超警戒记录"] = evaluation["late_warnings"]
    review["下一次复测"] = evaluation["next_check"]
    review["最近研判时间"] = format_moment(moment)
    review["待重新研判"] = False
    review["研判次数"] = int(review.get("研判次数", 0) or 0) + 1
    review["处理结果"] = evaluation["summary_text"]
    if evaluation["conclusion"] == PASSABLE:
        review["待办说明"] = "替代观测已完整覆盖，待人工完成复核"
    else:
        review["待办说明"] = evaluation["next_check"]["text"]
    # 重新研判只更新结论和证据，不代替人工完成复核
    if review.get("status") not in ("尚未完成", "人工处理中"):
        review["status"] = "尚未完成"
    review["pending"] = True
    review["abnormal"] = bool(evaluation["not_passable"])

    log = review.setdefault("研判记录", [])
    log.append({
        "时间": format_moment(moment),
        "结论": evaluation["conclusion"],
        "可通行区间": evaluation["passable"],
        "阻断区间": evaluation["not_passable"],
        "迟到超警戒读数": [
            {"reading_id": item["reading_id"], "观测时间": item["观测时间"]}
            for item in evaluation["late_warnings"]
        ],
        "关联回执": [item["替代站点"] for item in evaluation["receipts"] if item["counts_as_coverage"]],
    })
    return {"ok": True, "message": f"已重新研判：{evaluation['conclusion_label']}", "review": review,
            "evaluation": evaluation}
