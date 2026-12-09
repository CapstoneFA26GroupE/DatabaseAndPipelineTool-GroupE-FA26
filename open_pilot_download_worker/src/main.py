import asyncio
import logging
import os
import shlex
import shutil
import signal
from pathlib import Path
from uuid import uuid4

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from db.enums import SegmentStatus
from db.models.route import Route
from db.models.segment import Segment
from db.url import build_database_url
from repositories.route_repository import RouteRepository
from repositories.segment_repository import SegmentRepository
from services.audit_service import (
    OUTCOME_FAILURE,
    OUTCOME_SUCCESS,
    OUTCOME_WARNING,
    configure_audit,
    record_audit,
)
from services.errors import CommaRouteNotFoundError, RouteHasNoSegmentsError
from services.open_pilot_route_service import OpenPilotRouteService
from services.route_service import RouteService, RouteStatus
from services.segment_service import SegmentService
from utilities.download_errors import describe_download_failure
from utilities.error_utilities import (
    error_code_of,
    record_failure,
    summarize_segment_failures,
)
from utilities.logging_utilities import configure_logging
from utilities.recovery import DOWNLOAD_RESUMES_KEY, MAX_AUTO_RESUMES, can_auto_resume
from utilities.timing_utilities import convert_milliseconds_to_timestamp


POLL_INTERVAL_SECONDS = 2.0
OPENPILOT_DIR = Path("/app/openpilot")
DATA_ROOT = Path("/app/data")

# Sets attempts and delay time for download retries
SEGMENT_DOWNLOAD_MAX_ATTEMPTS = max(
    1,
    int(os.getenv("SEGMENT_DOWNLOAD_MAX_ATTEMPTS", "3")),
)
SEGMENT_DOWNLOAD_RETRY_BASE_DELAY_SECONDS = max(
    0.0,
    float(os.getenv("SEGMENT_DOWNLOAD_RETRY_BASE_DELAY_SECONDS", "1")),
)

ROUTE_PROCESS_TIMEOUT_SECONDS = float(os.getenv("ROUTE_PROCESS_TIMEOUT_SECONDS", "0"))

logger = configure_logging("open_pilot_download_worker")


def _output_dir_snapshot(
    output_dir: Path,
    *,
    sample_limit: int = 10,
) -> tuple[int, list[str]]:
    if not output_dir.exists():
        return 0, []

    files: list[str] = []
    total = 0
    for item in output_dir.rglob("*"):
        if item.is_file():
            total += 1
            if len(files) < sample_limit:
                files.append(str(item.relative_to(output_dir)))
    return total, files


def _build_openpilot_bash(inner_command: str) -> str:
    conda_env_name = os.getenv("CONDA_ENV_NAME", "openpilot")
    quoted_conda_env = shlex.quote(conda_env_name)
    return (
        "set -euo pipefail\n"
        "export TERM=xterm\n"
        "source ~/miniconda3/etc/profile.d/conda.sh\n"
        f"conda activate {quoted_conda_env}\n"
        f"cd {shlex.quote(str(OPENPILOT_DIR))}\n"
        "source ./.venv/bin/activate\n"
        f"{inner_command}"
    )


async def _start_extraction_process(
    output_dir: Path,
) -> asyncio.subprocess.Process:
    command = _build_openpilot_bash(
        "python ./selfdrive/modeld/extract_data.py --output_dir "
        f"{shlex.quote(str(output_dir))}"
    )
    return await asyncio.create_subprocess_exec(
        "bash",
        "-lc",
        command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        preexec_fn=os.setsid,
    )


async def _start_replay_process(route_id: str) -> asyncio.subprocess.Process:
    replay_command = f"./tools/replay/replay {shlex.quote(route_id)} --all --ecam"
    command = _build_openpilot_bash(
        f"script -q -e -f -c {shlex.quote(replay_command)} /dev/null"
    )
    return await asyncio.create_subprocess_exec(
        "bash",
        "-lc",
        command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        preexec_fn=os.setsid,
    )


