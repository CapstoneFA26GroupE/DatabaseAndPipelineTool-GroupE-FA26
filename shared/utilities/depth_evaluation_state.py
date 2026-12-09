# shared bits of the dashboard's depth evaluation (CS4273_S4_Ticket 10): where its status lives in a
# route's meta, where its report is stored, and the short summary the dashboard shows. plain python so
# the backend can use it without numpy or the model
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

META_KEY = "depth_evaluation"

STATUS_PENDING = "pending"
STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
BUSY_STATUSES = (STATUS_PENDING, STATUS_RUNNING)

DEFAULT_MAX_FRAMES = 60
MIN_MAX_FRAMES = 6
MAX_MAX_FRAMES = 300


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def report_object_key(route_id: str) -> str:
    # this is where the latest full html report for a route is kept in minio
    return f"v1/routes/{route_id}/depth_evaluation/report.html"


_ROW_FIELDS = {
    "frames": "frames",
    "median_scale_error": "scale_error",
    "median_road_change": "flicker",
    "median_cross_camera_disagreement": "front_vs_wide",
    "median_valid_fraction": "usable_pixels",
    "median_sky_fraction": "sky",
    "median_depth_p95": "depth_p95_m",
    "median_seconds_per_frame": "seconds_per_frame",
    "frames_with_problems": "problem_frames",
}


def _rows(rows: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    out = []
    for row in rows or []:
        item = {"group": row.get(key)}
        for source, target in _ROW_FIELDS.items():
            item[target] = row.get(source)
        out.append(item)
    return out


def summary_from_results(results: dict[str, Any]) -> dict[str, Any]:
    # this keeps the parts of an evaluation's results.json that the dashboard shows
    meta = results.get("meta") or {}
    summaries = results.get("summaries") or {}
    records = results.get("records") or []
    return {
        "frames_evaluated": len(records),
        "front_frames": sum(1 for r in records if r.get("camera") == "front_regular"),
        "wide_frames": sum(1 for r in records if r.get("camera") == "front_wide"),
        "problem_frames": sum(1 for r in records if r.get("problems")),
        "key_findings": list(meta.get("key_findings") or []),
        "scenarios": list(meta.get("scenarios_in_route") or []),
        "by_place": _rows(summaries.get("by_place"), "place"),
        "by_light": _rows(summaries.get("by_light"), "light"),
        "cameras": _rows(summaries.get("by_camera"), "camera"),
        "camera_height_m": meta.get("camera_height_m"),
        "model": meta.get("model"),
        "device": meta.get("device"),
    }
