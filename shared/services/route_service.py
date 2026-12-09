from db.models.route import Route, RouteStatus
from repositories.route_repository import RouteRepository
from services.errors import RouteAlreadyExistsError, RouteNotFoundError, InvalidRouteIdError
from utilities.open_pilot_utilities import is_valid_route_str
from utilities.recovery import with_resume_counted


class RouteService:
    def __init__(self, route_repository: RouteRepository) -> None:
        self._route_repository = route_repository

    async def list_routes(self) -> list[Route]:
        return await self._route_repository.list_all()

    async def get_routes_by_status(self, status: RouteStatus) -> list[Route]:
        return await self._route_repository.get_by_status(status)

    async def get_next_route_by_status(self, status: RouteStatus) -> Route | None:
        return await self._route_repository.get_next_by_status(status)

    async def get_route(self, route_id: str) -> Route | None:
        return await self._route_repository.get_by_id(route_id)

    async def create_route(
        self,
        route_id: str,
        status: RouteStatus = RouteStatus.DOWNLOAD_QUEUE,
    ) -> Route:
        route_id = route_id.strip().replace('/', '|', 1)
        existing_route = await self._route_repository.get_by_id(route_id)
        if existing_route is not None:
            raise RouteAlreadyExistsError(route_id)

        if not is_valid_route_str(route_id):
            raise InvalidRouteIdError(route_id)

        return await self._route_repository.create(
            route_id=route_id,
            status=status,
        )

    async def set_status(self, route_id: str, status: RouteStatus, error: str | None = None) -> Route:
        """Set the route status. Pass ``error`` to record why it failed (or a warning).

        ``error`` is only written when given, so later status changes keep an earlier message.
        """
        route = await self._route_repository.get_by_id(route_id)
        if route is None:
            raise RouteNotFoundError(route_id)

        route.status = status
        if error is not None:
            route.error = error
        return await self._route_repository.save(route)

    async def set_file_path(self, route_id: str, file_path: str | None) -> Route:
        route = await self._route_repository.get_by_id(route_id)
        if route is None:
            raise RouteNotFoundError(route_id)

        route.file_path = file_path
        return await self._route_repository.save(route)

    async def set_download_error(self, route_id: str, error: dict | None) -> Route:
        route = await self._route_repository.get_by_id(route_id)
        if route is None:
            raise RouteNotFoundError(route_id)
        meta = dict(route.meta or {})
        if error is None:
            meta.pop('download_error', None)
        else:
            meta['download_error'] = error
        route.meta = meta
        return await self._route_repository.save(route)

    async def set_download_retry(
            self,
            route_id: str,
            retry: dict | None,
    ) -> Route:
        route = await self._route_repository.get_by_id(route_id)
        if route is None:
            raise RouteNotFoundError(route_id)

        meta = dict(route.meta or {})
        if retry is None:
            meta.pop("download_retry", None)
        else:
            meta["download_retry"] = retry
        route.meta = meta
        return await self._route_repository.save(route)
    


    async def set_time_of_day_summary(self, route_id: str, summary: dict | None) -> Route:
        """Store the day/night summary in route meta without touching other keys."""
        route = await self._route_repository.get_by_id(route_id)
        if route is None:
            raise RouteNotFoundError(route_id)
        meta = dict(route.meta or {})
        if summary is None:
            meta.pop("time_of_day", None)
        else:
            meta["time_of_day"] = summary
        route.meta = meta
        return await self._route_repository.save(route)

    async def set_intersection_status(self, route_id: str, status: dict | None) -> Route:
        # this stores the intersection labeling status (pending/running/done/failed + counts) in the route's meta
        route = await self._route_repository.get_by_id(route_id)
        if route is None:
            raise RouteNotFoundError(route_id)
        meta = dict(route.meta or {})
        if status is None:
            meta.pop("intersections", None)
        else:
            meta["intersections"] = status
        route.meta = meta
        return await self._route_repository.save(route)

    async def count_resume(self, route_id: str, key: str) -> Route:
        """Record one automatic resume of this route in its meta (S4 Ticket 6)."""
        route = await self._route_repository.get_by_id(route_id)
        if route is None:
            raise RouteNotFoundError(route_id)
        route.meta = with_resume_counted(route.meta, key)
        return await self._route_repository.save(route)

    async def delete_route(self, route_id: str) -> None:
        route = await self._route_repository.get_by_id(route_id)
        if route is None:
            raise RouteNotFoundError(route_id)

        await self._route_repository.delete(route)

    async def set_depth_evaluation(self, route_id: str, value: dict | None) -> Route:
        # this stores the depth evaluation status (pending/running/done/failed + summary) in the route's meta
        route = await self._route_repository.get_by_id(route_id)
        if route is None:
            raise RouteNotFoundError(route_id)
        meta = dict(route.meta or {})
        if value is None:
            meta.pop("depth_evaluation", None)
        else:
            meta["depth_evaluation"] = value
        route.meta = meta
        return await self._route_repository.save(route)
