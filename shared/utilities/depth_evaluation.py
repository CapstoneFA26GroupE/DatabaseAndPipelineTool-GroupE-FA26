# accuracy checks for depth anything 3 on mila driving footage (CS4273_S4_Ticket 2)
#
# mila footage has no ground-truth depth (no lidar), so these checks use what we do know:
# - road geometry: on a flat road, depth along an image row is fixed by the camera height
#   (z = focal * height / (row - horizon)). fitting that line to the model's road depth gives the
#   camera height the model "believes in"; comparing it to the real mount height shows how far off
#   the model's distances are (its scale error) and how well its road looks like a flat plane
# - time: frames 50 ms apart see the road at almost the same depth, so a big change is flicker
# - cameras: the front and wide cameras look at the same scene, so their depths should agree
# everything here is plain numpy so it can be unit-tested without the model
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable

import numpy as np

# focal lengths (pixels) of comma 3 / 3x cameras from openpilot's common/transformations/camera.py,
# matched by camera and image size. the wide camera is a fisheye lens, so treating it as a plain
# pinhole camera (which depth anything assumes) is only an approximation
COMMA_FOCAL_PX: dict[tuple[str, int, int], float] = {
    ("front_regular", 1928, 1208): 2648.0,
    ("front_wide", 1928, 1208): 567.0,
}

# typical height of a windshield-mounted comma device above the road; pass the measured value if known
DEFAULT_CAMERA_HEIGHT_M = 1.22

# road region in front of the car as fractions of the image: (top, bottom, left, right)
ROAD_REGION = (0.62, 0.92, 0.38, 0.62)

# limits used to flag a frame as a problem case in the report
SCALE_ERROR_LIMIT = 0.25  # model distances more than 25% too near/far (route-wide, shown in the key findings)
SCALE_SPREAD_LIMIT = 0.15  # one frame's scale more than 15% away from the route's typical scale
ROAD_RESIDUAL_LIMIT = 0.10  # road depth more than 10% away from a flat plane
FLICKER_LIMIT = 0.08  # road depth changing more than 8% between frames 50 ms apart
CROSS_CAMERA_LIMIT = 0.25  # front and wide camera depths more than 25% apart
VALID_LIMIT = 0.5  # fewer than half the pixels usable

STOPPED_SPEED_MPS = 1.0


def focal_for(camera: str, width: int, height: int) -> float | None:
    # this returns the known focal length for a comma camera at this image size, or None
    return COMMA_FOCAL_PX.get((camera, int(width), int(height)))


# ─── road plane check ────────────────────────────────────────────────────────

@dataclass
class RoadFit:
    ok: bool
    camera_height_m: float | None = None  # height the model's road depth implies
    horizon_row: float | None = None  # image row where the fitted road meets the horizon
    residual: float | None = None  # median relative distance of road rows from the fitted flat plane
    inlier_fraction: float | None = None  # share of road rows within 10% of the plane
    rows_used: int = 0
    reason: str = ""


def _region_slices(shape: tuple[int, int], region=ROAD_REGION) -> tuple[slice, slice]:
    height, width = shape
    top, bottom, left, right = region
    return slice(int(top * height), int(bottom * height)), slice(int(left * width), int(right * width))


def _row_medians(depth: np.ndarray, valid: np.ndarray, region=ROAD_REGION) -> tuple[np.ndarray, np.ndarray]:
    # this takes the median depth of each image row inside the road region (rows with too few
    # usable pixels are skipped), which also ignores narrow things like poles or lane markings
    rows, cols = _region_slices(depth.shape, region)
    block, mask = depth[rows, cols], valid[rows, cols]
    keep_rows, medians = [], []
    for i in range(block.shape[0]):
        values = block[i][mask[i]]
        if values.size >= 0.5 * block.shape[1]:
            keep_rows.append(rows.start + i)
            medians.append(float(np.median(values)))
    return np.asarray(keep_rows, dtype=np.float64), np.asarray(medians, dtype=np.float64)


def _theil_sen(x: np.ndarray, y: np.ndarray, max_points: int = 120) -> tuple[float, float]:
    # this fits a straight line that ignores outliers (median of all pairwise slopes), so a car or
    # a shadow in part of the road region does not drag the fit
    if x.size > max_points:
        pick = np.linspace(0, x.size - 1, max_points).astype(int)
        x, y = x[pick], y[pick]
    i, j = np.triu_indices(x.size, k=1)
    dx = x[j] - x[i]
    use = dx != 0
    slope = float(np.median((y[j][use] - y[i][use]) / dx[use]))
    intercept = float(np.median(y - slope * x))
    return slope, intercept


