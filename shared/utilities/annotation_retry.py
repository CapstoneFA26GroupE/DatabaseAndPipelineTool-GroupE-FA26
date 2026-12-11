"""Conservative retry policy for external annotation services, not database writes."""
import errno

# Three total attempts. Manual Resume Job remains available after exhaustion.
RETRY_DELAYS = (5, 15)


def is_transient_annotation_error(error: Exception) -> bool:
    status = getattr(error, "status", None) or getattr(error, "status_code", None)
    if status is not None:
        return status in (408, 429, 500, 502, 503, 504)
    code = getattr(error, "code", None)
    if code is not None:
        return code in ("RequestTimeout", "SlowDown", "ServiceUnavailable", "InternalError")
    if isinstance(error, (TimeoutError, ConnectionError)):
        return True
    if isinstance(error, OSError):
        return error.errno in (errno.ETIMEDOUT, errno.ECONNRESET, errno.ECONNREFUSED, errno.ECONNABORTED)
    # SDK transport exceptions are not all subclasses of Python's built-ins.
    module = type(error).__module__
    name = type(error).__name__
    return (module.startswith(("urllib3.", "requests.", "httpx", "redis.")) and
            name in ("ReadTimeoutError", "ConnectTimeoutError", "NewConnectionError", "ProtocolError",
                     "ConnectTimeout", "ReadTimeout", "Timeout", "TimeoutError", "ConnectionError",
                     "ConnectError", "ReadError"))
