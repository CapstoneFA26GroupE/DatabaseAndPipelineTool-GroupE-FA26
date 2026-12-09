# tests the depth quality panel's backend (CS4273_S4_Ticket 10): the api that queues and reads an
# evaluation, and the worker that runs it (with a fake child process instead of the real model)
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from db.enums import RouteStatus
from db.models.route import Route
from services.errors import DepthEvaluationBusyError, DepthEvaluationNotReadyError
from utilities.depth_evaluation_state import report_object_key, summary_from_results

ROUTE = "abc|0001-depth-panel"
SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "evaluate_depth.py"
RESULTS = {
    "meta": {"key_findings": ["Scale: distances are about 43% too far."], "scenarios_in_route": ["day · open road · moving"],
             "camera_height_m": 1.22, "model": "depth-anything/DA3METRIC-LARGE", "device": "cpu"},
    "summaries": {
        "by_place": [{"place": "open road", "frames": 3, "median_scale_error": 0.43, "median_road_change": 0.007,
                      "median_cross_camera_disagreement": 0.6, "median_valid_fraction": 0.95, "frames_with_problems": 0}],
        "by_light": [{"light": "day", "frames": 3, "median_scale_error": 0.43}],
        "by_camera": [{"camera": "front_regular", "frames": 3}, {"camera": "front_wide", "frames": 1}],
    },
    "records": [{"camera": "front_regular", "problems": []}] * 3 + [{"camera": "front_wide", "problems": ["x"]}],
}


def test_summary_keeps_what_the_dashboard_shows():
    summary = summary_from_results(RESULTS)
    assert summary["frames_evaluated"] == 4 and summary["front_frames"] == 3 and summary["wide_frames"] == 1
    assert summary["problem_frames"] == 1
    assert summary["key_findings"] == ["Scale: distances are about 43% too far."]
    assert summary["by_place"][0] == {"group": "open road", "frames": 3, "scale_error": 0.43, "flicker": 0.007,
                                      "front_vs_wide": 0.6, "usable_pixels": 0.95, "sky": None, "depth_p95_m": None,
                                      "seconds_per_frame": None, "problem_frames": 0}
    assert [c["group"] for c in summary["cameras"]] == ["front_regular", "front_wide"]


# ─── api ─────────────────────────────────────────────────────────────────────

@pytest_asyncio.fixture
async def async_session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}")
    async with engine.begin() as conn:
        await conn.run_sync(Route.__table__.create)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        session.add(Route(route_id=ROUTE, status=RouteStatus.UPLOADED))
        session.add(Route(route_id="abc|0002-uploading", status=RouteStatus.UPLOADING))
        await session.commit()
    async with factory() as session:
        yield session
    await engine.dispose()


@pytest.mark.asyncio
async def test_api_queues_reads_and_guards_evaluations(async_session, monkeypatch):
    from api.routers import depth_evaluation as api

    assert (await api.get_route_depth_evaluation(ROUTE, async_session)).status == "not_run"
    assert (await api.get_route_depth_evaluation("abc|0002-uploading", async_session)).status == "waiting_for_upload"

    queued = await api.run_route_depth_evaluation(ROUTE, max_frames=30, session=async_session)
    assert queued.status == "pending" and queued.max_frames == 30 and not queued.report_available
    with pytest.raises(DepthEvaluationBusyError):
        await api.run_route_depth_evaluation(ROUTE, max_frames=30, session=async_session)
    with pytest.raises(DepthEvaluationNotReadyError):
        await api.run_route_depth_evaluation("abc|0002-uploading", max_frames=30, session=async_session)
    with pytest.raises(DepthEvaluationNotReadyError):
        await api.get_route_depth_evaluation_report(ROUTE, async_session)

    # once the worker has finished, the summary and the report are served
    route = await async_session.get(Route, ROUTE)
    route.meta = {"depth_evaluation": {"status": "done", "report_object_key": report_object_key(ROUTE),
                                        **summary_from_results(RESULTS)}}
    await async_session.commit()
    done = await api.get_route_depth_evaluation(ROUTE, async_session)
    assert done.status == "done" and done.report_available and done.front_frames == 3
    assert done.by_place[0].group == "open road" and done.key_findings[0].startswith("Scale")

    class FakeMinio:
        bucket_name = "b"

        def stream_object(self, bucket_name, object_key):
            assert object_key == report_object_key(ROUTE)
            yield b"<html>report</html>"

    monkeypatch.setattr(api, "MinioService", FakeMinio)
    response = await api.get_route_depth_evaluation_report(ROUTE, async_session)
    assert response.media_type.startswith("text/html")
    # a new run can be queued after one finished, and keeps the old results visible meanwhile
    again = await api.run_route_depth_evaluation(ROUTE, max_frames=60, session=async_session)
    assert again.status == "pending" and again.report_available and again.front_frames == 3


