import errno
from utilities.error_utilities import safe_job_error


def test_http_error_does_not_expose_response_or_token():
    class ServiceException(Exception):
        status = 500
    assert "HTTP 500" in safe_job_error(ServiceException("private token"))
    assert "private token" not in safe_job_error(ServiceException("private token"))


def test_timeout_error_is_actionable():
    assert "timed out" in safe_job_error(TimeoutError("private detail"))


def test_disk_error_is_actionable():
    assert "Disk space" in safe_job_error(OSError(errno.ENOSPC, "private path"))
