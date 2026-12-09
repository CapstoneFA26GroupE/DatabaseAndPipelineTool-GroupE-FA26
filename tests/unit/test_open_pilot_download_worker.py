from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch

import pytest

from db.enums import SegmentStatus
from services.route_service import RouteStatus
from open_pilot_download_worker.main import process_route


@pytest.mark.asyncio
async def test_process_route_moves_successful_route_to_upload_queue():
    """
    Verify the OpenPilot Download Worker moves a successfully processed route
    through the expected download lifecycle without using real external
    services, processes, or database connections.
    """
    route_id = "db478799b6f9f210|00000044--2b2126c478"

    route = SimpleNamespace(route_id=route_id, file_path=None)
    segment = SimpleNamespace(route_id=route_id, segment_id=0)

    route_service = AsyncMock()
    segment_service = AsyncMock()
    segment_service.get_segments_by_route.return_value = []  # new route: no segments yet
    session = AsyncMock()

    mock_create_segments = AsyncMock(return_value=[segment])
    mock_extract_segment = AsyncMock()

    with (
        patch(
            "open_pilot_download_worker.main.create_segments_for_route",
            new=mock_create_segments,
        ),
        patch(
            "open_pilot_download_worker.main._extract_single_segment",
            new=mock_extract_segment,
        ),
    ):
        await process_route(
            route_to_process=route,
            route_service=route_service,
            segment_service=segment_service,
            session=session,
        )

    # The route should enter DOWNLOADING and finish in UPLOAD_QUEUE.
    assert route_service.set_status.await_args_list == [
        call(route_id=route_id, status=RouteStatus.DOWNLOADING),
        call(route_id=route_id, status=RouteStatus.UPLOAD_QUEUE, error=None),
    ]

    # The segment should follow the same successful lifecycle.
    assert segment_service.set_status.await_args_list == [
        call(
            route_id=route_id,
            segment_id=0,
            status=SegmentStatus.DOWNLOADING,
        ),
        call(
            route_id=route_id,
            segment_id=0,
            status=SegmentStatus.UPLOAD_QUEUE,
        ),
    ]

    # Confirm the worker delegated segment creation and extraction.
    mock_create_segments.assert_awaited_once_with(route, segment_service)
    mock_extract_segment.assert_awaited_once()

    # A generated storage path should be assigned to the route.
    route_service.set_file_path.assert_awaited_once()


@pytest.mark.asyncio
async def test_resumed_route_downloads_only_unfinished_segments():
    """S4 Ticket 6: a route interrupted mid-download keeps its finished segments and folder."""
    route_id = "db478799b6f9f210|00000044--2b2126c478"
    route = SimpleNamespace(route_id=route_id, file_path="existing-folder")
    finished = SimpleNamespace(route_id=route_id, segment_id=0, status=SegmentStatus.UPLOAD_QUEUE, error=None)
    queued = SimpleNamespace(route_id=route_id, segment_id=1, status=SegmentStatus.DOWNLOAD_QUEUE, error=None)

    route_service = AsyncMock()
    segment_service = AsyncMock()
    segment_service.get_segments_by_route.return_value = [finished, queued]
    mock_create_segments = AsyncMock()
    mock_extract_segment = AsyncMock()

    with (
        patch("open_pilot_download_worker.main.create_segments_for_route", new=mock_create_segments),
        patch("open_pilot_download_worker.main._extract_single_segment", new=mock_extract_segment),
    ):
        await process_route(
            route_to_process=route,
            route_service=route_service,
            segment_service=segment_service,
            session=AsyncMock(),
        )

    mock_create_segments.assert_not_awaited()  # segments already exist
    mock_extract_segment.assert_awaited_once()
    assert mock_extract_segment.await_args.kwargs["segment_path"] == f"{route_id}/1"
    assert "existing-folder" in str(mock_extract_segment.await_args.kwargs["output_dir"])
    route_service.set_file_path.assert_awaited_once_with(route_id=route_id, file_path="existing-folder")
    assert route_service.set_status.await_args_list[-1] == call(
        route_id=route_id, status=RouteStatus.UPLOAD_QUEUE, error=None
    )


@pytest.mark.asyncio
async def test_failed_attempt_is_retried_and_stops_after_success():
    """S4 Ticket 6: a segment is retried after a failure, and not downloaded again once it works."""
    route_id = "db478799b6f9f210|00000044--2b2126c478"
    route = SimpleNamespace(route_id=route_id, file_path=None)
    segment = SimpleNamespace(route_id=route_id, segment_id=0)
    route_service = AsyncMock()
    segment_service = AsyncMock()
    segment_service.get_segments_by_route.return_value = []
    mock_extract_segment = AsyncMock(side_effect=[RuntimeError("network hiccup"), None])

    with (
        patch("open_pilot_download_worker.main.create_segments_for_route", new=AsyncMock(return_value=[segment])),
        patch("open_pilot_download_worker.main._extract_single_segment", new=mock_extract_segment),
        patch("open_pilot_download_worker.main.asyncio.sleep", new=AsyncMock()),
    ):
        await process_route(
            route_to_process=route,
            route_service=route_service,
            segment_service=segment_service,
            session=AsyncMock(),
        )

    assert mock_extract_segment.await_count == 2
    assert route_service.set_status.await_args_list[-1] == call(
        route_id=route_id, status=RouteStatus.UPLOAD_QUEUE, error=None
    )
