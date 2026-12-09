# evaluates depth anything 3 on uploaded mila footage (CS4273_S4_Ticket 2)
#
# it picks short clips of frames from every scenario in a route (day/night, intersection/open road,
# stopped/moving), runs the depth model on them, checks the results (see
# shared/utilities/depth_evaluation.py for how each check works) and writes a report:
#   report.html   summary tables plus pictures of the worst and best frames
#   report.md     the same tables as markdown, for the docs / pull request
#   frames.csv    one row per evaluated frame
#   results.json  everything, for later comparison (e.g. after improvements in ticket 10)
#
# run it with docker (needs postgres and minio running and the route uploaded):
#   docker compose --profile tools run --rm depth_eval                      lists uploaded routes
#   docker compose --profile tools run --rm depth_eval "<route id>"         evaluates one route
#   docker compose --profile tools run --rm depth_eval "<route id>" --max-frames 30 --no-wide
# results land in ./depth_eval_output/<route>_<time>/ on your computer
#
# with --worker it runs as depth_eval_worker instead: it waits for evaluations queued from the route page
# (Evaluate depth in the dashboard), runs each one in its own process (so the model's memory is freed
# afterwards), stores the summary on the route and uploads the full report to minio (CS4273_S4_Ticket 10)
from __future__ import annotations

