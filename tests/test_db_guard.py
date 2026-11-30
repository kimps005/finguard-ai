from types import SimpleNamespace
from unittest.mock import MagicMock

from psycopg.conninfo import conninfo_to_dict
import pytest

import conftest
import db_guard


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    for name in ("MODULE4_TEST_DSN", "PGDATABASE", "PGUSER", "POSTGRES_DB"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / ".env"
    path.write_text("POSTGRES_DB='live_db'\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("env", [
    {"MODULE4_TEST_DSN": "host=127.0.0.1 port=55432 dbname=finguard"},
    {"MODULE4_TEST_DSN": "postgresql://u:p@localhost:55432/finguard"},
    {"MODULE4_TEST_DSN": "host=127.0.0.1 dbname=live_db"},
    {"MODULE4_TEST_DSN": "host=127.0.0.1 port=55432 dbname=finguard_eval"},
    {"MODULE4_TEST_DSN": "postgresql://u:p@localhost:55432/finguard_eval"},
    {"MODULE4_TEST_DSN": "host=127.0.0.1 port=55432", "PGDATABASE": "finguard_eval"},
    {"PGDATABASE": "finguard_eval"},
    {"MODULE4_TEST_DSN": "host=127.0.0.1 user=finguard"},  # libpq: dbname defaults to the user
    {"MODULE4_TEST_DSN": "host=127.0.0.1 port=55432", "PGDATABASE": "finguard"},  # the README command
    {"MODULE4_TEST_DSN": "host=127.0.0.1 dbname=test", "PGDATABASE": "live_db"},  # unmocked code would use it
    {"PGDATABASE": "finguard"},
    {"PGUSER": "finguard"},
    {"MODULE4_TEST_DSN": "dbname=shell_db", "POSTGRES_DB": "shell_db"},
])
def test_operating_database_is_refused(env, env_file, monkeypatch):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(db_guard.OperatingDatabaseError, match="운영 DB"):
        db_guard.check_environment(env_file)


@pytest.mark.parametrize("env", [
    {},
    {"MODULE4_TEST_DSN": ""},
    {"MODULE4_TEST_DSN": "postgresql://finguard:pw@localhost:5432/finguard_test"},  # CI
    {"MODULE4_TEST_DSN": "host=127.0.0.1 port=55432", "PGDATABASE": "finguard_test", "PGUSER": "finguard"},
])
def test_test_database_is_allowed(env, env_file, monkeypatch):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    db_guard.check_environment(env_file)


def test_fixed_names_are_refused_without_an_env_file(env_file, tmp_path):
    assert db_guard.protected_names(tmp_path / "missing") == {"finguard", "finguard_eval"}
    assert db_guard.protected_names(env_file) == {"finguard", "finguard_eval", "live_db"}


def connection(name):
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = (name,)
    conn.info = SimpleNamespace(host="127.0.0.1", port=5433, user="u")
    return conn


@pytest.mark.parametrize("name", ["finguard", "finguard_eval", "live_db"])
def test_connected_database_is_refused_before_any_write(name, env_file):
    conn = connection(name)
    with pytest.raises(db_guard.OperatingDatabaseError):
        db_guard.check_connection(conn, "service=x", env_file)
    conn.execute.assert_called_once_with("SELECT current_database()")


def test_checked_dsn_is_pinned(env_file):
    pinned = conninfo_to_dict(db_guard.check_connection(connection("t"), "host=127.0.0.1", env_file))
    assert (pinned["dbname"], pinned["host"], str(pinned["port"]), pinned["user"]) == ("t", "127.0.0.1", "5433", "u")


def test_session_start_runs_the_check(env_file, monkeypatch):
    monkeypatch.setenv("MODULE4_TEST_DSN", "dbname=finguard")
    with pytest.raises(pytest.UsageError, match="운영 DB"):
        conftest.pytest_configure(None)


@pytest.mark.parametrize("name", ["finguard", "finguard_eval"])
def test_database_fixture_refuses_before_creating_a_schema(name, env_file, monkeypatch, tmp_path_factory):
    conn = connection(name)
    context = MagicMock()
    context.__enter__.return_value = conn
    context.__exit__.return_value = False
    monkeypatch.setenv("MODULE4_TEST_DSN", "service=x")
    monkeypatch.setattr(conftest.psycopg, "connect", MagicMock(return_value=context))
    with pytest.raises(db_guard.OperatingDatabaseError):
        next(conftest.open_database(tmp_path_factory))
    conn.execute.assert_called_once_with("SELECT current_database()")
