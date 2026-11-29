"""Tell "can't reach the database" apart from other database errors (CS4273_S4_Ticket 6)."""
from sqlalchemy.exc import DBAPIError


def is_database_unavailable(exc: BaseException) -> bool:
    """True when a database error means the database can't be reached, rather than a bad query.

    Errors the server itself sends back (bad SQL, constraint violations, deadlocks) carry a
    SQLSTATE code. Connection problems either carry none (the client could not connect at all,
    e.g. the postgres container is stopped and its hostname no longer resolves) or a
    connection-class code (08xxx, or 57P0x when the server is shutting down).
    """
    if not isinstance(exc, DBAPIError):
        return False
    if exc.connection_invalidated:
        return True
    sqlstate = getattr(exc.orig, "sqlstate", None)
    return sqlstate is None or sqlstate.startswith(("08", "57P"))
