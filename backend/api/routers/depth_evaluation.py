import logging

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_session, get_transactional_session
from db.enums import RouteStatus
from repositories.route_repository import RouteRepository
from schemas.depth_evaluation import DepthEvaluationResponse
from services.errors import DepthEvaluationBusyError, DepthEvaluationNotReadyError, RouteNotFoundError
from services.minio_service import MinioService
from services.route_service import RouteService
from utilities.depth_evaluation_state import (
    BUSY_STATUSES,
    DEFAULT_MAX_FRAMES,
    MAX_MAX_FRAMES,
    MIN_MAX_FRAMES,
    STATUS_PENDING,
    now_iso,
)

logger = logging.getLogger(__name__)

# the depth quality panel on the route page (CS4273_S4_Ticket 10): queue an evaluation, read its
# summary, open its full report. depth_eval_worker does the actual evaluation
depth_evaluation_router = APIRouter(prefix="/depth-evaluation")


def _response(route) -> DepthEvaluationResponse:
    # this turns the route's stored evaluation (or its absence) into what the dashboard shows
    info = dict(route.depth_evaluation or {})
    if not info:
        status = "not_run" if route.status == RouteStatus.UPLOADED else "waiting_for_upload"
        return DepthEvaluationResponse(route_id=route.route_id, status=status)
    return DepthEvaluationResponse(
        route_id=route.route_id,
        status=info.get("status", STATUS_PENDING),
        report_available=bool(info.get("report_object_key")),
        **{k: v for k, v in info.items() if k in DepthEvaluationResponse.model_fields
           and k not in ("route_id", "status", "report_available")},
    )


@depth_evaluation_router.get("/summary", response_model=DepthEvaluationResponse)
async def get_route_depth_evaluation(route_id: str, session: AsyncSession = Depends(get_session)) -> DepthEvaluationResponse:
    # this returns the latest depth evaluation of a route: status, key findings and result tables
    route = await RouteRepository(session).get_by_id(route_id)
    if route is None:
        raise RouteNotFoundError(route_id)
    return _response(route)


@depth_evaluation_router.post("/run", response_model=DepthEvaluationResponse)
async def run_route_depth_evaluation(
    route_id: str,
    max_frames: int = Query(DEFAULT_MAX_FRAMES, ge=MIN_MAX_FRAMES, le=MAX_MAX_FRAMES),
    session: AsyncSession = Depends(get_transactional_session),
) -> DepthEvaluationResponse:
    # this queues a depth evaluation for an uploaded route; the previous results stay visible until it finishes
    route_service = RouteService(RouteRepository(session))
    route = await route_service.get_route(route_id)
    if route is None:
        raise RouteNotFoundError(route_id)
    if route.status != RouteStatus.UPLOADED:
        raise DepthEvaluationNotReadyError(route_id, f"the route is not uploaded yet (status: {route.status})")
    previous = dict(route.depth_evaluation or {})
    if previous.get("status") in BUSY_STATUSES:
        raise DepthEvaluationBusyError(route_id)
    logger.info("Queueing depth evaluation for route %s (%d frames)", route_id, max_frames)
    queued = {**previous, "status": STATUS_PENDING, "requested_at": now_iso(), "max_frames": max_frames,
              "error": None, "error_code": None}
    route = await route_service.set_depth_evaluation(route_id, queued)
    return _response(route)


@depth_evaluation_router.get("/report")
async def get_route_depth_evaluation_report(route_id: str, session: AsyncSession = Depends(get_session)) -> StreamingResponse:
    # this serves the full html report (tables plus pictures of the worst and best frames)
    route = await RouteRepository(session).get_by_id(route_id)
    if route is None:
        raise RouteNotFoundError(route_id)
    key = (route.depth_evaluation or {}).get("report_object_key")
    if not key:
        raise DepthEvaluationNotReadyError(route_id, "no evaluation has finished yet")
    storage = MinioService()
    return StreamingResponse(storage.stream_object(bucket_name=storage.bucket_name, object_key=key),
                             media_type="text/html; charset=utf-8")