import argparse
import base64
import csv
import html
import io
import json
import logging
import math
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "shared"))

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402
from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from db.enums import ArtifactRole, CameraType, RouteStatus  # noqa: E402
from db.models import Artifact, Frame, FrameArtifact, Route, SegmentArtifact  # noqa: E402
from db.url import build_database_url  # noqa: E402
from utilities.depth_evaluation import (  # noqa: E402
    DEFAULT_CAMERA_HEIGHT_M,
    EvaluationSettings,
    FrameRef,
    colorize,
    cross_camera_ratio,
    fill_speed_gaps,
    focal_for,
    frame_stats,
    key_findings,
    pick_clips,
    problems_for,
    road_plane_fit,
    scale_error,
    scenario_of,
    speed_from_log_entry,
    summarize,
    temporal_change,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("evaluate_depth")
FRONT, WIDE = CameraType.FRONT_REGULAR.value, CameraType.FRONT_WIDE.value


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Evaluate Depth Anything 3 on an uploaded MiLa route.")
    parser.add_argument("route_id", nargs="?", help="route to evaluate (leave out to list uploaded routes)")
    parser.add_argument("--clips-per-scenario", type=int, default=3, help="clips picked from each scenario (default 3)")
    parser.add_argument("--clip-length", type=int, default=3, help="consecutive frames per clip (default 3)")
    parser.add_argument("--max-frames", type=int, default=60, help="most front-camera frames to run (default 60)")
    parser.add_argument("--no-wide", action="store_true", help="skip the wide camera comparison")
    parser.add_argument("--camera-height", type=float, default=DEFAULT_CAMERA_HEIGHT_M,
                        help=f"height of the camera above the road in meters (default {DEFAULT_CAMERA_HEIGHT_M})")
    parser.add_argument("--focal-front", type=float, help="front camera focal length in pixels (default: comma 3/3x value)")
    parser.add_argument("--focal-wide", type=float, help="wide camera focal length in pixels (default: comma 3/3x value)")
    parser.add_argument("--process-res", type=int, default=504, help="model input resolution (default 504, as the depth job)")
    parser.add_argument("--device", choices=["auto", "cpu", "cuda"], default="auto")
    parser.add_argument("--examples", type=int, default=8, help="problem frames shown with pictures (default 8)")
    parser.add_argument("--out", default="/app/depth_eval_output", help="folder for the report")
    parser.add_argument("--worker", action="store_true", help="run as depth_eval_worker: evaluate routes queued from the dashboard")
    return parser.parse_args(argv)


# ─── data from the pipeline ──────────────────────────────────────────────────

def list_routes(session: Session) -> None:
    routes = session.scalars(select(Route).where(Route.status == RouteStatus.UPLOADED)).all()
    if not routes:
        print("No uploaded routes yet. Upload a route in MiLa first.")
        return
    print("Uploaded routes (pass one as the first argument):")
    for route in routes:
        print(f'  "{route.route_id}"')


def load_frames(session: Session, route_id: str, cameras: list[str]) -> dict[str, dict[tuple[int, int], dict]]:
    # this returns every frame of the route per camera with its labels and where its image is stored
    rows = session.execute(
        select(Frame, Artifact)
        .join(FrameArtifact, FrameArtifact.frame_pk == Frame.frame_pk)
        .join(Artifact, Artifact.artifact_id == FrameArtifact.artifact_id)
        .where(Frame.route_id == route_id, FrameArtifact.role == ArtifactRole.FRAME_IMAGE,
               Frame.camera.in_([CameraType(c) for c in cameras]))
    ).all()
    frames: dict[str, dict[tuple[int, int], dict]] = {c: {} for c in cameras}
    for frame, artifact in rows:
        frames[CameraType(frame.camera).value][(frame.segment_id, frame.frame_id)] = {
            "segment_id": frame.segment_id, "frame_id": frame.frame_id,
            "time_of_day": getattr(frame, "time_of_day", None),
            "intersection_type": getattr(frame, "intersection_type", None),
            "bucket": artifact.bucket, "object_key": artifact.object_key,
        }
    return frames


def load_speeds(session: Session, storage, route_id: str, segment_ids: set[int], work: Path) -> dict[tuple[int, int], float]:
    # this reads the car's speed for every frame from each segment's logs.json
    speeds: dict[tuple[int, int], float] = {}
    rows = session.execute(
        select(SegmentArtifact.segment_id, Artifact)
        .join(Artifact, Artifact.artifact_id == SegmentArtifact.artifact_id)
        .where(SegmentArtifact.route_id == route_id, SegmentArtifact.role == ArtifactRole.SEGMENT_LOG)
    ).all()
    for segment_id, artifact in rows:
        if segment_id not in segment_ids:
            continue
        path = work / f"logs_{segment_id}.json"
        try:
            storage.minio_client.fget_object(artifact.bucket, artifact.object_key, str(path))
            entries = json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:  # a missing log only means "unknown speed" for that segment
            logger.warning("Could not read logs.json for segment %s: %s", segment_id, e)
            continue
        finally:
            path.unlink(missing_ok=True)
        for entry in entries if isinstance(entries, list) else []:
            if isinstance(entry, dict) and isinstance(entry.get("frame_id"), int):
                speed = speed_from_log_entry(entry)
                if speed is not None:
                    speeds[(segment_id, entry["frame_id"])] = speed
    return speeds


def limit_clips(clips: list[list[FrameRef]], max_frames: int) -> list[list[FrameRef]]:
    # this keeps the run short by taking clips scenario by scenario in turn until the frame budget is used
    by_scenario: dict[str, list[list[FrameRef]]] = {}
    for clip in clips:
        by_scenario.setdefault(clip[0].scenario, []).append(clip)
    chosen, used, round_index = [], 0, 0
    while used < max_frames and any(round_index < len(v) for v in by_scenario.values()):
        for scenario in sorted(by_scenario):
            group = by_scenario[scenario]
            if round_index < len(group) and used + len(group[round_index]) <= max_frames:
                chosen.append(group[round_index])
                used += len(group[round_index])
        round_index += 1
    return chosen


# ─── evaluation ──────────────────────────────────────────────────────────────

def thumbnail(image: Image.Image, depth: np.ndarray, valid: np.ndarray, width: int = 520) -> str:
    # this makes one jpeg with the camera image on the left and the depth picture on the right
    height = round(image.height * width / image.width)
    left = image.resize((width, height))
    right = Image.fromarray(colorize(depth, valid)).resize((width, height))
    pair = Image.new("RGB", (width * 2 + 6, height), "white")
    pair.paste(left, (0, 0))
    pair.paste(right, (width + 6, 0))
    buffer = io.BytesIO()
    pair.save(buffer, format="JPEG", quality=80)
    return base64.b64encode(buffer.getvalue()).decode()


def run(args: argparse.Namespace) -> Path | None:
    from depth_config import CameraCalibration, DepthConfig
    from depth_estimation import estimate_depth, load_depth_model
    from services.minio_service import MinioService

    engine = create_engine(build_database_url())
    storage = MinioService()
    cameras = [FRONT] if args.no_wide else [FRONT, WIDE]

    with Session(engine) as session, tempfile.TemporaryDirectory(prefix="depth_eval_") as tmp:
        work = Path(tmp)
        if not args.route_id:
            list_routes(session)
            return None
        route = session.get(Route, args.route_id)
        if route is None:
            sys.exit(f'Route "{args.route_id}" was not found. Run without a route id to list uploaded routes.')
        frames = load_frames(session, args.route_id, cameras)
        if not frames[FRONT]:
            sys.exit("This route has no front camera frames yet. Wait for the upload to finish.")
        speeds = load_speeds(session, storage, args.route_id, {k[0] for k in frames[FRONT]}, work)
        # logs.json only has a speed every 2-3 frames, so frames in between borrow it from their neighbours
        for segment_id in {k[0] for k in frames[FRONT]}:
            ids = [k[1] for k in frames[FRONT] if k[0] == segment_id]
            known = {fid: v for (seg, fid), v in speeds.items() if seg == segment_id}
            for fid, value in fill_speed_gaps(known, ids).items():
                speeds[(segment_id, fid)] = value
        logger.info("Route %s: %d front frames, %d wide frames, speed known for %d frames",
                    args.route_id, len(frames[FRONT]), len(frames.get(WIDE, {})), len(speeds))

        scenario_by_key = {}
        refs = []
        for key, info in frames[FRONT].items():
            scenario = scenario_of(info["time_of_day"], info["intersection_type"], speeds.get(key))
            scenario_by_key[key] = scenario
            refs.append(FrameRef(key[0], key[1], scenario["key"]))
        available = sorted({r.scenario for r in refs})
        clips = limit_clips(pick_clips(refs, args.clips_per_scenario, args.clip_length), args.max_frames)
        total = sum(len(c) for c in clips)
        logger.info("Scenarios in this route: %s", "; ".join(available))
        logger.info("Evaluating %d clips (%d front frames%s)", len(clips), total,
                    "" if args.no_wide else " plus one wide frame per clip")

        config = DepthConfig(device=args.device, process_res=args.process_res)
        model, processor, device = load_depth_model(config)
        logger.info("Model loaded on %s", device)

        def infer(camera: str, key: tuple[int, int]):
            info = frames[camera][key]
            path = work / f"{camera}_{key[0]}_{key[1]}.png"
            storage.minio_client.fget_object(info["bucket"], info["object_key"], str(path))
            with Image.open(path) as source:
                image = source.convert("RGB")
            path.unlink(missing_ok=True)
            override = args.focal_front if camera == FRONT else args.focal_wide
            focal = override or focal_for(camera, image.width, image.height)
            calibration = CameraCalibration(width=image.width, height=image.height, fx=focal, fy=focal) if focal else None
            started = time.perf_counter()
            result = estimate_depth(image, model, processor, device, args.process_res, calibration)
            return image, result, focal, time.perf_counter() - started

        records: list[dict] = []
        pictures: dict[int, str] = {}
        done = 0
        for clip_number, clip in enumerate(clips, 1):
            previous = None
            middle = clip[len(clip) // 2]
            for ref in clip:
                key = (ref.segment_id, ref.frame_id)
                done += 1
                try:
                    image, result, focal, seconds = infer(FRONT, key)
                except Exception as e:
                    logger.exception("Depth failed for segment %s frame %s", *key)
                    records.append({"id": len(records), "camera": FRONT, "segment_id": key[0], "frame_id": key[1],
                                    "scenario": ref.scenario, "clip": clip_number, "error": str(e),
                                    "problems": [f"model failed: {e}"]})
                    previous = None
                    continue
                record = build_record(FRONT, key, ref.scenario, scenario_by_key[key], clip_number,
                                      result, focal, seconds, speeds.get(key), args.camera_height)
                if previous is not None:
                    record.update(temporal_change(previous.depth, previous.valid, result.depth, result.valid))

                # this block runs the wide camera on the clip's middle frame and compares the two cameras
                wide_record = wide_picture = None
                if ref is middle and not args.no_wide and key in frames.get(WIDE, {}):
                    try:
                        wide_image, wide, wide_focal, wide_seconds = infer(WIDE, key)
                        wide_record = build_record(WIDE, key, ref.scenario, scenario_by_key[key], clip_number,
                                                   wide, wide_focal, wide_seconds, speeds.get(key), args.camera_height)
                        wide_picture = thumbnail(wide_image, wide.depth, wide.valid)
                        if focal and wide_focal:
                            agreement = cross_camera_ratio(result.depth, result.valid, focal,
                                                           wide.depth, wide.valid, wide_focal)
                            record["cross_camera_disagreement"] = agreement["disagreement"]
                            record["wide_over_front"] = agreement["wide_over_front"]
                    except Exception:
                        logger.exception("Wide camera depth failed for segment %s frame %s", *key)

                for item, picture in ((record, thumbnail(image, result.depth, result.valid)), (wide_record, wide_picture)):
                    if item is None:
                        continue
                    item["id"] = len(records)
                    item["problems"] = problems_for(item)
                    records.append(item)
                    pictures[item["id"]] = picture
                    log_record(done, total, item)
                previous = result

        # this block re-checks every frame against the route's typical scale (the shared bias goes in the key findings)
        heights = [r["implied_camera_height_m"] for r in records if r.get("implied_camera_height_m")]
        typical = float(np.median(heights)) if heights else None
        for record in records:
            if not record.get("error"):
                record["problems"] = problems_for(record, typical)

        out_dir = Path(args.out) / f"{safe_name(args.route_id)}_{datetime.now(timezone.utc):%Y%m%d_%H%M%S}"
        out_dir.mkdir(parents=True, exist_ok=True)
        settings = EvaluationSettings(camera_height_m=args.camera_height, clips_per_scenario=args.clips_per_scenario,
                                      clip_length=args.clip_length, process_res=args.process_res)
        write_reports(out_dir, args, settings, records, pictures, available, device, len(frames[FRONT]))
        logger.info("Report written to %s", out_dir)
        return out_dir


def build_record(camera, key, scenario_key, scenario, clip, result, focal, seconds, speed, camera_height):
    # this gathers every number for one evaluated frame
    record = {"camera": camera, "segment_id": key[0], "frame_id": key[1],
              "scenario": scenario_key, "light": scenario["light"], "place": scenario["place"],
              "motion": scenario["motion"], "speed_mps": speed, "clip": clip, "units": result.units,
              "focal_px": focal, "seconds": seconds, "sky_fraction": result.sky_fraction,
              "processed_size": f"{result.processed_shape[1]}x{result.processed_shape[0]}"}
    record.update(frame_stats(result.depth, result.valid))
    if camera == WIDE:
        # the wide camera is a fisheye whose lower part shows the dashboard, not the road, so the road check
        # does not apply; it is judged by how well it agrees with the front camera instead
        record["road_fit_reason"] = "not checked: the wide camera's lower image is the dashboard"
    elif result.units == "meters" and focal:
        fit = road_plane_fit(result.depth, result.valid, focal)
        record.update({"road_fit_ok": fit.ok, "road_fit_reason": fit.reason or None,
                       "implied_camera_height_m": fit.camera_height_m, "horizon_row": fit.horizon_row,
                       "road_residual": fit.residual, "road_inliers": fit.inlier_fraction,
                       "scale_error": scale_error(fit, camera_height)})
    return record


def log_record(done, total, record):
    error = record.get("scale_error")
    logger.info("[%d/%d] %s seg %s frame %s · %s · scale %s · %.1f s%s", done, total, record["camera"],
                record["segment_id"], record["frame_id"], record["scenario"],
                "n/a" if error is None else f"{error:+.0%}", record.get("seconds") or 0,
                f" · {'; '.join(record['problems'])}" if record.get("problems") else "")


def safe_name(text: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in text)


# ─── reports ─────────────────────────────────────────────────────────────────

COLUMNS = [
    ("frames", "Frames", "{:d}"),
    ("median_scale_error", "Scale error", "{:+.0%}"),
    ("median_abs_scale_error", "|Scale error|", "{:.0%}"),
    ("road_fit_rate", "Road found", "{:.0%}"),
    ("median_road_residual", "Road flatness error", "{:.1%}"),
    ("median_road_change", "Flicker (road)", "{:.1%}"),
    ("median_cross_camera_disagreement", "Front vs wide", "{:.0%}"),
    ("median_valid_fraction", "Usable pixels", "{:.0%}"),
    ("median_sky_fraction", "Sky", "{:.0%}"),
    ("median_depth_p95", "95th pct depth", "{:.0f}"),
    ("median_seconds_per_frame", "s / frame", "{:.1f}"),
    ("frames_with_problems", "Problem frames", "{:d}"),
]

METRIC_NOTES = [
    ("Scale error", "How much too far (+) or too near (−) the model's distances are, from the camera height its "
     "road depth implies versus the real mount height. 0% is perfect."),
    ("Road found", "Share of frames where the depth in front of the car looks like a road (gets nearer toward the "
     "bottom of the image). Low values mean a car or object blocks the view, or the depth is broken."),
    ("Road flatness error", "How far the road depth is from a flat plane. Small is good; big means a lumpy or tilted road surface in the depth."),
    ("Flicker (road)", "How much the road depth changes between frames 50 ms apart. The road should barely change."),
    ("Problem frames", "Frames whose depth looks wrong on its own: scale more than 15% off the route's typical frame, "
     "no road plane, a lumpy road, flicker or few usable pixels. The model's overall scale bias is in the key findings."),
    ("Front vs wide", "How far apart the front and wide cameras' depths are for the same points (exp of the median log ratio, shown as %)."),
    ("Usable pixels", "Share of pixels with a valid depth (not predicted sky, not invalid)."),
    ("95th pct depth", "Far range of the depth map in meters."),
]


def fmt(value, pattern):
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return "–"
    return pattern.format(value)


def display_row(row, key):
    cells = []
    for field_name, _, pattern in COLUMNS:
        value = row.get(field_name)
        if field_name == "median_cross_camera_disagreement" and value is not None:
            value = math.exp(value) - 1
        cells.append(fmt(value, pattern))
    return [row[key]] + cells


def write_reports(out_dir, args, settings, records, pictures, available, device, route_front_frames=0):
    front = [r for r in records if r["camera"] == FRONT]
    summaries = {
        "by_scenario": summarize(front, "scenario"),
        "by_light": summarize(front, "light"),
        "by_place": summarize(front, "place"),
        "by_motion": summarize(front, "motion"),
        "by_camera": summarize(records, "camera"),
    }
    meta = {
        "route_id": args.route_id, "created_at": datetime.now(timezone.utc).isoformat(), "device": device,
        "model": "depth-anything/DA3METRIC-LARGE", "process_res": args.process_res,
        "camera_height_m": args.camera_height, "scenarios_in_route": available,
        "frames_evaluated": len(records), "route_front_frames": route_front_frames, "settings": settings.__dict__,
    }
    findings = key_findings(records, args.camera_height, route_front_frames)
    meta["key_findings"] = findings
    (out_dir / "results.json").write_text(json.dumps({"meta": meta, "summaries": summaries, "records": records},
                                                     indent=2, default=str), encoding="utf-8")

    fields = sorted({k for r in records for k in r})
    with (out_dir / "frames.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for r in records:
            writer.writerow({k: ("; ".join(v) if isinstance(v, list) else v) for k, v in r.items()})

    titles = [("by_scenario", "scenario", "By scenario (front camera)"), ("by_light", "light", "By lighting"),
              ("by_place", "place", "By place"), ("by_motion", "motion", "By motion"),
              ("by_camera", "camera", "Front vs wide camera")]
    header = ["Group"] + [label for _, label, _ in COLUMNS]

    lines = [f"# Depth accuracy evaluation · {args.route_id}", "",
             f"Model DA3METRIC-LARGE at {args.process_res}px on {device} · camera height {args.camera_height} m · "
             f"{len(records)} frames · {meta['created_at'][:19]} UTC", "",
             f"Scenarios found in this route: {', '.join(available)}", "", "## Key findings", ""]
    lines += [f"- {f}" for f in findings] + [""]
    for name, key, title in titles:
        lines += [f"## {title}", "", "| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
        lines += ["| " + " | ".join(display_row(row, key)) + " |" for row in summaries[name]]
        lines.append("")
    lines += ["## What the columns mean", ""] + [f"- **{n}**: {d}" for n, d in METRIC_NOTES]
    problem_records = sorted((r for r in records if r.get("problems")), key=lambda r: -len(r["problems"]))
    lines += ["", f"## Problem frames ({len(problem_records)})", ""]
    lines += [f"- {r['camera']} seg {r['segment_id']} frame {r['frame_id']} ({r['scenario']}): {'; '.join(r['problems'])}"
              for r in problem_records]
    (out_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def table(name, key, title):
        head = "".join(f"<th>{html.escape(h)}</th>" for h in header)
        body = "".join("<tr>" + "".join(f"<td>{html.escape(str(c))}</td>" for c in display_row(row, key)) + "</tr>"
                       for row in summaries[name])
        return f"<h2>{html.escape(title)}</h2><div class=scroll><table><tr>{head}</tr>{body}</table></div>"

    def card(r):
        picture = pictures.get(r["id"])
        img = f'<img src="data:image/jpeg;base64,{picture}" alt="">' if picture else ""
        facts = [f"scale {r['scale_error']:+.0%}" if r.get("scale_error") is not None else None,
                 f"implied height {r['implied_camera_height_m']:.2f} m" if r.get("implied_camera_height_m") else None,
                 f"flicker {r['road_change']:.1%}" if r.get("road_change") is not None else None,
                 f"usable {r['valid_fraction']:.0%}" if r.get("valid_fraction") is not None else None,
                 f"speed {r['speed_mps']:.1f} m/s" if r.get("speed_mps") is not None else None]
        problems = "".join(f"<li>{html.escape(p)}</li>" for p in r.get("problems") or []) or "<li>no problems found</li>"
        return (f"<figure>{img}<figcaption><b>{html.escape(r['camera'])} · seg {r['segment_id']} · frame {r['frame_id']}</b>"
                f"<span>{html.escape(r['scenario'])}</span><span>{html.escape(' · '.join(f for f in facts if f))}</span>"
                f"<ul>{problems}</ul></figcaption></figure>")

    good = sorted((r for r in records if not r.get("problems") and r.get("scale_error") is not None),
                  key=lambda r: abs(r["scale_error"]))[:4]
    notes = "".join(f"<li><b>{html.escape(n)}</b>: {html.escape(d)}</li>" for n, d in METRIC_NOTES)
    page = f"""<!doctype html><html><head><meta charset="utf-8"><title>Depth evaluation</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{{font-family:system-ui,sans-serif;margin:24px;color:#1a1a1a;background:#fff;max-width:1200px}}
h1{{font-size:22px}} h2{{font-size:17px;margin-top:28px}} .meta{{color:#555}}
.scroll{{overflow-x:auto}} table{{border-collapse:collapse;font-size:13px}} th,td{{border:1px solid #ddd;padding:5px 8px;text-align:right;white-space:nowrap}}
th:first-child,td:first-child{{text-align:left}} th{{background:#f4f4f4}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(520px,1fr));gap:14px}}
figure{{margin:0;border:1px solid #ddd}} figure img{{width:100%;display:block}}
figcaption{{padding:8px;font-size:13px;display:flex;flex-direction:column;gap:3px}} figcaption ul{{margin:4px 0 0 18px;padding:0}}
.legend{{font-size:12px;color:#555}} .findings li{{margin:6px 0;line-height:1.4}}
</style></head><body>
<h1>Depth accuracy evaluation</h1>
<p class=meta>{html.escape(args.route_id)} · DA3METRIC-LARGE at {args.process_res}px on {html.escape(device)} ·
camera height {args.camera_height} m · {len(records)} frames · {meta['created_at'][:19]} UTC</p>
<p class=meta>Scenarios found in this route: {html.escape(', '.join(available))}</p>
<h2>Key findings</h2><ul class=findings>{''.join(f"<li>{html.escape(f)}</li>" for f in findings)}</ul>
{''.join(table(*t) for t in titles)}
<h2>What the columns mean</h2><ul>{notes}</ul>
<h2>Problem frames ({len(problem_records)})</h2>
<p class=legend>Left: camera image. Right: depth (red = near, yellow/green = middle, blue/purple = far, black = no depth / sky).</p>
<div class=grid>{''.join(card(r) for r in problem_records[:args.examples])}</div>
<h2>Good frames</h2><div class=grid>{''.join(card(r) for r in good)}</div>
</body></html>"""
    (out_dir / "report.html").write_text(page, encoding="utf-8")


# ─── worker mode (dashboard) ─────────────────────────────────────────────────

WORKER_POLL_SECONDS = 5


def _set_evaluation(session: Session, route_id: str, **changes) -> dict:
    # this updates the evaluation entry in a route's meta and commits
    from utilities.depth_evaluation_state import META_KEY
    route = session.get(Route, route_id)
    if route is None:
        return {}
    meta = dict(route.meta or {})
    info = {**(meta.get(META_KEY) or {}), **changes}
    meta[META_KEY] = info
    route.meta = meta
    session.commit()
    return info


def next_queued_route(session: Session) -> tuple[str, dict] | None:
    # this returns the route whose evaluation has been waiting longest, or None
    from utilities.depth_evaluation_state import META_KEY, STATUS_PENDING
    queued = []
    for route in session.scalars(select(Route)).all():
        info = (route.meta or {}).get(META_KEY) or {}
        if info.get("status") == STATUS_PENDING:
            queued.append((info.get("requested_at") or "", route.route_id, dict(info)))
    session.rollback()
    if not queued:
        return None
    _, route_id, info = min(queued)
    return route_id, info


def evaluate_queued_route(engine, storage, route_id: str, info: dict, args: argparse.Namespace) -> None:
    # this runs one queued evaluation in a child process and stores its summary and report
    from services.errors import DepthEvaluationFailedError
    from utilities.depth_evaluation_state import (
        DEFAULT_MAX_FRAMES, STATUS_DONE, STATUS_FAILED, STATUS_RUNNING, now_iso, report_object_key, summary_from_results,
    )
    from utilities.error_utilities import describe_exception

    with Session(engine) as session:
        _set_evaluation(session, route_id, status=STATUS_RUNNING, started_at=now_iso(), finished_at=None)
    out_root = Path(tempfile.mkdtemp(prefix="depth_eval_job_"))
    command = [sys.executable, str(Path(__file__).resolve()), route_id, "--out", str(out_root),
               "--max-frames", str(int(info.get("max_frames") or DEFAULT_MAX_FRAMES)),
               "--device", args.device, "--process-res", str(args.process_res),
               "--camera-height", str(args.camera_height)]
    logger.info("Evaluating depth for route %s", route_id)
    tail: list[str] = []
    try:
        # the child's log is passed through to this worker's log, and its last lines are kept for the error message
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as child:
            for line in child.stdout:
                sys.stdout.write(line)
                tail = (tail + [line.rstrip()])[-20:]
            code = child.wait()
        results_files = sorted(out_root.glob("*/results.json"))
        if code != 0 or not results_files:
            reason = next((l for l in reversed(tail) if l.strip() and not l.startswith(" ")), f"exit code {code}")
            raise DepthEvaluationFailedError(route_id, reason[-400:])
        results = json.loads(results_files[-1].read_text(encoding="utf-8"))
        report = results_files[-1].parent / "report.html"
        key = report_object_key(route_id)
        storage.minio_client.fput_object(storage.bucket_name, key, str(report), content_type="text/html; charset=utf-8")
        with Session(engine) as session:
            _set_evaluation(session, route_id, status=STATUS_DONE, finished_at=now_iso(), error=None, error_code=None,
                            report_object_key=key, **summary_from_results(results))
        logger.info("Depth evaluation for route %s finished", route_id)
    except Exception as e:
        logger.exception("Depth evaluation for route %s failed", route_id)
        from services.errors import PipelineError
        error = e if isinstance(e, PipelineError) else DepthEvaluationFailedError(route_id, f"{type(e).__name__}: {e}")
        with Session(engine) as session:
            _set_evaluation(session, route_id, status=STATUS_FAILED, finished_at=now_iso(),
                            error=describe_exception(error), error_code=getattr(error, "code", None))
    finally:
        shutil.rmtree(out_root, ignore_errors=True)


def run_worker(args: argparse.Namespace) -> None:
    # this waits for evaluations queued from the dashboard and runs them one at a time
    from services.minio_service import MinioService
    from utilities.depth_evaluation_state import META_KEY, STATUS_PENDING, STATUS_RUNNING

    engine = create_engine(build_database_url(), pool_pre_ping=True)
    storage = MinioService()
    with Session(engine) as session:
        # an evaluation that was running when the worker stopped is queued again
        for route in session.scalars(select(Route)).all():
            if ((route.meta or {}).get(META_KEY) or {}).get("status") == STATUS_RUNNING:
                logger.warning("Re-queueing interrupted depth evaluation for route %s", route.route_id)
                _set_evaluation(session, route.route_id, status=STATUS_PENDING)
    logger.info("Ready: waiting for depth evaluations queued from the dashboard")
    while True:
        with Session(engine) as session:
            queued = next_queued_route(session)
        if queued is None:
            time.sleep(WORKER_POLL_SECONDS)
            continue
        evaluate_queued_route(engine, storage, *queued, args)


if __name__ == "__main__":
    arguments = parse_args()
    if arguments.worker:
        run_worker(arguments)
    else:
        run(arguments)