async def _stream_process_output(
    process: asyncio.subprocess.Process,
    process_name: str,
    route_id: str,
    log: bool = True,
) -> None:
    if process.stdout is None:
        return

    chunk_size = 4096
    max_partial_line = 64 * 1024
    buffer = ""

    while True:
        raw = await process.stdout.read(chunk_size)
        if not raw:
            break

        buffer += raw.decode(errors="replace")

        while "\n" in buffer:
            line, buffer = buffer.split("\n", 1)
            if process_name == "replay" and len(line) > 500:
                continue
            if log:
                logger.info(
                    "[%s] route=%s %s",
                    process_name,
                    route_id,
                    line.rstrip("\r"),
                )

        if len(buffer) > max_partial_line:
            if log and process_name != "replay":
                logger.info(
                    "[%s] route=%s %s ... [long line truncated]",
                    process_name,
                    route_id,
                    buffer[:1024].rstrip("\r"),
                )
            buffer = ""

    if buffer and not (process_name == "replay" and len(buffer) > 500):
        if log:
            logger.info(
                "[%s] route=%s %s",
                process_name,
                route_id,
                buffer.rstrip("\r"),
            )


async def _force_stop_process(
    process: asyncio.subprocess.Process | None,
) -> None:
    if process is None or process.returncode is not None:
        return

    try:
        process_group_id = os.getpgid(process.pid)
        os.killpg(process_group_id, signal.SIGKILL)
    except ProcessLookupError:
        return
    except Exception:
        process.kill()

    try:
        await asyncio.wait_for(process.wait(), timeout=5.0)
    except asyncio.TimeoutError:
        pass


async def _find_interrupted_routes(
    route_service: RouteService,
    segment_service: SegmentService,
) -> list[Route]:
    """Routes this worker was in the middle of downloading when it stopped.

    Only one download worker runs, so at startup anything still downloading was interrupted.
    The route status alone isn't enough: the upload worker sets a route to "uploading" as soon
    as its first segment uploads, while later segments are still downloading.
    """
    route_ids = {
        route.route_id
        for route in await route_service.get_routes_by_status(status=RouteStatus.DOWNLOADING)
    }
    for status in (SegmentStatus.DOWNLOADING, SegmentStatus.DOWNLOAD_QUEUE):
        for segment in await segment_service.get_segments_by_status(status=status):
            route_ids.add(segment.route_id)

    routes = []
    for route_id in sorted(route_ids):
        route = await route_service.get_route(route_id=route_id)
        # A route still waiting in the queue hasn't started, so there is nothing to recover
        if route is not None and route.status != RouteStatus.DOWNLOAD_QUEUE:
            routes.append(route)
    return routes


async def _resume_interrupted_route(
    route: Route,
    route_service: RouteService,
    segment_service: SegmentService,
) -> None:
    """Put an interrupted route back in the queue; finished segments are kept (S4 Ticket 6)."""
    await route_service.count_resume(route.route_id, DOWNLOAD_RESUMES_KEY)
    for segment in await segment_service.get_segments_by_route(route_id=route.route_id):
        if segment.status == SegmentStatus.DOWNLOADING:
            # Its files were only partly written: download this segment again from the start
            if route.file_path:
                shutil.rmtree(DATA_ROOT / str(route.file_path) / str(segment.segment_id), ignore_errors=True)
            await segment_service.set_status(
                route_id=route.route_id,
                segment_id=segment.segment_id,
                status=SegmentStatus.DOWNLOAD_QUEUE,
            )
    await route_service.set_download_retry(route.route_id, None)
    await route_service.set_status(route_id=route.route_id, status=RouteStatus.DOWNLOAD_QUEUE)


