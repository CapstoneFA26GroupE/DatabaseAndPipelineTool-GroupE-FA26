# runs scripts/evaluate_depth.py end to end on a sqlite database with fake storage and a fake depth
# model (a perfect flat road, 10% too far), so the whole flow and the report are checked without
# postgres, minio or the real model
import importlib.util
import json
import sys
import types
import uuid
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from db.enums import ArtifactKind, ArtifactRole, CameraType, RouteStatus, SegmentStatus
from db.models import Artifact, Frame, FrameArtifact, Route, Segment, SegmentArtifact

ROUTE = "abc|0001-depth-eval"
SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "evaluate_depth.py"
W, H = 1928, 1208


def load_script():
    spec = importlib.util.spec_from_file_location("evaluate_depth", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeStorage:
    # serves small camera images and a logs.json; the first segment is stopped, the second moving
    def __init__(self):
        self.minio_client = self

    def fget_object(self, bucket, key, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        if key.endswith("logs.json"):
            segment = int(key.split("/")[-2])
            speed = 0.0 if segment == 0 else 12.0
            Path(path).write_text(json.dumps([
                {"frame_id": i, "vehicle_state": {"velocityCalibrated": {"value": [speed, 0, 0], "valid": True}}}
                for i in range(segment * 100, segment * 100 + 20)]))
        else:
            Image.new("RGB", (W, H), (90, 90, 90)).save(path)


@pytest.fixture
def database(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    for model in (Route, Segment, Artifact, Frame, FrameArtifact, SegmentArtifact):
        model.__table__.create(engine)
    now = datetime.now(timezone.utc)
    with Session(engine) as session:
        session.add(Route(route_id=ROUTE, status=RouteStatus.UPLOADED))
        pk = 1
        for segment in (0, 1):
            session.add(Segment(route_id=ROUTE, segment_id=segment, start_time=now, end_time=now,
                                status=SegmentStatus.UPLOADED))
            log = Artifact(artifact_id=uuid.uuid4(), bucket="b", object_key=f"logs/{segment}/logs.json", kind=ArtifactKind.JSON)
            session.add(log)
            session.add(SegmentArtifact(route_id=ROUTE, segment_id=segment, artifact_id=log.artifact_id,
                                        role=ArtifactRole.SEGMENT_LOG))
            for frame_id in range(segment * 100, segment * 100 + 20):
                for camera in (CameraType.FRONT_REGULAR, CameraType.FRONT_WIDE):
                    image = Artifact(artifact_id=uuid.uuid4(), bucket="b", object_key=f"img/{pk}.png", kind=ArtifactKind.IMAGE)
                    session.add(image)
                    session.add(Frame(frame_pk=pk, route_id=ROUTE, segment_id=segment, frame_id=frame_id, camera=camera,
                                      time_of_day="daytime",
                                      intersection_type="signalized_intersection" if segment == 0 else "non_intersection"))
                    session.add(FrameArtifact(frame_pk=pk, artifact_id=image.artifact_id, role=ArtifactRole.FRAME_IMAGE))
                    pk += 1
        session.commit()
    return engine


def install_fakes(monkeypatch, script, engine, scale=1.1):
    from utilities.depth_evaluation import DEFAULT_CAMERA_HEIGHT_M

    def estimate_depth(image, model, processor, device, process_res, calibration=None):
        # a flat road seen by a level camera, with every distance `scale` times too far
        focal = calibration.fx
        rows = np.arange(image.height, dtype=np.float64)[:, None]
        depth = np.where(rows > 600, focal * DEFAULT_CAMERA_HEIGHT_M / np.maximum(rows - 590, 1e-6), 120.0)
        depth = np.broadcast_to(np.minimum(depth, 120.0) * scale, (image.height, image.width)).astype(np.float32)
        return types.SimpleNamespace(depth=depth, valid=np.ones(depth.shape, dtype=bool), units="meters",
                                     intrinsics=None, processed_shape=(280, 448), sky_fraction=0.2)

    fake = types.ModuleType("depth_estimation")
    fake.estimate_depth = estimate_depth
    fake.load_depth_model = lambda config: ("model", "processor", "cpu")
    monkeypatch.setitem(sys.modules, "depth_estimation", fake)
    minio = types.ModuleType("services.minio_service")
    minio.MinioService = FakeStorage
    monkeypatch.setitem(sys.modules, "services.minio_service", minio)
    monkeypatch.setattr(script, "create_engine", lambda url: engine)
    monkeypatch.setattr(script, "build_database_url", lambda: "sqlite://")


def test_evaluate_route_end_to_end(database, tmp_path, monkeypatch):
    script = load_script()
    install_fakes(monkeypatch, script, database)
    out = script.run(script.parse_args([ROUTE, "--out", str(tmp_path / "out"), "--clips-per-scenario", "2"]))

    results = json.loads((out / "results.json").read_text())
    records = results["records"]
    front = [r for r in records if r["camera"] == "front_regular"]
    wide = [r for r in records if r["camera"] == "front_wide"]
    assert set(results["meta"]["scenarios_in_route"]) == {
        "day · signalized intersection · stopped", "day · open road · moving"}
    assert len(front) == 12 and len(wide) == 4  # 2 scenarios x 2 clips x 3 frames, one wide frame per clip
    for record in front:
        assert record["scale_error"] == pytest.approx(0.10, abs=0.01)  # the fake model is 10% too far
        assert record["road_fit_ok"] and record["road_residual"] < 0.01
    for record in wide:  # the wide camera sees the dashboard below the windshield, so no road check
        assert record.get("scale_error") is None and "dashboard" in record["road_fit_reason"]
    with_flicker = [r for r in front if r.get("road_change") is not None]
    assert len(with_flicker) == 8 and all(r["road_change"] == pytest.approx(0) for r in with_flicker)
    assert all(r.get("problems") == [] for r in records)
    by_scenario = {row["scenario"]: row for row in results["summaries"]["by_scenario"]}
    assert by_scenario["day · open road · moving"]["frames"] == 6

    page = (out / "report.html").read_text()
    assert "Depth accuracy evaluation" in page and "data:image/jpeg;base64," in page
    assert "| day · open road · moving | 6 | +10% |" in (out / "report.md").read_text()
    assert len((out / "frames.csv").read_text().splitlines()) == len(records) + 1


def test_bad_depth_is_flagged_and_listed(database, tmp_path, monkeypatch):
    script = load_script()
    install_fakes(monkeypatch, script, database, scale=1.6)
    out = script.run(script.parse_args([ROUTE, "--out", str(tmp_path / "out"), "--no-wide", "--max-frames", "6"]))
    records = json.loads((out / "results.json").read_text())["records"]
    assert len(records) == 6 and all(r["camera"] == "front_regular" for r in records)
    # every frame is 60% too far: that is one route-wide finding, not six problem frames
    assert all(r["problems"] == [] for r in records)
    findings = json.loads((out / "results.json").read_text())["meta"]["key_findings"]
    assert any("about 60% too far" in f for f in findings)
    page = (out / "report.html").read_text()
    assert "Key findings" in page and "about 60% too far" in page and "Problem frames (0)" in page


def test_listing_routes_when_no_route_is_given(database, monkeypatch, capsys):
    script = load_script()
    install_fakes(monkeypatch, script, database)
    assert script.run(script.parse_args([])) is None
    assert ROUTE in capsys.readouterr().out