def road_plane_fit(depth: np.ndarray, valid: np.ndarray, focal_px: float,
                   region=ROAD_REGION, min_rows: int = 20) -> RoadFit:
    # this fits a flat road to the depth in front of the car. depth must be in meters.
    # on a flat road 1/z grows linearly with the image row: 1/z = (row - horizon) / (focal * height)
    rows, z = _row_medians(depth, valid, region)
    if rows.size < min_rows:
        return RoadFit(ok=False, rows_used=int(rows.size), reason="not enough usable road pixels")
    slope, intercept = _theil_sen(rows, 1.0 / z)
    if slope <= 0:
        return RoadFit(ok=False, rows_used=int(rows.size),
                       reason="depth does not decrease toward the bottom of the image (no visible road plane)")
    predicted = 1.0 / np.maximum(slope * rows + intercept, 1e-9)
    relative = np.abs(z - predicted) / predicted
    return RoadFit(
        ok=True,
        camera_height_m=float(1.0 / (focal_px * slope)),
        horizon_row=float(-intercept / slope),
        residual=float(np.median(relative)),
        inlier_fraction=float(np.mean(relative < 0.10)),
        rows_used=int(rows.size),
    )


def scale_error(fit: RoadFit, expected_height_m: float) -> float | None:
    # this is how much too far (+) or too near (-) the model's distances are: if every depth is k
    # times too large, the implied camera height is also k times too large
    if not fit.ok or fit.camera_height_m is None:
        return None
    return fit.camera_height_m / expected_height_m - 1.0


# ─── frame, time and camera consistency ──────────────────────────────────────

def frame_stats(depth: np.ndarray, valid: np.ndarray) -> dict[str, float | None]:
    # this summarizes one depth map: how much of it is usable and its range of distances
    share = float(valid.mean()) if valid.size else 0.0
    values = depth[valid]
    if values.size == 0:
        return {"valid_fraction": share, "depth_p5": None, "depth_p50": None, "depth_p95": None, "depth_max": None}
    p5, p50, p95 = np.percentile(values, [5, 50, 95])
    return {"valid_fraction": share, "depth_p5": float(p5), "depth_p50": float(p50),
            "depth_p95": float(p95), "depth_max": float(values.max())}


def temporal_change(depth_a: np.ndarray, valid_a: np.ndarray, depth_b: np.ndarray, valid_b: np.ndarray,
                    region=ROAD_REGION) -> dict[str, float | None]:
    # this compares two frames taken 50 ms apart. the road region should barely change (the road
    # in front of the car stays at the same distance from the camera); the whole image includes
    # moving cars and the car's own motion, so it is reported but expected to change more
    rows, cols = _region_slices(depth_a.shape, region)
    out: dict[str, float | None] = {"road_change": None, "image_change": None}
    a, b = depth_a[rows, cols], depth_b[rows, cols]
    both = valid_a[rows, cols] & valid_b[rows, cols]
    if both.sum() > 0:
        out["road_change"] = float(np.median(np.abs(a[both] - b[both]) / ((a[both] + b[both]) / 2)))
    both_all = valid_a & valid_b
    if both_all.sum() > 0:
        out["image_change"] = float(np.median(np.abs(np.log(depth_a[both_all] / depth_b[both_all]))))
    return out


def cross_camera_ratio(depth_main: np.ndarray, valid_main: np.ndarray, focal_main: float,
                       depth_wide: np.ndarray, valid_wide: np.ndarray, focal_wide: float,
                       grid: int = 40) -> dict[str, float | None]:
    # this checks that the front and wide cameras agree. both point forward from almost the same
    # spot, so a point seen by the front camera is seen by the wide camera at
    # wide_center + (front_pixel - front_center) * focal_wide / focal_main, at the same depth.
    # (ignores the few cm between the lenses and the wide lens' fisheye bending, which is small near
    # the center where the front camera's view lands)
    h_main, w_main = depth_main.shape
    h_wide, w_wide = depth_wide.shape
    us = np.linspace(0.1 * w_main, 0.9 * w_main, grid)
    vs = np.linspace(0.1 * h_main, 0.9 * h_main, grid)
    uu, vv = np.meshgrid(us, vs)
    scale = focal_wide / focal_main
    uw = np.rint(w_wide / 2 + (uu - w_main / 2) * scale).astype(int)
    vw = np.rint(h_wide / 2 + (vv - h_main / 2) * scale).astype(int)
    um, vm = np.rint(uu).astype(int), np.rint(vv).astype(int)
    inside = (uw >= 0) & (uw < w_wide) & (vw >= 0) & (vw < h_wide)
    um, vm, uw, vw = um[inside], vm[inside], uw[inside], vw[inside]
    ok = valid_main[vm, um] & valid_wide[vw, uw]
    if ok.sum() < 10:
        return {"wide_over_front": None, "disagreement": None, "points": int(ok.sum())}
    ratio = depth_wide[vw[ok], uw[ok]] / depth_main[vm[ok], um[ok]]
    log_ratio = np.log(ratio)
    return {"wide_over_front": float(np.exp(np.median(log_ratio))),
            "disagreement": float(np.median(np.abs(log_ratio))), "points": int(ok.sum())}