# ─── worker ──────────────────────────────────────────────────────────────────

def load_script():
    spec = importlib.util.spec_from_file_location("evaluate_depth_worker", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeStorage:
    bucket_name = "mila"

    def __init__(self):
        self.minio_client = self
        self.uploaded = {}

    def fput_object(self, bucket, key, path, content_type=None):
        self.uploaded[key] = Path(path).read_text()


def fake_child(exit_code, results=True):
    # stands in for the evaluation child process: writes a report like the real one would, then exits
    class Child:
        def __init__(self, command, **kwargs):
            out = Path(command[command.index("--out") + 1])
            self.max_frames = command[command.index("--max-frames") + 1]
            if results:
                folder = out / "route_20261208"
                folder.mkdir(parents=True)
                (folder / "results.json").write_text(json.dumps(RESULTS))
                (folder / "report.html").write_text("<html>full report</html>")
            lines = ["INFO Evaluating 1 clips\n"]
            if exit_code:
                lines += ["Traceback (most recent call last):\n", '  File "x.py", line 1\n',
                          "RuntimeError: Out of memory while loading the model\n"]
            self.stdout = iter(lines)
            self.code = exit_code

        def wait(self):
            return self.code

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    return Child


@pytest.fixture
def worker_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    Route.__table__.create(engine)
    with Session(engine) as session:
        session.add(Route(route_id=ROUTE, status=RouteStatus.UPLOADED,
                          meta={"depth_evaluation": {"status": "pending", "requested_at": "2026-12-08T10:00:00", "max_frames": 30}}))
        session.add(Route(route_id="abc|0003-later", status=RouteStatus.UPLOADED,
                          meta={"depth_evaluation": {"status": "pending", "requested_at": "2026-12-08T11:00:00"}}))
        session.commit()
    return engine


def test_worker_runs_the_oldest_queued_evaluation_and_stores_the_result(worker_db, monkeypatch):
    script = load_script()
    storage = FakeStorage()
    monkeypatch.setattr(script.subprocess, "Popen", fake_child(0))
    with Session(worker_db) as session:
        route_id, info = script.next_queued_route(session)
    assert route_id == ROUTE  # oldest request first
    script.evaluate_queued_route(worker_db, storage, route_id, info, script.parse_args([]))
    with Session(worker_db) as session:
        stored = session.get(Route, ROUTE).meta["depth_evaluation"]
        assert script.next_queued_route(session)[0] == "abc|0003-later"
    assert stored["status"] == "done" and stored["finished_at"] and stored["error"] is None
    assert stored["front_frames"] == 3 and stored["key_findings"] == RESULTS["meta"]["key_findings"]
    assert storage.uploaded[report_object_key(ROUTE)] == "<html>full report</html>"
    assert stored["report_object_key"] == report_object_key(ROUTE)


def test_worker_stores_a_clear_error_when_the_evaluation_fails(worker_db, monkeypatch):
    script = load_script()
    monkeypatch.setattr(script.subprocess, "Popen", fake_child(1, results=False))
    with Session(worker_db) as session:
        route_id, info = script.next_queued_route(session)
    script.evaluate_queued_route(worker_db, FakeStorage(), route_id, info, script.parse_args([]))
    with Session(worker_db) as session:
        stored = session.get(Route, ROUTE).meta["depth_evaluation"]
    assert stored["status"] == "failed" and stored["error_code"] == "DEPTH_EVALUATION_FAILED"
    assert "Out of memory while loading the model" in stored["error"]
    assert "How to fix" in stored["error"] and "depth_eval_worker" in stored["error"]
