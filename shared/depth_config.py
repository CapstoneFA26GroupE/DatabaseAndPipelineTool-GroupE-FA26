"""Validation shared by the API and inference worker (no ML imports)."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class CameraCalibration(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    fx: float = Field(gt=0)
    fy: float = Field(gt=0)
    cx: float | None = None
    cy: float | None = None


# comma 3/3x front (road) camera at the resolution mila extracts frames at, from openpilot's
# common/transformations/camera.py. used when a depth job has no calibration of its own, so depth
# comes out in meters by default. the wide camera is a fisheye lens, so it gets no default (see
# docs/DEPTH_EVALUATION.md finding 4)
COMMA_DEFAULT_CALIBRATIONS: dict[str, CameraCalibration] = {
    "front_regular": CameraCalibration(width=1928, height=1208, fx=2648.0, fy=2648.0),
}


class DepthConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    model_name: Literal["depth-anything/DA3METRIC-LARGE"] = "depth-anything/DA3METRIC-LARGE"
    model_revision: Literal["4010e39f3634a45bc60553321fb49fb760bd594e"] = "4010e39f3634a45bc60553321fb49fb760bd594e"
    device: Literal["auto", "cpu", "cuda"] = "auto"
    process_res: int = Field(default=504, ge=140, le=1008, multiple_of=14)
    calibrations: dict[Literal["front_regular", "front_wide", "driver"], CameraCalibration] = Field(default_factory=dict)
    require_metric: bool = False
    # when a camera has no calibration above, use the built-in comma 3/3x one if the image size matches
    use_comma_calibration: bool = True

    def calibration_for(self, camera: str, image_size: tuple[int, int] | None = None) -> CameraCalibration | None:
        # this picks the calibration for one camera: the job definition's own first, then the built-in
        # comma default (only when the image size matches it; without a size, e.g. when checking a job
        # before it runs, the default counts as available)
        calibration = self.calibration_with_source(camera, image_size)[0]
        if self.require_metric and calibration is None:
            raise ValueError(f"Depth in meters requires calibration for {camera}. Add width, height, fx and fy to calibrations in the job definition.")
        return calibration

    def calibration_with_source(self, camera: str, image_size: tuple[int, int] | None = None
                                ) -> tuple[CameraCalibration | None, str | None]:
        # same as calibration_for, also saying where the calibration came from ("job_definition" or "comma_default")
        explicit = self.calibrations.get(camera)
        if explicit is not None:
            return explicit, "job_definition"
        default = COMMA_DEFAULT_CALIBRATIONS.get(camera) if self.use_comma_calibration else None
        if default is not None and (image_size is None or tuple(image_size) == (default.width, default.height)):
            return default, "comma_default"
        return None, None