async def _fail_interrupted_route(
    route: Route,
    route_service: RouteService,
    segment_service: SegmentService,
) -> str:
    """Give up on a route that was interrupted again after being resumed. Returns the message."""
    message = (
        f"The download was interrupted {MAX_AUTO_RESUMES + 1} times (the "
        "open_pilot_download_worker stopped while downloading). Check that Docker has enough "
        "memory and disk space, then press Retry."
    )
    segments = await segment_service.get_segments_by_route(route_id=route.route_id)
    for segment in segments:
        if segment.status in (SegmentStatus.DOWNLOADING, SegmentStatus.DOWNLOAD_QUEUE):
            if route.file_path:
                shutil.rmtree(DATA_ROOT / str(route.file_path) / str(segment.segment_id), ignore_errors=True)
            await segment_service.set_status(
                route_id=route.route_id,
                segment_id=segment.segment_id,
                status=SegmentStatus.FAILED,
                error=message,
            )

    # Segments that finished downloading still get uploaded; the route only fails if none did
    finished = [
        segment for segment in segments
        if segment.status in (SegmentStatus.UPLOAD_QUEUE, SegmentStatus.UPLOADING, SegmentStatus.UPLOADED)
    ]
    await route_service.set_download_retry(route.route_id, None)
    await route_service.set_download_error(route.route_id, {"code": "interrupted", "message": message})
    if finished:
        await route_service.set_status(route_id=route.route_id, status=RouteStatus.UPLOAD_QUEUE, error=message)
    else:
        await route_service.set_status(route_id=route.route_id, status=RouteStatus.FAILED, error=message)
        if route.file_path:
            shutil.rmtree(DATA_ROOT / str(route.file_path), ignore_errors=True)
    return message


async def _recover_interrupted_downloads(
    route_service: RouteService,
    segment_service: SegmentService,
    session: AsyncSession,
) -> None:
    """On startup, resume downloads that were cut off when this worker stopped (S4 Ticket 6).

    Before, an interrupted route was always marked failed and had to be deleted and imported
    again. Now it is resumed once, keeping the segments that already finished. If it is
    interrupted again it fails with a clear message instead of looping forever.
    """
    for route in await _find_interrupted_routes(route_service, segment_service):
        route_id = route.route_id
        if can_auto_resume(route.meta, DOWNLOAD_RESUMES_KEY):
            await record_failure(
                session,
                logger,
                f"resume route {route_id}",
                lambda: _resume_interrupted_route(route, route_service, segment_service),
            )
            await session.commit()
            logger.warning("Resuming interrupted download: route=%s", route_id)
            await record_audit(
                "route.download.resumed",
                OUTCOME_WARNING,
                entity_type="route",
                entity_id=route_id,
                route_id=route_id,
                message="The download worker restarted mid-download; the route was put back in the queue.",
                error_code="interrupted",
            )
            continue

        holder: dict[str, str] = {}

        async def fail_route() -> None:
            holder["message"] = await _fail_interrupted_route(route, route_service, segment_service)

        await record_failure(session, logger, f"stale route {route_id}", fail_route)
        await session.commit()
        logger.warning("Interrupted download failed after automatic resume: route=%s", route_id)
        await record_audit(
            "route.download.interrupted",
            OUTCOME_FAILURE,
            entity_type="route",
            entity_id=route_id,
            route_id=route_id,
            message=holder.get("message"),
            error_code="interrupted",
        )


