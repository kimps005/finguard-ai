"""Refuse to run tests against the operating database (POSTGRES_DB, finguard) or the evaluation one."""

import os
from pathlib import Path

from psycopg.conninfo import conninfo_to_dict, make_conninfo

from scripts.dev import parse_env_file

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


class OperatingDatabaseError(RuntimeError):
    pass


def protected_names(env_file=ENV_FILE) -> set[str]:
    names = {"finguard", "finguard_eval", os.getenv("POSTGRES_DB")}
    if env_file.exists():
        names.add(parse_env_file(env_file).get("POSTGRES_DB"))
    return names - {None, ""}


def refuse(name, where, env_file=ENV_FILE):
    if name in protected_names(env_file):
        raise OperatingDatabaseError(
            f"테스트를 거부합니다: {where}의 DB '{name}'은(는) 운영 DB 또는 평가 DB입니다. "
            "이름이 다른 테스트 전용 DB를 MODULE4_TEST_DSN의 dbname에 지정하고 PGDATABASE·PGUSER를 비우세요.")


def check_environment(env_file=ENV_FILE):
    """Before anything connects: the test DSN, and the libpq default that unmocked code would use."""
    default = os.getenv("PGDATABASE") or os.getenv("PGUSER")  # libpq falls back to the user name
    refuse(default, "환경변수 PGDATABASE/PGUSER", env_file)
    dsn = os.getenv("MODULE4_TEST_DSN")
    if dsn:
        parts = conninfo_to_dict(dsn)
        name = parts.get("dbname") or os.getenv("PGDATABASE") or parts.get("user") or os.getenv("PGUSER")
        refuse(name, "MODULE4_TEST_DSN", env_file)


def check_connection(conn, dsn, env_file=None) -> str:
    """Ask the server which database this is (PGSERVICE etc. included) and return the DSN pinned to it.

    Pinning keeps later connections on the checked database even if a test changes PGDATABASE.
    """
    name = conn.execute("SELECT current_database()").fetchone()[0]
    refuse(name, "연결된 서버", env_file or ENV_FILE)
    info = conn.info
    return make_conninfo(dsn, dbname=name, host=info.host, port=info.port, user=info.user)
