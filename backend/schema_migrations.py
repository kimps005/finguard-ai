"""Apply backend/migrations/*.sql once each, recording applied files in schema_migrations."""

from dataclasses import dataclass
import hashlib
import logging
from pathlib import Path
import re

import psycopg

MIGRATIONS_DIR = Path(__file__).with_name("migrations")

logger = logging.getLogger(__name__)

_FILE_NAME = re.compile(r"^(\d{3})_[a-z0-9_]+\.sql$")
# The runner owns the transaction; a BEGIN/COMMIT inside a file would end it early and break atomicity.
_TRANSACTION_CONTROL = re.compile(
    r"^\s*(?:(?:BEGIN|COMMIT|ROLLBACK)\b[^;\n]*;|START\s+TRANSACTION\b)", re.IGNORECASE | re.MULTILINE)
_LOCK_KEY = "hashtext('finguard.schema_migrations')"


class MigrationError(RuntimeError):
    pass


class MigrationChecksumError(MigrationError):
    pass


@dataclass(frozen=True)
class Migration:
    version: str
    path: Path
    sql: str
    checksum: str


def checksum(text: str) -> str:
    """SHA-256 of the text with CRLF folded to LF, so Windows and Linux checkouts agree."""
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def discover(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    found: list[tuple[int, Migration]] = []
    numbers: dict[int, str] = {}
    for path in directory.iterdir():
        match = _FILE_NAME.match(path.name)
        if not match:
            continue
        number = int(match.group(1))
        version = path.name[:-len(".sql")]
        if number in numbers:
            raise MigrationError(
                f"마이그레이션 번호 {match.group(1)}이(가) 겹칩니다: {numbers[number]}, {version}. "
                "번호는 파일마다 달라야 합니다.")
        numbers[number] = version
        sql = path.read_text(encoding="utf-8")
        if _TRANSACTION_CONTROL.search(sql):
            raise MigrationError(
                f"마이그레이션 {version}에 BEGIN/COMMIT/ROLLBACK이 들어 있습니다. "
                "트랜잭션은 적용 함수가 파일마다 관리하므로 파일에서 지우세요.")
        found.append((number, Migration(version, path, sql, checksum(sql))))
    return [migration for _, migration in sorted(found, key=lambda item: item[0])]


def _column_exists(table: str, column: str, *, nullable_only: bool = False) -> str:
    extra = " AND NOT attnotnull" if nullable_only else ""
    return (f"SELECT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass("
            f"format('%I.%I', current_schema(), '{table}')) AND attname = '{column}' "
            f"AND NOT attisdropped{extra})")


def _table_exists(*tables: str) -> str:
    return " AND ".join(
        f"to_regclass(format('%I.%I', current_schema(), '{table}')) IS NOT NULL" for table in tables)


# Detection SQL for files that older databases got without a history table (initdb or manual runs).
_BASELINE = {
    "001_module1": "SELECT " + _table_exists("stock_master", "overhang_events"),
    "004_module4": "SELECT " + _table_exists("dart_chunks"),
    "005_stock_market": _column_exists("stock_master", "market"),
    "006_price_card_log": "SELECT " + _table_exists("price_card_log"),
    "007_overhang_refixing": _column_exists("overhang_events", "adjustment_uncertain"),
    "008_price_card_two_levels": _column_exists("price_card_log", "ceiling", nullable_only=True),
}


def _baseline(conn: psycopg.Connection, migrations: list[Migration]) -> None:
    """Record files an existing database already has, without running them."""
    for migration in migrations:
        detect = _BASELINE.get(migration.version)
        if detect is None or not conn.execute(detect).fetchone()[0]:
            continue
        conn.execute("INSERT INTO schema_migrations (version, checksum) VALUES (%s, %s)",
                     (migration.version, migration.checksum))
        logger.info("이미 적용된 마이그레이션을 이력에만 기록했습니다: %s", migration.version)


def apply_migrations(conn: psycopg.Connection, directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply files not yet in schema_migrations, each in its own transaction; return the versions run."""
    if not conn.autocommit:
        raise ValueError("마이그레이션 연결은 autocommit=True여야 합니다. 파일마다 트랜잭션을 직접 관리합니다.")
    migrations = discover(directory)
    applied_now: list[str] = []
    conn.execute(f"SELECT pg_advisory_lock({_LOCK_KEY})")
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations ("
                     "version TEXT PRIMARY KEY, "
                     "applied_at TIMESTAMPTZ NOT NULL DEFAULT now(), "
                     "checksum TEXT NOT NULL)")
        history = dict(conn.execute("SELECT version, checksum FROM schema_migrations").fetchall())
        if not history:
            _baseline(conn, migrations)
            history = dict(conn.execute("SELECT version, checksum FROM schema_migrations").fetchall())
        # Verify everything first so an edited old file stops the run before any new file is applied.
        for migration in migrations:
            recorded = history.get(migration.version)
            if recorded is not None and recorded != migration.checksum:
                raise MigrationChecksumError(
                    f"이미 적용한 마이그레이션 {migration.version}의 checksum이 다릅니다. "
                    "적용한 파일은 고치지 말고 새 번호 파일을 추가하세요.")
        for migration in migrations:
            if migration.version in history:
                continue
            with conn.transaction():
                conn.execute(migration.sql)
                conn.execute("INSERT INTO schema_migrations (version, checksum) VALUES (%s, %s)",
                             (migration.version, migration.checksum))
            logger.info("마이그레이션을 적용했습니다: %s", migration.version)
            applied_now.append(migration.version)
    finally:
        conn.execute(f"SELECT pg_advisory_unlock({_LOCK_KEY})")
    return applied_now
