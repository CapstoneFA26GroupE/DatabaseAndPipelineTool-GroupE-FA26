# tests that front camera depth comes out in meters by default for comma footage (CS4273_S4_Ticket 10)
import json
import sys
import types
import zipfile
from contextlib import nullcontext

import numpy as np
import pytest
from PIL import Image

from depth_config import COMMA_DEFAULT_CALIBRATIONS, CameraCalibration, DepthConfig

COMMA_SIZE = (1928, 1208)


def test_front_camera_gets_the_comma_calibration_when_none_is_given():
    calibration, source = DepthConfig().calibration_with_source("front_regular", COMMA_SIZE)
    assert source == "comma_default" and calibration.fx == calibration.fy == 2648.0
    assert DepthConfig().calibration_for("front_regular") is COMMA_DEFAULT_CALIBRATIONS["front_regular"]


def test_own_calibration_wins_and_the_default_can_be_turned_off():
    own = CameraCalibration(width=1928, height=1208, fx=2000, fy=2000)
    assert DepthConfig(calibrations={"front_regular": own}).calibration_with_source("front_regular", COMMA_SIZE) == (own, "job_definition")
    assert DepthConfig(use_comma_calibration=False).calibration_with_source("front_regular", COMMA_SIZE) == (None, None)


def test_no_default_for_other_sizes_or_the_fisheye_wide_camera():
    assert DepthConfig().calibration_with_source("front_regular", (1344, 760)) == (None, None)
    assert DepthConfig().calibration_with_source("front_wide", COMMA_SIZE) == (None, None)
    with pytest.raises(ValueError, match="requires calibration"):
        DepthConfig(require_metric=True).calibration_for("front_regular", (1344, 760))
    with pytest.raises(ValueError, match="requires calibration"):
        DepthConfig(require_metric=True).calibration_for("front_wide")
    # checking a front camera job before it runs: the default counts as available
    assert DepthConfig(require_metric=True).calibration_for("front_regular") is not None


def test_old_job_definitions_without_the_new_setting_still_validate_and_use_the_default():
    old = {"device": "auto", "process_res": 504, "calibrations": {}, "require_metric": False}
    assert DepthConfig.model_validate(old).calibration_for("front_regular", COMMA_SIZE) is not None


class FakeTensor:
    def __init__(self, array):
        self.array = np.asarray(array, dtype=np.float32)

    def __getitem__(self, key):
        return FakeTensor(self.array[key])

    def to(self, device):
        return self

    def float(self):
        return self

    def cpu(self):
        return self

    def numpy(self):
        return self.array

    @property
    def shape(self):
        return self.array.shape


@pytest.fixture
def fake_model(monkeypatch):
    # a stand-in for torch and the model: every pixel gets network depth 300 at a 42x28 processing size
    torch = types.ModuleType("torch")
    torch.inference_mode = nullcontext
    torch.cuda = types.SimpleNamespace(is_available=lambda: False, is_bf16_supported=lambda: False)
    monkeypatch.setitem(sys.modules, "torch", torch)
    import depth_estimation
    processor = lambda images, **kwargs: (FakeTensor(np.zeros((3, 28, 42))), None, None)  # noqa: E731
    model = lambda batch: {"depth": FakeTensor(np.full((1, 28, 42), 300.0))}  # noqa: E731
    monkeypatch.setattr(depth_estimation, "_load_model", lambda *args: (model, processor, "cpu"))
    return depth_estimation


def test_depth_job_writes_meters_for_comma_front_frames(fake_model, tmp_path):
    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", COMMA_SIZE).save(images / "00007.png")
    archive = fake_model.create_depth_archive(images, tmp_path / "labels.zip", DepthConfig(device="cpu"),
                                              camera="front_regular", route_id="r", segment_id=0)
    with zipfile.ZipFile(archive) as z:
        entry = json.loads(z.read("data.json"))["images"][0]
        with z.open("depth/00007.npz") as f:
            depth = np.load(f)["depth"]
    assert entry["units"] == "meters" and entry["calibration_source"] == "comma_default"
    # network depth 300 x mean focal at the 42x28 processing size / 300
    assert float(depth.mean()) == pytest.approx((2648 * 42 / 1928 + 2648 * 28 / 1208) / 2, rel=1e-3)


def test_depth_job_stays_focal_normalized_for_other_sizes(fake_model, tmp_path):
    images = tmp_path / "images"
    images.mkdir()
    Image.new("RGB", (84, 56)).save(images / "00001.png")
    archive = fake_model.create_depth_archive(images, tmp_path / "labels.zip", DepthConfig(device="cpu"),
                                              camera="front_regular", route_id="r", segment_id=0)
    with zipfile.ZipFile(archive) as z:
        entry = json.loads(z.read("data.json"))["images"][0]
    assert entry["units"] == "focal_normalized" and entry["calibration_source"] is None
