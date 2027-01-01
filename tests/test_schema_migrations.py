"""schema_migrations runner: discovery and checksum without a DB, apply/baseline/rollback against real PostgreSQL."""

from pathlib import Path
import re
import shutil
from unittest.mock import MagicMock
from uuid import uuid4

import psycopg
import pytest

from backend import schema_migrations as sm

ALL = ["001_module1", "004_module4", "005_stock_market",
       "006_price_card_log", "007_overhang_refixing", "008_price_card_two_levels", "009_bot",
       "010_bot_algorithm", "011_bot_c", "012_bot_e", "013_bot_s", "014_bot_m", "015_bot_p", "016_bot_q", "017_bot_r", "018_bot_t"]
LEGACY = ALL[:6]  # Files a database could have before the history table existed.


def test_discover_orders_by_number_and_ignores_other_files(tmp_path):
    (tmp_path / "010_b.sql").write_text("SELECT 1;", encoding="utf-8")
    (tmp_path / "002_a.sql").write_text("SELECT 1;", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    (tmp_path / "Bad_Name.sql").write_text("x", encoding="utf-8")
    assert [m.version for m in sm.discover(tmp_path)] == ["002_a", "010_b"]


def test_duplicate_number_is_rejected(tmp_path):
    (tmp_path / "009_a.sql").write_text("SELECT 1;", encoding="utf-8")
    (tmp_path / "009_b.sql").write_text("SELECT 1;", encoding="utf-8")
    with pytest.raises(sm.MigrationError, match="009"):
        sm.discover(tmp_path)


def test_checksum_ignores_line_endings():
    assert sm.checksum("A;\r\nB;\r\n") == sm.checksum("A;\nB;\n")


@pytest.mark.parametrize("line", ["BEGIN;", "commit;", "ROLLBACK;", "START TRANSACTION;"])
def test_transaction_control_in_file_is_rejected(tmp_path, line):
    (tmp_path / "009_tx.sql").write_text(f"{line}\nSELECT 1;\n", encoding="utf-8")
    with pytest.raises(sm.MigrationError, match="009_tx"):
        sm.discover(tmp_path)


def test_repository_migrations_are_discoverable():
    assert [m.version for m in sm.discover()][:len(ALL)] == ALL


def test_every_caller_uses_the_shared_runner():
    root = Path(__file__).resolve().parents[1]
    for rel in ["backend/dart_etl.py", "scripts/build_retrieval_eval.py", "tests/conftest.py"]:
        text = (root / rel).read_text(encoding="utf-8")
        assert "apply_migrations" in text, rel
        assert not re.search(r"\d{3}_\w+\.sql", text), rel  # no hardcoded file names


def test_compose_has_no_initdb_mounts():
    text = (Path(__file__).resolve().parents[1] / "docker-compose.yml").read_text(encoding="utf-8")
    assert "docker-entrypoint-initdb.d" not in text


def test_non_autocommit_connection_is_rejected():
    with pytest.raises(ValueError):
        sm.apply_migrations(MagicMock(autocommit=False))


@pytest.fixture
def schema_conn(database):
    """A fresh empty schema per test; the base schema stays on the path so the vector type resolves."""
    dsn, base_schema = database
    schema = "mig_" + uuid4().hex
    with psycopg.connect(dsn, autocommit=True, prepare_threshold=None) as conn:
        conn.execute(f"CREATE SCHEMA {schema}")
        try:
            conn.execute(f"SET search_path TO {schema}, {base_schema}, public")
            yield conn
        finally:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")


def copy_migrations(tmp_path: Path) -> Path:
    target = tmp_path / "migrations"
    shutil.copytree(sm.MIGRATIONS_DIR, target)
    return target


def run_raw(conn, directory: Path, *versions: str) -> None:
    """Run file bodies without any history, as the old initdb mount or a manual psql run did."""
    for version in versions:
        conn.execute((directory / f"{version}.sql").read_text(encoding="utf-8"))


def regclass_exists(conn, name: str) -> bool:
    return conn.execute("SELECT to_regclass(format('%%I.%%I', current_schema(), %s::text)) IS NOT NULL",
                        (name,)).fetchone()[0]


def history(conn) -> dict:
    return {v: (a, c) for v, a, c in conn.execute(
        "SELECT version, applied_at, checksum FROM schema_migrations").fetchall()}


def test_empty_schema_gets_every_file(schema_conn, tmp_path):
    d = copy_migrations(tmp_path)
    assert sm.apply_migrations(schema_conn, d) == ALL
    rows = dict(schema_conn.execute("SELECT version, checksum FROM schema_migrations").fetchall())
    assert rows == {m.version: m.checksum for m in sm.discover(d)}
    # The schema invariant is alive in the real database.
    assert schema_conn.execute(
        "SELECT indnullsnotdistinct FROM pg_index WHERE indexrelid = to_regclass("
        "format('%I.uq_overhang_event', current_schema()))").fetchone()[0] is True


def test_second_run_changes_nothing(schema_conn, tmp_path):
    d = copy_migrations(tmp_path)
    sm.apply_migrations(schema_conn, d)
    before = history(schema_conn)
    assert sm.apply_migrations(schema_conn, d) == []
    assert history(schema_conn) == before


def test_changed_checksum_stops_before_applying(schema_conn, tmp_path):
    d = copy_migrations(tmp_path)
    sm.apply_migrations(schema_conn, d)
    with (d / "006_price_card_log.sql").open("a", encoding="utf-8") as f:
        f.write("-- edited\n")
    (d / "099_new.sql").write_text("CREATE TABLE mig_new (id int);", encoding="utf-8")
    with pytest.raises(sm.MigrationChecksumError, match="006_price_card_log"):
        sm.apply_migrations(schema_conn, d)
    assert not regclass_exists(schema_conn, "mig_new")
    assert "099_new" not in history(schema_conn)


def test_failed_file_rolls_back(schema_conn, tmp_path):
    d = copy_migrations(tmp_path)
    sm.apply_migrations(schema_conn, d)
    bad = d / "099_bad.sql"
    bad.write_text("CREATE TABLE mig_bad (id int);\nSELECT 1/0;\n", encoding="utf-8")
    with pytest.raises(psycopg.errors.DivisionByZero):
        sm.apply_migrations(schema_conn, d)
    assert not regclass_exists(schema_conn, "mig_bad")
    assert "099_bad" not in history(schema_conn)
    # The connection and the advisory lock are usable again.
    bad.unlink()
    assert sm.apply_migrations(schema_conn, d) == []


def test_legacy_db_is_baselined_without_reapplying(schema_conn, tmp_path):
    d = copy_migrations(tmp_path)
    run_raw(schema_conn, d, *LEGACY)
    assert sm.apply_migrations(schema_conn, d) == ["009_bot", "010_bot_algorithm", "011_bot_c", "012_bot_e", "013_bot_s", "014_bot_m", "015_bot_p", "016_bot_q", "017_bot_r", "018_bot_t"]  # 001 is not idempotent, so a rerun would fail
    assert sorted(history(schema_conn)) == sorted(ALL)


def test_initdb_volume_gets_only_missing_files(schema_conn, tmp_path):
    d = copy_migrations(tmp_path)
    # The current 001 already has stock_master.market, so 005 would be detected as applied.
    # Dropping it after 001 reproduces the old initdb volume exactly.
    run_raw(schema_conn, d, "001_module1")
    schema_conn.execute("ALTER TABLE stock_master DROP COLUMN market")
    run_raw(schema_conn, d, "004_module4", "006_price_card_log", "007_overhang_refixing")
    assert sm.apply_migrations(schema_conn, d) == ["005_stock_market", "008_price_card_two_levels", "009_bot", "010_bot_algorithm", "011_bot_c", "012_bot_e", "013_bot_s", "014_bot_m", "015_bot_p", "016_bot_q", "017_bot_r", "018_bot_t"]
    assert sorted(history(schema_conn)) == sorted(ALL)
    nullable = schema_conn.execute(
        "SELECT NOT attnotnull FROM pg_attribute WHERE attrelid = to_regclass("
        "format('%I.price_card_log', current_schema())) AND attname = 'ceiling'").fetchone()[0]
    assert nullable is True