async def _extract_single_segment(
    segment_path: str,
    output_dir: Path,
) -> None:
    """Run replay and extraction for one segment."""
    extraction_process: asyncio.subprocess.Process | None = None
    replay_process: asyncio.subprocess.Process | None = None
    extraction_stream_task: asyncio.Task[None] | None = None
    replay_stream_task: asyncio.Task[None] | None = None
    extraction_wait_task: asyncio.Task[int] | None = None
    replay_wait_task: asyncio.Task[int] | None = None

    try:
        extraction_process = await _start_extraction_process(output_dir)
        logger.info(
            "Started extraction for route=%s pid=%s",
            segment_path,
            extraction_process.pid,
        )
        extraction_stream_task = asyncio.create_task(
            _stream_process_output(extraction_process, "extract", segment_path)
        )

        replay_process = await _start_replay_process(segment_path)
        logger.info(
            "Started replay for route=%s pid=%s",
            segment_path,
            replay_process.pid,
        )
        replay_stream_task = asyncio.create_task(
            _stream_process_output(
                replay_process,
                "replay",
                segment_path,
                log=False,
            )
        )

        extraction_wait_task = asyncio.create_task(extraction_process.wait())
        replay_wait_task = asyncio.create_task(replay_process.wait())

        route_start_time = asyncio.get_running_loop().time()
        while True:
            done, _ = await asyncio.wait(
                {extraction_wait_task, replay_wait_task},
                timeout=1.0,
                return_when=asyncio.FIRST_COMPLETED,
            )

            if ROUTE_PROCESS_TIMEOUT_SECONDS > 0:
                elapsed = asyncio.get_running_loop().time() - route_start_time
                if elapsed > ROUTE_PROCESS_TIMEOUT_SECONDS:
                    raise RuntimeError(
                        f"route processing exceeded timeout "
                        f"({ROUTE_PROCESS_TIMEOUT_SECONDS}s) for route "
                        f"{segment_path}"
                    )
            if replay_wait_task in done:
                replay_exit_code = replay_wait_task.result()
                if replay_exit_code != 0:
                    raise RuntimeError(
                        f"replay exited with code {replay_exit_code} "
                        f"for route {segment_path}"
                    )
                if not extraction_wait_task.done():
                    raise RuntimeError(
                        f"replay exited early with code {replay_exit_code} "
                        f"while extraction was still running for {segment_path}"
                    )

            if extraction_wait_task in done:
                extraction_exit_code = extraction_wait_task.result()
                break

        logger.info(
            "Extraction exited for route=%s code=%s",
            segment_path,
            extraction_exit_code,
        )
        if extraction_exit_code != 0:
            raise RuntimeError(
                f"extraction exited with code {extraction_exit_code} "
                f"for route {segment_path}"
            )
    finally:
        await _force_stop_process(replay_process)
        await _force_stop_process(extraction_process)

        if extraction_wait_task is not None and not extraction_wait_task.done():
            extraction_wait_task.cancel()
        if replay_wait_task is not None and not replay_wait_task.done():
            replay_wait_task.cancel()

        if extraction_stream_task is not None:
            await extraction_stream_task
        if replay_stream_task is not None:
            await replay_stream_task


async def create_segments_for_route(
    route: Route,
    segment_service: SegmentService,
) -> list[Segment]:
    open_pilot_route_service = OpenPilotRouteService()
    await open_pilot_route_service.require_downloadable_files(route.route_id)
    route_metadata = await open_pilot_route_service.get_route_metadata(
        route_name=route.route_id
    )

    if not route_metadata:
        raise CommaRouteNotFoundError(route.route_id)

    segments: list[Segment] = []
    for index, segment_id in enumerate(route_metadata.segment_numbers):
        segment = await segment_service.create_segment(
            route_id=route.route_id,
            segment_id=segment_id,
            start_time=convert_milliseconds_to_timestamp(
                route_metadata.segment_start_times[index]
            ),
            end_time=convert_milliseconds_to_timestamp(
                route_metadata.segment_end_times[index]
            ),
            status=SegmentStatus.DOWNLOAD_QUEUE,
        )
        segments.append(segment)

    return segments