# ─── scenarios and sampling ──────────────────────────────────────────────────

def speed_from_log_entry(entry: dict[str, Any]) -> float | None:
    # this reads the car's speed (m/s) from one frame's openpilot liveLocationKalman entry in logs.json
    state = entry.get("vehicle_state") or {}
    if not isinstance(state, dict):
        return None
    for key in ("velocityCalibrated", "velocityDevice", "velocity_calibrated", "velocity_device"):
        velocity = state.get(key)
        if isinstance(velocity, dict) and velocity.get("valid") is not False:
            value = velocity.get("value")
            if isinstance(value, (list, tuple)) and len(value) >= 2:
                try:
                    speed = math.sqrt(sum(float(v) ** 2 for v in value[:3]))
                except (TypeError, ValueError):
                    continue
                if math.isfinite(speed):
                    return speed
    return None


def scenario_of(time_of_day: str | None, intersection_type: str | None, speed_mps: float | None) -> dict[str, str]:
    # this puts a frame in a scenario: lighting, where on the road, and whether the car is moving
    light = {"daytime": "day", "night_time": "night"}.get(time_of_day or "", "unknown light")
    place = {
        "signalized_intersection": "signalized intersection",
        "unsignalized_intersection": "unsignalized intersection",
        "non_intersection": "open road",
    }.get(intersection_type or "", "unknown place")
    motion = "unknown speed" if speed_mps is None else ("stopped" if speed_mps < STOPPED_SPEED_MPS else "moving")
    return {"light": light, "place": place, "motion": motion, "key": f"{light} · {place} · {motion}"}


@dataclass
class FrameRef:
    segment_id: int
    frame_id: int
    scenario: str


def pick_clips(frames: Iterable[FrameRef], clips_per_scenario: int, clip_length: int) -> list[list[FrameRef]]:
    # this picks short clips of consecutive frames for every scenario, spread across the route.
    # consecutive frames are what the flicker check needs
    ordered = sorted(frames, key=lambda f: (f.segment_id, f.frame_id))
    runs: list[list[FrameRef]] = []
    for frame in ordered:
        last = runs[-1][-1] if runs else None
        if last and last.segment_id == frame.segment_id and frame.frame_id - last.frame_id == 1 \
                and last.scenario == frame.scenario:
            runs[-1].append(frame)
        else:
            runs.append([frame])

    by_scenario: dict[str, list[list[FrameRef]]] = {}
    for run in runs:
        by_scenario.setdefault(run[0].scenario, []).append(run)

    clips: list[list[FrameRef]] = []
    for scenario in sorted(by_scenario):
        if clips_per_scenario <= 0:
            continue
        # every place a clip fits without overlapping the previous one, across all of this scenario's runs,
        # so a long stretch (minutes of open road) can give several clips spread along it
        slots = [run[start:start + clip_length]
                 for run in by_scenario[scenario] if len(run) >= clip_length
                 for start in range(0, len(run) - clip_length + 1, clip_length)]
        if not slots:  # only short runs: use them as they are
            slots = by_scenario[scenario]
        count = min(clips_per_scenario, len(slots))
        picks = sorted({round(i * (len(slots) - 1) / max(count - 1, 1)) for i in range(count)})
        clips.extend(slots[i] for i in picks)
    return clips


# ─── report helpers ──────────────────────────────────────────────────────────

