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
