# tests the depth accuracy checks on synthetic depth maps where the right answer is known
import math

import numpy as np
import pytest

from utilities.depth_evaluation import (
    FrameRef,
    colorize,
    cross_camera_ratio,
    focal_for,
    frame_stats,
    pick_clips,
    problems_for,
    road_plane_fit,
    scale_error,
    scenario_of,
    speed_from_log_entry,
    summarize,
    temporal_change,
)

W, H = 1928, 1208
FOCAL = 2648.0
CAMERA_HEIGHT = 1.22
HORIZON = 590.0


def flat_road(scale=1.0, height=CAMERA_HEIGHT, horizon=HORIZON, far=120.0):
    # depth of a flat road seen by a level pinhole camera; above the horizon everything is "far"
    rows = np.arange(H, dtype=np.float64)[:, None]
    below = rows > horizon + 1
    depth = np.where(below, FOCAL * height / np.maximum(rows - horizon, 1e-6), far)
    depth = np.minimum(depth, far) * scale
    return np.broadcast_to(depth, (H, W)).astype(np.float32).copy(), np.ones((H, W), dtype=bool)


def test_perfect_road_gives_the_real_camera_height():
    depth, valid = flat_road()
    fit = road_plane_fit(depth, valid, FOCAL)
    assert fit.ok
    assert fit.camera_height_m == pytest.approx(CAMERA_HEIGHT, rel=1e-3)
    assert fit.horizon_row == pytest.approx(HORIZON, abs=0.5)
    assert fit.residual < 1e-3 and fit.inlier_fraction == 1.0
    assert scale_error(fit, CAMERA_HEIGHT) == pytest.approx(0.0, abs=1e-3)


def test_depth_that_is_too_far_shows_as_a_positive_scale_error():
    depth, valid = flat_road(scale=1.3)
    fit = road_plane_fit(depth, valid, FOCAL)
    assert scale_error(fit, CAMERA_HEIGHT) == pytest.approx(0.30, abs=0.005)
    assert fit.residual < 1e-3  # still a perfect plane, just the wrong size


def test_a_car_in_part_of_the_road_region_does_not_break_the_fit():
    depth, valid = flat_road()
    depth[760:820, 600:1400] = 9.0  # a car ahead covers about 20% of the road rows
    fit = road_plane_fit(depth, valid, FOCAL)
    assert fit.ok
    assert fit.camera_height_m == pytest.approx(CAMERA_HEIGHT, rel=0.03)
    assert 0.6 < fit.inlier_fraction < 0.9


def test_no_road_plane_is_reported_not_guessed():
    wall = np.full((H, W), 6.0, dtype=np.float32)  # e.g. a truck filling the view
    fit = road_plane_fit(wall, np.ones((H, W), dtype=bool), FOCAL)
    assert not fit.ok and "no visible road plane" in fit.reason
    assert scale_error(fit, CAMERA_HEIGHT) is None
    few = road_plane_fit(wall, np.zeros((H, W), dtype=bool), FOCAL)
    assert not few.ok and "not enough" in few.reason


def test_temporal_change_is_zero_for_identical_frames_and_measures_flicker():
    depth, valid = flat_road()
    assert temporal_change(depth, valid, depth, valid)["road_change"] == pytest.approx(0.0)
    flicker = temporal_change(depth, valid, depth * 1.1, valid)
    assert flicker["road_change"] == pytest.approx(0.1 / 1.05, rel=1e-3)
    assert flicker["image_change"] == pytest.approx(math.log(1.1), rel=1e-3)


def test_cross_camera_agreement_maps_front_pixels_into_the_wide_image():
    wide_focal = 567.0
    us = np.arange(W, dtype=np.float64)
    front = np.broadcast_to(10.0 + us / 50.0, (H, W)).astype(np.float32)  # depth changes left to right
    # the wide camera sees front pixel u at wide pixel W/2 + (u - W/2) * wide_focal / FOCAL
    front_u = W / 2 + (us - W / 2) * FOCAL / wide_focal
    wide = np.broadcast_to(10.0 + front_u / 50.0, (H, W)).astype(np.float32)
    ok = np.ones((H, W), dtype=bool)
    agree = cross_camera_ratio(front, ok, FOCAL, wide, ok, wide_focal)
    assert agree["wide_over_front"] == pytest.approx(1.0, abs=0.01)
    assert agree["disagreement"] < 0.01
    off = cross_camera_ratio(front, ok, FOCAL, wide * 1.5, ok, wide_focal)
    assert off["wide_over_front"] == pytest.approx(1.5, rel=0.01)