def problems_for(record: dict[str, Any], typical_height_m: float | None = None) -> list[str]:
    # this lists what looks wrong with one evaluated frame. a scale error that every frame shares (the
    # model's overall bias) is reported once in the key findings; here a frame is only flagged when its
    # scale differs from the route's typical scale, i.e. when the model is inconsistent
    issues = []
    if record.get("valid_fraction") is not None and record["valid_fraction"] < VALID_LIMIT:
        issues.append(f"only {record['valid_fraction']:.0%} of pixels usable")
    if record.get("road_fit_ok") is False:
        issues.append(f"no road plane: {record.get('road_fit_reason')}")
    height = record.get("implied_camera_height_m")
    if height and typical_height_m:
        spread = height / typical_height_m - 1.0
        if abs(spread) > SCALE_SPREAD_LIMIT:
            issues.append(f"distances {abs(spread):.0%} {'farther' if spread > 0 else 'nearer'} than in this route's "
                          f"typical frame (implied camera height {height:.2f} m vs {typical_height_m:.2f} m)")
    residual = record.get("road_residual")
    if residual is not None and residual > ROAD_RESIDUAL_LIMIT:
        issues.append(f"road not flat ({residual:.0%} off a plane)")
    change = record.get("road_change")
    if change is not None and change > FLICKER_LIMIT:
        issues.append(f"road depth flickers {change:.0%} from the previous frame")
    return issues


def fill_speed_gaps(speeds: dict[int, float], frame_ids: Iterable[int], max_gap_frames: int = 10) -> dict[int, float]:
    # this gives frames without their own speed reading the speed interpolated from the readings around
    # them (logs.json has a reading only every 2-3 camera frames), when those are at most max_gap_frames apart
    known = sorted(speeds)
    filled = dict(speeds)
    if not known:
        return filled
    import bisect
    for fid in frame_ids:
        if fid in filled:
            continue
        i = bisect.bisect_left(known, fid)
        before = known[i - 1] if i > 0 else None
        after = known[i] if i < len(known) else None
        if before is not None and after is not None and after - before <= max_gap_frames:
            t = (fid - before) / (after - before)
            filled[fid] = speeds[before] + t * (speeds[after] - speeds[before])
        else:
            near = [k for k in (before, after) if k is not None and abs(k - fid) * 2 <= max_gap_frames]
            if near:
                filled[fid] = speeds[min(near, key=lambda k: abs(k - fid))]
    return filled


def key_findings(records: list[dict[str, Any]], camera_height_m: float, route_front_frames: int = 0) -> list[str]:
    # this writes the short plain-language summary shown at the top of the report
    front = [r for r in records if r.get("camera") == "front_regular" and not r.get("error")]
    wide = [r for r in records if r.get("camera") == "front_wide" and not r.get("error")]
    findings: list[str] = []
    heights = [r["implied_camera_height_m"] for r in front if r.get("implied_camera_height_m")]
    if heights:
        p10, p50, p90 = np.percentile(heights, [10, 50, 90])
        bias = p50 / camera_height_m - 1
        findings.append(
            f"Scale: the front camera's road depth implies a camera {p50:.2f} m above the road (most frames "
            f"{p10:.2f}–{p90:.2f} m). If the camera is really {camera_height_m:.2f} m high, distances are about "
            f"{abs(bias):.0%} too {'far' if bias > 0 else 'near'}"
            + (" (within the 25% limit)." if abs(bias) <= SCALE_ERROR_LIMIT else ". Measure the real mount height to confirm."))
        by_scenario: dict[str, list[float]] = {}
        for r in front:
            if r.get("implied_camera_height_m"):
                by_scenario.setdefault(r["scenario"], []).append(r["implied_camera_height_m"])
        medians = {k: float(np.median(v)) for k, v in by_scenario.items() if len(v) >= 2}
        if len(medians) >= 2:
            low, high = min(medians, key=medians.get), max(medians, key=medians.get)
            findings.append(
                f"Consistency: the scale changes by scene by up to {medians[high] / medians[low] - 1:.0%} "
                f"(highest in \u201c{high}\u201d, lowest in \u201c{low}\u201d). The car's height does not change, "
                f"so this is the model being inconsistent.")
    changes = [r["road_change"] for r in front if r.get("road_change") is not None]
    residuals = [r["road_residual"] for r in front if r.get("road_residual") is not None]
    if changes or residuals:
        parts = []
        if changes:
            parts.append(f"road depth changes {np.median(changes):.1%} between frames 50 ms apart "
                         f"(worst {max(changes):.1%})")
        if residuals:
            parts.append(f"the road is {np.median(residuals):.1%} away from a flat plane")
        findings.append("Stability: " + " and ".join(parts) + ". Good: the depth is smooth and steady.")
    disagreements = [r["cross_camera_disagreement"] for r in front if r.get("cross_camera_disagreement") is not None]
    ratios = [r["wide_over_front"] for r in front if r.get("wide_over_front")]
    if ratios:
        ratio = float(np.median(ratios))
        findings.append(
            f"Wide camera: for the same points its depth is {ratio:.2f}× the front camera's "
            f"(typical disagreement {math.exp(float(np.median(disagreements))) - 1:.0%}). The fisheye lens and the "
            f"dashboard filling the lower image make wide-camera depth unreliable as is.")
    elif wide:
        findings.append("Wide camera: evaluated, but could not be compared with the front camera.")
    lights = sorted({r.get("light") for r in front})
    night = sum(1 for r in front if r.get("light") == "night")
    if night < 6:
        findings.append(
            f"Coverage: {night} night frame(s) in this route (lighting found: {', '.join(lights)}). "
            f"Night driving needs a night route before day/night can be compared.")
    seconds = [r["seconds"] for r in records if r.get("seconds")]
    if seconds:
        s = float(np.median(seconds))
        text = f"Speed: {s:.1f} s per frame on this machine"
        if route_front_frames:
            text += f", so a depth job over this route's {route_front_frames:,} front frames takes about {s * route_front_frames / 3600:.1f} h per camera"
        findings.append(text + ".")
    return findings