async def process_route(
    route_to_process: Route,
    route_service: RouteService,
    segment_service: SegmentService,
    session: AsyncSession,
) -> None:
    route_id = route_to_process.route_id
    # A resumed route keeps its folder so segments waiting for upload still find their files
    unique_path = str(getattr(route_to_process, "file_path", None) or uuid4())
    data_dir = DATA_ROOT / unique_path
    failures: dict[int, str | None] = {}
    segment_ids: list[int] = []

    logger.info("Processing route %s", route_id)

    try:
        await route_service.set_download_error(route_id, None)
        await route_service.set_download_retry(route_id, None)
        await route_service.set_status(
            route_id=route_id,
            status=RouteStatus.DOWNLOADING,
        )
        await session.commit()

        existing_segments = await segment_service.get_segments_by_route(route_id=route_id)
        if existing_segments:
            # S4 Ticket 6: resuming an interrupted download. Keep finished segments and
            # download only the ones still queued.
            logger.info("Resuming route %s from where it stopped", route_id)
            segments_to_download = [
                segment for segment in existing_segments
                if segment.status == SegmentStatus.DOWNLOAD_QUEUE
            ]
            segment_ids = [segment.segment_id for segment in existing_segments]
            failures.update({
                segment.segment_id: segment.error
                for segment in existing_segments
                if segment.status == SegmentStatus.FAILED
            })
        else:
            segments_to_download = await create_segments_for_route(
                route_to_process,
                segment_service,
            )
            segment_ids = [segment.segment_id for segment in segments_to_download]
        await session.commit()

        logger.info("Found %d segments for %s", len(segment_ids), route_id)
        if not segment_ids:
            raise RouteHasNoSegmentsError(route_id)

        await route_service.set_file_path(
            route_id=route_id,
            file_path=unique_path,
        )
        await session.commit()

        for segment in segments_to_download:
            segment_id = segment.segment_id
            await segment_service.set_status(
                route_id=route_id,
                segment_id=segment_id,
                status=SegmentStatus.DOWNLOADING,
            )
            await session.commit()

            try:
                for attempt in range(1, SEGMENT_DOWNLOAD_MAX_ATTEMPTS + 1):
                    try:
                        await _extract_single_segment(
                            segment_path=f"{route_id}/{segment_id}",
                            output_dir=data_dir / str(segment_id),
                        )
                        # S4 Ticket 6: stop after a successful attempt. Without this, every
                        # segment that downloaded fine was downloaded again until all attempts
                        # were used up (3x the download time).
                        break
                    except Exception as error:
                        shutil.rmtree(
                            data_dir / str(segment_id),
                            ignore_errors=True,
                        )

                        if attempt == SEGMENT_DOWNLOAD_MAX_ATTEMPTS:
                            raise
                        # S4 Ticket 6: openpilot's replay aborting on a recording (exit 134) fails
                        # the same way every time, so retrying only wastes minutes per segment
                        if "replay exited early with code 134" in str(error):
                            raise

                        retry_delay = (
                            SEGMENT_DOWNLOAD_RETRY_BASE_DELAY_SECONDS
                            * (2 ** (attempt - 1))
                        )
                        logger.warning(
                            "Download attempt %d/%d failed for segment %s/%s; "
                            "retrying in %.1f seconds: %s",
                            attempt,
                            SEGMENT_DOWNLOAD_MAX_ATTEMPTS,
                            route_id,
                            segment_id,
                            retry_delay,
                            error,
                            exc_info=True,
                        )
                        await route_service.set_download_retry(
                            route_id,
                            {
                                "segment_id": segment_id,
                                "attempt": attempt + 1,
                                "max_attempts": SEGMENT_DOWNLOAD_MAX_ATTEMPTS
                            },
                        )
                        await session.commit()
                        await asyncio.sleep(retry_delay)
            except Exception as error:
                await route_service.set_download_retry(route_id, None)
                details = describe_download_failure(error)
                message = f"Segment {segment_id}: {details['message']}"
                failures[segment_id] = message
                details["message"] = message

                logger.exception(
                    "Failed to download segment %s/%s; continuing",
                    route_id,
                    segment_id,
                )
                shutil.rmtree(
                    data_dir / str(segment_id),
                    ignore_errors=True,
                )
                await route_service.set_download_error(route_id, details)

                await record_failure(
                    session,
                    logger,
                    f"segment {route_id}/{segment_id}",
                    lambda: segment_service.set_status(
                        route_id=route_id,
                        segment_id=segment_id,
                        status=SegmentStatus.FAILED,
                        error=message,
                    ),
                )
            else:
                await route_service.set_download_retry(route_id, None)
                await segment_service.set_status(
                    route_id=route_id,
                    segment_id=segment_id,
                    status=SegmentStatus.UPLOAD_QUEUE,
                )
                await session.commit()
                logger.info(
                    "Downloaded segment %s/%s",
                    route_id,
                    segment_id,
                )

        if failures and len(failures) == len(segment_ids):
            shutil.rmtree(data_dir, ignore_errors=True)
            route_error = summarize_segment_failures(
                failures,
                len(segment_ids),
                action="failed to download",
            )
            await route_service.set_status(
                route_id=route_id,
                status=RouteStatus.FAILED,
                error=route_error,
            )
            await session.commit()
            outcome = OUTCOME_FAILURE
        else:
            route_error = (
                summarize_segment_failures(
                    failures,
                    len(segment_ids),
                    action="failed to download",
                )
                if failures
                else None
            )
            await route_service.set_status(
                route_id=route_id,
                status=RouteStatus.UPLOAD_QUEUE,
                error=route_error,
            )
            await session.commit()
            outcome = OUTCOME_WARNING if failures else OUTCOME_SUCCESS

        await record_audit(
            "route.download.finished",
            outcome,
            entity_type="route",
            entity_id=route_id,
            route_id=route_id,
            message=route_error,
            error_code="segment_download_failed" if failures else None,
            details={
                "segments_total": len(segment_ids),
                "segments_failed": len(failures),
            },
        )
    except Exception as error:
        await route_service.set_download_retry(route_id, None)
        details = describe_download_failure(error)
        logger.exception("Could not process route %s", route_id)
        shutil.rmtree(data_dir, ignore_errors=True)

        async def mark_route_failed() -> None:
            await route_service.set_status(
                route_id=route_id,
                status=RouteStatus.FAILED,
                error=details["message"],
            )
            await route_service.set_download_error(route_id, details)

        await record_failure(
            session,
            logger,
            f"route {route_id}",
            mark_route_failed,
        )
        await record_audit(
            "route.download.finished",
            OUTCOME_FAILURE,
            entity_type="route",
            entity_id=route_id,
            route_id=route_id,
            message=details["message"],
            error_code=details.get("code") or error_code_of(error),
            details={
                "segments_total": len(segment_ids),
                "segments_failed": len(failures),
            },
        )


async def main() -> None:
    engine = create_async_engine(build_database_url(), pool_pre_ping=True)
    session_factory = async_sessionmaker(
        bind=engine,
        expire_on_commit=False,
    )
    configure_audit(session_factory, source="open_pilot_download_worker")
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    try:
        async with session_factory() as session:
            route_repository = RouteRepository(session=session)
            route_service = RouteService(route_repository=route_repository)
            segment_repository = SegmentRepository(session=session)
            segment_service = SegmentService(segment_repository=segment_repository)

            await _recover_interrupted_downloads(
                route_service,
                segment_service,
                session,
            )

            while not stop_event.is_set():
                logger.info("Checking for new route to download")
                route_to_process = await route_service.get_next_route_by_status(
                    status=RouteStatus.DOWNLOAD_QUEUE
                )
                if route_to_process is None:
                    await session.rollback()
                    await asyncio.sleep(POLL_INTERVAL_SECONDS)
                    continue

                await process_route(
                    route_to_process=route_to_process,
                    route_service=route_service,
                    segment_service=segment_service,
                    session=session,
                )

            logger.info("Stop event received, shutting down worker")
    finally:
        await engine.dispose()
        logger.info("Worker shutdown complete")


if __name__ == "__main__":
    asyncio.run(main())