def test_frame_stats_and_colorize():
    depth, valid = flat_road()
    valid[:100] = False
    stats = frame_stats(depth, valid)
    assert stats["valid_fraction"] == pytest.approx(1 - 100 / H)
    assert stats["depth_p5"] < stats["depth_p50"] <= stats["depth_p95"] <= stats["depth_max"]
    picture = colorize(depth, valid)
    assert picture.shape == (H, W, 3) and picture.dtype == np.uint8
    assert picture[:100].max() == 0  # unusable pixels are black
    assert frame_stats(depth, np.zeros_like(valid))["depth_p50"] is None


def test_speed_and_scenarios():
    entry = {"vehicle_state": {"velocityCalibrated": {"value": [3.0, 4.0, 0.0], "valid": True}}}
    assert speed_from_log_entry(entry) == pytest.approx(5.0)
    assert speed_from_log_entry({"vehicle_state": {"velocityCalibrated": {"value": [1, 1, 1], "valid": False}}}) is None
    assert speed_from_log_entry({}) is None
    s = scenario_of("night_time", "signalized_intersection", 0.2)
    assert s == {"light": "night", "place": "signalized intersection", "motion": "stopped",
                 "key": "night · signalized intersection · stopped"}
    assert scenario_of(None, None, None)["key"] == "unknown light · unknown place · unknown speed"
    assert focal_for("front_regular", 1928, 1208) == 2648.0 and focal_for("front_regular", 640, 480) is None


def test_pick_clips_spreads_consecutive_frames_over_each_scenario():
    frames = [FrameRef(0, i, "day · open road · moving") for i in range(0, 100)]
    frames += [FrameRef(1, i, "day · signalized intersection · stopped") for i in range(200, 210)]
    frames += [FrameRef(1, i, "day · open road · moving") for i in range(300, 340)]
    clips = pick_clips(frames, clips_per_scenario=3, clip_length=3)
    by_scenario = {}
    for clip in clips:
        assert len(clip) == 3
        assert all(b.frame_id - a.frame_id == 1 and a.segment_id == b.segment_id for a, b in zip(clip, clip[1:]))
        assert len({f.scenario for f in clip}) == 1
        by_scenario.setdefault(clip[0].scenario, []).append(clip)
    open_road = by_scenario["day · open road · moving"]
    assert len(open_road) == 3
    # spread over both stretches of open road, from the start of the first to the end of the last
    assert open_road[0][0] == FrameRef(0, 0, "day · open road · moving")
    assert open_road[-1][-1].segment_id == 1 and open_road[-1][-1].frame_id >= 336
    assert len(by_scenario["day · signalized intersection · stopped"]) == 3  # 10 frames hold 3 clips of 3
    # a scenario with only short runs still gets a (shorter) clip
    short = pick_clips([FrameRef(0, 5, "night · open road · moving")], 2, 3)
    assert short == [[FrameRef(0, 5, "night · open road · moving")]]


def test_problems_and_summary():
    good = {"scenario": "a", "valid_fraction": 0.9, "road_fit_ok": True, "scale_error": 0.05,
            "road_residual": 0.03, "road_change": 0.01, "cross_camera_disagreement": 0.05}
    bad = {"scenario": "a", "valid_fraction": 0.3, "road_fit_ok": True, "scale_error": -0.4,
           "road_residual": 0.2, "road_change": 0.2, "cross_camera_disagreement": math.log(1.6)}
    assert problems_for(good) == []
    issues = problems_for(bad)
    assert len(issues) == 5 and "40% too near" in issues[1] and "60%" in issues[-1]
    good["problems"], bad["problems"] = problems_for(good), issues
    row = summarize([good, bad], "scenario")[0]
    assert row["frames"] == 2 and row["frames_with_problems"] == 1
    assert row["median_abs_scale_error"] == pytest.approx(0.225)
    assert row["road_fit_rate"] == 1.0
