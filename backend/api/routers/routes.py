import logging

from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import Depends, Response, status, APIRouter, HTTPException
from sqlalchemy import select
from db.enums import SegmentStatus, JobStatus
from db.models.segment import Segment
from db.models.job_run import JobRun

from api.dependencies import get_session, get_transactional_session
from db.enums import RouteStatus
from db.models.route import Route
from schemas.route import CreateRouteRequest, RouteResponse
from services.errors import RouteNotFoundError
from services.route_service import RouteService
from utilities.service_builder_utilities import build_delete_service, build_route_service


logger = logging.getLogger(__name__)

routes_router = APIRouter(
    prefix="/routes",
)

@routes_router.get("/", response_model=list[RouteResponse])
async def list_routes(
    session: AsyncSession = Depends(get_session),
) -> list[Route]:
    logging.info("get routes")
    route_service = build_route_service(session=session)
    return await route_service.list_routes()

@routes_router.get("/{route_id:path}", response_model=RouteResponse)
async def get_route(
    route_id: str,
    session: AsyncSession = Depends(get_session),
) -> Route:
    logging.info(f"Getting route {route_id}")
    route_service = build_route_service(session=session)
    route = await route_service.get_route(route_id=route_id)
    if route is None:
        raise RouteNotFoundError(route_id=route_id)
    return route

@routes_router.post("/", response_model=RouteResponse, status_code=status.HTTP_201_CREATED)
async def create_route(
    payload: CreateRouteRequest,
    session: AsyncSession = Depends(get_transactional_session)
) -> Route:
    logging.info("create routes")
    route_service: RouteService = build_route_service(session=session)
    return await route_service.create_route(
        route_id=payload.route_id,
        status=RouteStatus.DOWNLOAD_QUEUE
    )

@routes_router.delete("/{route_id:path}")
async def delete_route(
    route_id: str,
    session: AsyncSession = Depends(get_transactional_session),
):
    logging.info("deletee route")
    service = build_delete_service(session=session)
    await service.delete_route(route_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)



@routes_router.post("/retry-failed", response_model=RouteResponse)
async def retry_failed_segments(route_id: str, session: AsyncSession = Depends(get_transactional_session)) -> Route:
    route = await session.scalar(select(Route).where(Route.route_id == route_id).with_for_update())
    if route is None:
        raise HTTPException(404, "Route not found")
    if route.status not in (RouteStatus.UPLOADED, RouteStatus.FAILED):
        raise HTTPException(409, "Route is already processing")
    if await session.scalar(select(JobRun.job_run_num).where(JobRun.route_id == route_id, JobRun.status.in_([JobStatus.QUEUED, JobStatus.RUNNING])).limit(1)) is not None:
        raise HTTPException(409, "Finish active jobs before retrying route segments")
    segments = list((await session.scalars(select(Segment).where(Segment.route_id == route_id).with_for_update())).all())
    if any(s.status == SegmentStatus.UPLOADING for s in segments) or (route.status == RouteStatus.UPLOADED and any(s.status not in (SegmentStatus.UPLOADED, SegmentStatus.FAILED) for s in segments)):
        raise HTTPException(409, "Segments are already processing")
    failed = [s for s in segments if s.status != SegmentStatus.UPLOADED]
    if not failed and (segments or route.status != RouteStatus.FAILED):
        raise HTTPException(409, "No failed segments to retry")
    # The uploader removes local files when a route finishes. Re-download failed
    # segments only, then upload them; never recreate successful segments.
    for segment in failed:
        segment.status = SegmentStatus.DOWNLOAD_QUEUE
    route.status = RouteStatus.DOWNLOAD_QUEUE
    route.error = None
    meta = dict(route.meta or {})
    meta.pop("intersections", None)
    route.meta = meta
    await session.flush()
    return route
