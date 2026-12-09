"""Pipeline recovery fixes (CS4273_S4_Ticket 6)."""
from db.url import build_database_url
from utilities.download_errors import describe_download_failure


def test_database_connections_give_up_instead_of_hanging(monkeypatch):
    """A silently dropped connection (e.g. after the computer sleeps) must fail, not hang the backend forever."""
    for key, value in {"POSTGRES_USER": "u", "POSTGRES_PASSWORD": "p", "POSTGRES_DB": "d"}.items():
        monkeypatch.setenv(key, value)
    url = build_database_url()
    for option in ("connect_timeout=10", "keepalives=1", "keepalives_idle=30", "tcp_user_timeout=60000"):
        assert option in url


def test_replay_crash_gets_a_clear_message():
    """The night route's replay crash (exit 134) used to show a generic 'check the logs' message."""
    crash = RuntimeError("replay exited early with code 134 while extraction still running for route x/4")
    assert describe_download_failure(crash)["code"] == "replay_crashed"
    assert describe_download_failure(RuntimeError("something else"))["code"] == "processing_failed"


class _FakeDriverError(Exception):
    def __init__(self, message, sqlstate=None):
        super().__init__(message)
        self.sqlstate = sqlstate


def _db_error(message, sqlstate=None, invalidated=False):
    from sqlalchemy.exc import OperationalError
    return OperationalError("SELECT 1", {}, _FakeDriverError(message, sqlstate), connection_invalidated=invalidated)


def test_stopped_database_counts_as_unavailable():
    from utilities.database_errors import is_database_unavailable
    # Container stopped: its hostname stops resolving and the driver error has no SQLSTATE
    assert is_database_unavailable(_db_error("failed to resolve host 'postgres'"))
    assert is_database_unavailable(_db_error("server closed the connection", invalidated=True))
    assert is_database_unavailable(_db_error("terminating connection due to administrator command", "57P01"))
    assert is_database_unavailable(_db_error("connection failure", "08006"))


def test_query_errors_are_not_reported_as_database_down():
    from utilities.database_errors import is_database_unavailable
    assert not is_database_unavailable(_db_error("deadlock detected", "40P01"))
    assert not is_database_unavailable(ValueError("not a database error"))


def test_stopped_storage_gives_a_clear_error():
    import asyncio
    import pytest
    from urllib3.exceptions import MaxRetryError
    from services.errors import StorageUnavailableError
    from services.thumbnail_service import ThumbnailService

    class StoppedMinio:
        class minio_client:
            @staticmethod
            def get_object(bucket_name, object_name):
                raise MaxRetryError(None, "/", "Name or service not known")

    service = ThumbnailService(None, StoppedMinio(), None, None, None)
    with pytest.raises(StorageUnavailableError):
        asyncio.run(service._open_object("frames", "a.png"))


# ── Interrupted downloads/uploads and missing input data (S4 Ticket 6) ────────

def _segment_folder(tmp_path, images=2, log=True):
    folder = tmp_path / "7"
    (folder / "front").mkdir(parents=True)
    for i in range(images):
        (folder / "front" / f"{i}.png").write_bytes(b"png")
    if log:
        (folder / "logs.json").write_text("{}")
    return folder


def test_complete_segment_folder_has_nothing_missing(tmp_path):
    from utilities.recovery import find_missing_segment_data
    assert find_missing_segment_data(_segment_folder(tmp_path)) is None


def test_missing_segment_data_is_described(tmp_path):
    from utilities.recovery import find_missing_segment_data
    assert "does not exist" in find_missing_segment_data(tmp_path / "gone")
    assert "no images" in find_missing_segment_data(_segment_folder(tmp_path, images=0))


def test_missing_log_is_described(tmp_path):
    from utilities.recovery import find_missing_segment_data
    assert "logs.json" in find_missing_segment_data(_segment_folder(tmp_path, log=False))


def test_work_is_resumed_once_then_not_again():
    from utilities.recovery import DOWNLOAD_RESUMES_KEY, can_auto_resume, with_resume_counted
    meta = {"time_of_day": {"label": "daytime"}}
    assert can_auto_resume(meta, DOWNLOAD_RESUMES_KEY)
    meta = with_resume_counted(meta, DOWNLOAD_RESUMES_KEY)
    assert meta[DOWNLOAD_RESUMES_KEY] == 1
    assert meta["time_of_day"] == {"label": "daytime"}  # other meta kept
    assert not can_auto_resume(meta, DOWNLOAD_RESUMES_KEY)
    assert can_auto_resume(None, DOWNLOAD_RESUMES_KEY)


def test_missing_data_error_is_clear():
    from services.errors import SegmentDataMissingError
    error = SegmentDataMissingError("abc|def", 3, "no images in /app/data/x/3")
    assert error.code == "SEGMENT_DATA_MISSING"
    assert "Segment 3" in str(error) and "no images" in str(error)
    assert "Retry" in error.hint


def test_only_failed_routes_can_be_retried():
    from services.errors import RouteNotFailedError
    error = RouteNotFailedError("abc|def", "downloading")
    assert error.status_code == 409 and error.code == "ROUTE_NOT_FAILED"