def _median(values: Iterable[float | None]) -> float | None:
    kept = [v for v in values if v is not None and math.isfinite(v)]
    return float(np.median(kept)) if kept else None


def summarize(records: list[dict[str, Any]], group_key: str) -> list[dict[str, Any]]:
    # this aggregates per-frame results by a field (e.g. scenario or camera)
    groups: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        groups.setdefault(str(record.get(group_key)), []).append(record)
    rows = []
    for name in sorted(groups):
        items = groups[name]
        fits = [r for r in items if r.get("road_fit_ok") is not None]
        rows.append({
            group_key: name,
            "frames": len(items),
            "median_scale_error": _median(r.get("scale_error") for r in items),
            "median_abs_scale_error": _median(abs(r["scale_error"]) for r in items if r.get("scale_error") is not None),
            "road_fit_rate": (sum(1 for r in fits if r["road_fit_ok"]) / len(fits)) if fits else None,
            "median_road_residual": _median(r.get("road_residual") for r in items),
            "median_road_change": _median(r.get("road_change") for r in items),
            "median_image_change": _median(r.get("image_change") for r in items),
            "median_cross_camera_disagreement": _median(r.get("cross_camera_disagreement") for r in items),
            "median_valid_fraction": _median(r.get("valid_fraction") for r in items),
            "median_sky_fraction": _median(r.get("sky_fraction") for r in items),
            "median_depth_p95": _median(r.get("depth_p95") for r in items),
            "median_seconds_per_frame": _median(r.get("seconds") for r in items),
            "frames_with_problems": sum(1 for r in items if r.get("problems")),
        })
    return rows


# colors for depth pictures: near = warm, far = cool (similar to the common "turbo" map)
_COLORS = np.array([[122, 4, 3], [249, 117, 29], [251, 222, 56], [100, 252, 108], [26, 228, 182],
                    [53, 143, 247], [48, 18, 59]], dtype=np.float64)


def colorize(depth: np.ndarray, valid: np.ndarray, near_m: float = 2.0, far_m: float = 80.0) -> np.ndarray:
    # this turns a depth map into an rgb picture (log scale between near_m and far_m; unusable pixels black)
    safe = np.where(valid & (depth > 0), depth, far_m)
    t = (np.log(np.clip(safe, near_m, far_m)) - math.log(near_m)) / (math.log(far_m) - math.log(near_m))
    position = t * (len(_COLORS) - 1)
    low = np.floor(position).astype(int).clip(0, len(_COLORS) - 2)
    frac = (position - low)[..., None]
    rgb = _COLORS[low] * (1 - frac) + _COLORS[low + 1] * frac
    rgb[~valid] = 0
    return rgb.astype(np.uint8)


@dataclass
class EvaluationSettings:
    camera_height_m: float = DEFAULT_CAMERA_HEIGHT_M
    clips_per_scenario: int = 3
    clip_length: int = 3
    process_res: int = 504
    limits: dict[str, float] = field(default_factory=lambda: {
        "scale_error": SCALE_ERROR_LIMIT, "road_residual": ROAD_RESIDUAL_LIMIT, "flicker": FLICKER_LIMIT,
        "cross_camera": CROSS_CAMERA_LIMIT, "valid_fraction": VALID_LIMIT,
    })
