# api shapes for the dashboard's depth quality panel (CS4273_S4_Ticket 10)
from pydantic import BaseModel, Field


class DepthEvaluationRow(BaseModel):
    group: str | None = None
    frames: int | None = None
    scale_error: float | None = None
    flicker: float | None = None
    front_vs_wide: float | None = None
    usable_pixels: float | None = None
    sky: float | None = None
    depth_p95_m: float | None = None
    seconds_per_frame: float | None = None
    problem_frames: int | None = None


class DepthEvaluationResponse(BaseModel):
    route_id: str
    # not_run, waiting_for_upload, pending, running, done or failed
    status: str
    requested_at: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    max_frames: int | None = None
    error: str | None = None
    error_code: str | None = None
    frames_evaluated: int = 0
    front_frames: int = 0
    wide_frames: int = 0
    problem_frames: int = 0
    key_findings: list[str] = Field(default_factory=list)
    scenarios: list[str] = Field(default_factory=list)
    by_place: list[DepthEvaluationRow] = Field(default_factory=list)
    by_light: list[DepthEvaluationRow] = Field(default_factory=list)
    cameras: list[DepthEvaluationRow] = Field(default_factory=list)
    camera_height_m: float | None = None
    report_available: bool = False
