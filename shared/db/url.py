import os

# Connection safety settings (S4 Ticket 6).
# Without these, a database connection that dies silently (for example when the
# computer sleeps) leaves requests waiting forever, which froze the backend until
# it was restarted by hand. With them, a dead connection is noticed within about
# a minute, the request fails, and the next request gets a fresh connection.
CONNECTION_OPTIONS = {
    "connect_timeout": "10",  # give up connecting after 10 seconds
    "keepalives": "1",  # send TCP keepalive probes on idle connections
    "keepalives_idle": "30",  # start probing after 30 idle seconds
    "keepalives_interval": "10",  # probe every 10 seconds
    "keepalives_count": "3",  # declare the connection dead after 3 missed probes
    "tcp_user_timeout": "60000",  # fail a send that is unacknowledged for 60 seconds (ms)
}


def build_database_url() -> str:
    postgres_user = os.environ["POSTGRES_USER"]
    postgres_password = os.environ["POSTGRES_PASSWORD"]
    postgres_db = os.environ["POSTGRES_DB"]
    postgres_host = os.environ.get("POSTGRES_HOST", "postgres")
    postgres_port = os.environ.get("POSTGRES_PORT", "5432")
    options = "&".join(f"{key}={value}" for key, value in CONNECTION_OPTIONS.items())

    return (
        f"postgresql+psycopg://{postgres_user}:{postgres_password}"
        f"@{postgres_host}:{postgres_port}/{postgres_db}?{options}"
    )
