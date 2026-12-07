# 마이그레이션 버전 관리 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `backend/migrations/*.sql`을 번호순으로 찾아, 아직 적용하지 않은 파일만 파일별 트랜잭션으로 적용하고 `schema_migrations`에 이력을 남기는 공통 함수 하나로 모든 적용 경로를 모은다.

**Architecture:** 새 모듈 `backend/schema_migrations.py`가 파일 탐색·checksum·baseline·적용을 맡는다. `dart_etl.migrate()`(백엔드 `start.sh`와 `scripts/dev.py`가 부름), `scripts/build_retrieval_eval.py`, `tests/conftest.py`가 이 함수를 쓴다. `docker-compose.yml`의 initdb 마운트는 없앤다(사용자 결정: 백엔드 시작 전 적용 하나로 모은다).

**Tech Stack:** Python 3.11, psycopg 3(동기), PostgreSQL 15 + pgvector, pytest(`db` 마커).

**Spec:** 이 계획 문서 자체가 명세다(상위 세션의 작업 지시). 스키마 내용은 바꾸지 않는다. `overhang_events`의 `UNIQUE NULLS NOT DISTINCT` 복합키와 `stock_master`의 crno 기반 우선주 corp_code 전파를 그대로 유지한다.

## Global Constraints

- Windows의 Python은 `.venv\Scripts\python.exe`만 쓴다. `pip.exe`와 `initdb`는 app control 정책으로 막혀 있다.
- DB 테스트는 버려도 되는 pgvector 컨테이너(`MODULE4_TEST_DSN`)에서만 돌린다. `finguard`·`finguard_eval` DB에는 절대 연결하지 않는다(`tests/db_guard.py`가 막는다).
- 완료 기준: `.venv\Scripts\python.exe -m pytest -q -m "not gpu"`가 통과한다. CI의 `backend-db` 작업(`-m "db and not gpu"`)이 통과한다.
- 이력 테이블: `schema_migrations(version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now(), checksum TEXT NOT NULL)`.
- 사용자에게 보이는 오류 메시지·문서·커밋은 한국어로 쓴다. 커밋 본문은 [문제]/[해결]/[검증] 형식이고 끝에 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`를 붙인다.
- 다른 세션이 `009_*.sql`을 추가할 수 있다. 이 작업은 새 마이그레이션 파일을 만들지 않는다.

## 설계 결정

- **version**: 파일 이름에서 `.sql`을 뺀 값(`"005_stock_market"`). 번호만 쓰면 병렬 세션이 같은 번호를 만들 때 이력이 섞이므로 이름 전체를 쓴다. 정렬은 앞 세 자리 숫자로 하고, 같은 번호가 둘이면 오류를 낸다.
- **탐색**: 이름이 `^\d{3}_[a-z0-9_]+\.sql$`인 파일만 잡는다. 다른 파일은 무시한다.
- **checksum**: 파일 텍스트를 UTF-8로 읽어 `\r\n`을 `\n`으로 바꾼 뒤 SHA-256 hex. Windows(`dev.py`)와 Linux 컨테이너가 같은 DB에 적용하므로 줄바꿈 차이로 checksum이 달라지면 안 된다.
- **파일별 트랜잭션**: 연결은 `autocommit=True`여야 한다(아니면 `ValueError`). 파일마다 `with conn.transaction():` 안에서 SQL 본문과 이력 INSERT를 함께 실행한다. 그래서 001·004 파일 안의 `BEGIN;`·`COMMIT;` 줄을 지운다(남아 있으면 안쪽 COMMIT이 바깥 트랜잭션을 끝내 원자성이 깨진다). 스키마 내용은 그대로다. 탐색 단계에서 줄 맨 앞의 `BEGIN`/`COMMIT`/`ROLLBACK`/`START TRANSACTION` 문을 찾으면 `MigrationError`를 낸다.
- **검증 먼저**: 무엇이든 적용하기 전에 이력에 있는 모든 version의 checksum을 현재 파일과 대조한다. 하나라도 다르면 `MigrationChecksumError`를 내고 아무것도 적용하지 않는다. 이력에는 있는데 파일이 없는 version은 무시한다.
- **동시 실행**: 적용 전체를 `pg_advisory_lock(hashtext('finguard.schema_migrations'))`로 감싸고 `finally`에서 unlock한다(도커 백엔드와 `dev.py`가 동시에 돌 때).
- **스키마 범위**: 이력 테이블과 baseline 감지는 모두 `current_schema()` 기준이다. 테스트는 스키마를 따로 만들어 `search_path`를 바꿔 쓰므로, `to_regclass`에 `current_schema()`로 한정한 이름을 넘긴다.
- **baseline**(이력 테이블이 비어 있을 때 한 번): 001~008이 이미 적용된 기존 DB는 이력이 없다. 이력이 비어 있으면 아래 감지 SQL을 version마다 돌려 참이면 현재 checksum으로 이력에 기록하고(적용은 하지 않음), 나머지는 평소대로 적용한다. 빈 DB에서는 모두 거짓이라 전부 적용된다. initdb로 001·004·006·007만 들어간 기존 도커 볼륨에서는 그 넷을 기록하고 005·008만 적용한다. 감지 SQL이 없는 version(009 이후)은 baseline 대상이 아니다. baseline으로 기록한 version은 `logging.info`로 남긴다.

| version | 감지 조건 (`current_schema()` 안에서) |
|---|---|
| `001_module1` | `stock_master`와 `overhang_events` 테이블이 모두 있다 |
| `004_module4` | `dart_chunks` 테이블이 있다 |
| `005_stock_market` | `stock_master.market` 컬럼이 있다 |
| `006_price_card_log` | `price_card_log` 테이블이 있다 |
| `007_overhang_refixing` | `overhang_events.adjustment_uncertain` 컬럼이 있다 |
| `008_price_card_two_levels` | `price_card_log.ceiling` 컬럼이 NULL 허용이다 |

컬럼 감지는 `pg_attribute`에서 `attrelid = to_regclass(format('%I.%I', current_schema(), '<table>'))`, `attname`, `NOT attisdropped`로 한다.

- **`scripts/eval_ragas.py`는 바꾸지 않는다.** 이 스크립트는 벤치마크마다 임시 스키마를 만들고 `dart_chunks`(004)만 만든 뒤 스키마를 통째로 지운다. 전체 마이그레이션을 그 스키마에 적용하면 빈 `stock_master` 등이 `PGOPTIONS` search_path로 public 테이블을 가리게 된다. 이력도 스키마와 함께 사라지므로 이력 관리 대상이 아니다. 004에서 `BEGIN;`/`COMMIT;`을 지워도 autocommit 연결에서 그대로 동작한다.
- **`scripts/dev.py`도 바꾸지 않는다.** 이미 `python -m backend.dart_etl --migrate`를 부르므로 Task 2에서 `dart_etl.migrate()`를 바꾸면 따라온다.

## Review Focus

1. 기존 운영 DB(001~008 적용, 이력 없음)에서 첫 실행 → 아무 SQL도 다시 실행하지 않고 이력 6행만 생긴다. (Task 1 `test_legacy_db_is_baselined_without_reapplying`)
2. initdb로 001·004·006·007만 적용된 도커 볼륨 → 005·008만 적용된다. (Task 1 `test_initdb_volume_gets_only_missing_files`)
3. Windows에서 CRLF로 체크아웃한 파일과 Linux의 LF 파일 → checksum이 같다. (Task 1 `test_checksum_ignores_line_endings`)
4. 적용 도중 SQL 오류 → 그 파일의 변경과 이력이 모두 롤백된다. (Task 1 `test_failed_file_rolls_back`)
5. 이미 적용한 파일을 고쳤는데 새 파일도 함께 추가된 경우 → 오류를 내고 새 파일도 적용하지 않는다. (Task 1 `test_changed_checksum_stops_before_applying`)

---

### Task 1: 공통 마이그레이션 함수와 테스트

**Files:**
- Create: `backend/schema_migrations.py`
- Create: `tests/test_schema_migrations.py`
- Modify: `backend/migrations/001_module1.sql` (첫 줄 `BEGIN;`과 끝 줄 `COMMIT;` 및 그 앞뒤 빈 줄만 삭제)
- Modify: `backend/migrations/004_module4.sql` (같음)

**Interfaces:**
- Produces:
  - `MIGRATIONS_DIR: Path` = `Path(__file__).with_name("migrations")`
  - `class MigrationError(RuntimeError)`, `class MigrationChecksumError(MigrationError)`
  - `@dataclass(frozen=True) class Migration: version: str; path: Path; sql: str; checksum: str`
  - `def checksum(text: str) -> str`
  - `def discover(directory: Path = MIGRATIONS_DIR) -> list[Migration]`
  - `def apply_migrations(conn: psycopg.Connection, directory: Path = MIGRATIONS_DIR) -> list[str]` — 이번 호출에서 실제로 실행한 version 목록(번호순)을 돌려준다. baseline으로 기록만 한 version은 포함하지 않는다.

- [ ] **Step 1: DB 없이 도는 테스트를 쓴다** (`tests/test_schema_migrations.py`, `tmp_path`에 파일을 만든다)

```python
def test_discover_orders_by_number_and_ignores_other_files(tmp_path):
    (tmp_path / "010_b.sql").write_text("SELECT 1;", encoding="utf-8")
    (tmp_path / "002_a.sql").write_text("SELECT 1;", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    assert [m.version for m in sm.discover(tmp_path)] == ["002_a", "010_b"]

def test_duplicate_number_is_rejected(tmp_path):  # 009_a.sql, 009_b.sql → pytest.raises(sm.MigrationError)

def test_checksum_ignores_line_endings():
    assert sm.checksum("A;\r\nB;\r\n") == sm.checksum("A;\nB;\n")

@pytest.mark.parametrize("line", ["BEGIN;", "commit;", "ROLLBACK;", "START TRANSACTION;"])
def test_transaction_control_in_file_is_rejected(tmp_path, line):  # discover → MigrationError

def test_repository_migrations_are_discoverable():
    assert [m.version for m in sm.discover()][:6] == [
        "001_module1", "004_module4", "005_stock_market",
        "006_price_card_log", "007_overhang_refixing", "008_price_card_two_levels"]

def test_non_autocommit_connection_is_rejected():  # MagicMock(autocommit=False) → ValueError
```

- [ ] **Step 2: DB 테스트를 쓴다.** 픽스처 `schema_conn(database)`는 `database`(conftest, `db` 마커가 자동으로 붙음)에서 `(dsn, base_schema)`를 받아 `psycopg.connect(dsn, autocommit=True, prepare_threshold=None)`로 연결하고, 새 스키마 `"mig_" + uuid4().hex`를 만들어 `SET search_path TO {new}, {base_schema}, public`을 실행한 뒤 연결을 넘기고, 끝나면 `DROP SCHEMA {new} CASCADE`한다. (`vector` 확장은 conftest가 base 스키마에 이미 만들었으므로 base 스키마를 search_path에 둬야 `vector` 타입이 보인다.) 헬퍼 `copy_migrations(tmp_path) -> Path`는 저장소 마이그레이션을 `tmp_path`로 복사한다. 헬퍼 `run_raw(conn, *names)`는 이력 없이 파일 본문을 그대로 실행한다(옛 DB 흉내).

```python
ALL = ["001_module1", "004_module4", "005_stock_market",
       "006_price_card_log", "007_overhang_refixing", "008_price_card_two_levels"]

def test_empty_schema_gets_every_file(schema_conn, tmp_path):
    d = copy_migrations(tmp_path)
    assert sm.apply_migrations(schema_conn, d) == ALL
    rows = dict(schema_conn.execute("SELECT version, checksum FROM schema_migrations").fetchall())
    assert rows == {m.version: m.checksum for m in sm.discover(d)}
    # 스키마 불변 규칙이 실제 DB에 살아 있다
    assert schema_conn.execute("SELECT indnullsnotdistinct FROM pg_index WHERE indexrelid = to_regclass("
                               "format('%I.uq_overhang_event', current_schema()))").fetchone()[0] is True

def test_second_run_changes_nothing(schema_conn, tmp_path):
    # 두 번째 호출은 [] 반환, applied_at·checksum 전부 그대로

def test_changed_checksum_stops_before_applying(schema_conn, tmp_path):
    # 적용 후 006 복사본 끝에 "-- edited\n" 추가, 009_new.sql("CREATE TABLE mig_new (id int);") 추가
    # → pytest.raises(sm.MigrationChecksumError, match="006_price_card_log")
    # → to_regclass(current_schema()||'.mig_new') IS NULL, 이력에 009_new 없음

def test_failed_file_rolls_back(schema_conn, tmp_path):
    # 적용 후 009_bad.sql = "CREATE TABLE mig_bad (id int);\nSELECT 1/0;\n"
    # → pytest.raises(psycopg.errors.DivisionByZero); mig_bad 없음; 이력에 009_bad 없음
    # → 연결이 계속 쓸 수 있다: 다음 apply_migrations(copy without 009_bad) == []

def test_legacy_db_is_baselined_without_reapplying(schema_conn, tmp_path):
    d = copy_migrations(tmp_path)
    run_raw(schema_conn, d, *ALL)
    assert sm.apply_migrations(schema_conn, d) == []   # 001은 멱등이 아니므로 재실행하면 실패한다
    assert sorted(v for (v,) in schema_conn.execute("SELECT version FROM schema_migrations")) == ALL

def test_initdb_volume_gets_only_missing_files(schema_conn, tmp_path):
    d = copy_migrations(tmp_path)
    # 옛 001에는 market이 있으므로 005 감지는 참이 된다. 옛 initdb 볼륨을 정확히 흉내 내려고
    # 001 실행 뒤 market 컬럼을 지운다.
    run_raw(schema_conn, d, "001_module1"); schema_conn.execute("ALTER TABLE stock_master DROP COLUMN market")
    run_raw(schema_conn, d, "004_module4", "006_price_card_log", "007_overhang_refixing")
    assert sm.apply_migrations(schema_conn, d) == ["005_stock_market", "008_price_card_two_levels"]
    # price_card_log.ceiling이 NULL 허용이 됐다
```

- [ ] **Step 3: 테스트가 실패하는지 본다**

Run: `.venv\Scripts\python.exe -m pytest tests/test_schema_migrations.py -q`
Expected: `ModuleNotFoundError: backend.schema_migrations`로 수집 실패.

- [ ] **Step 4: `backend/schema_migrations.py`를 구현하고 001·004에서 `BEGIN;`/`COMMIT;`을 지운다.** 위 "설계 결정"을 그대로 따른다. `apply_migrations` 순서: autocommit 확인 → advisory lock → `CREATE TABLE IF NOT EXISTS schema_migrations ...` → 이력 읽기 → 비어 있으면 baseline → checksum 전체 대조 → 미적용 파일을 번호순으로 `with conn.transaction(): conn.execute(sql); conn.execute("INSERT INTO schema_migrations (version, checksum) VALUES (%s, %s)", ...)` → unlock. 적용한 version마다 `logging.info`. 오류 메시지 예: `"이미 적용한 마이그레이션 006_price_card_log의 checksum이 다릅니다. 적용한 파일은 고치지 말고 새 번호 파일을 추가하세요."`

- [ ] **Step 5: 테스트가 통과하는지 본다**

Run: `$env:MODULE4_TEST_DSN="postgresql://postgres:<pw>@127.0.0.1:<port>/finguard_mig_test"; .venv\Scripts\python.exe -m pytest tests/test_schema_migrations.py tests/test_module1_schema.py -q`
Expected: 모두 통과(DB 테스트 skip 없음).

- [ ] **Step 6: 커밋** — `feat(migrations): schema_migrations 이력으로 미적용 파일만 적용하는 공통 함수를 만든다`

### Task 2: 모든 적용 경로를 공통 함수로 바꾸고 initdb 마운트를 없앤다

**Files:**
- Modify: `backend/dart_etl.py:520-525` — `migrate()`는 `with psycopg.connect(autocommit=True) as conn: schema_migrations.apply_migrations(conn)`만 한다.
- Modify: `scripts/build_retrieval_eval.py` — `MIGRATIONS` 상수와 001 특례 루프를 지우고 `create_database`에서 `apply_migrations(conn)`을 부른다.
- Modify: `tests/conftest.py` — `MIGRATIONS` 상수와 파일 목록 루프(004 두 번 포함)를 `apply_migrations(conn)` 한 줄로 바꾼다. 주석은 "재실행 멱등성은 tests/test_schema_migrations.py가 확인한다"로 고친다.
- Modify: `docker-compose.yml` — db 서비스의 `/docker-entrypoint-initdb.d` 마운트 4줄을 지운다. 그 자리에 한 줄 주석: 스키마는 백엔드 `start.sh`(또는 `scripts/dev.py`)가 서버 시작 전에 `backend.schema_migrations`로 적용한다.
- Modify: `backend/start.sh` — 첫 주석을 "미적용 마이그레이션만 적용한다(schema_migrations 이력)."로 고친다.
- Modify: `README.md:219` — 마이그레이션 디렉터리 설명을 001·004~008 전체와 `schema_migrations` 이력으로 고치고, 프로젝트 구조 표에 `schema_migrations.py` 한 줄을 넣는다. 적절한 곳(로컬 실행 절)에 짧은 문단: 새 스키마 변경은 다음 번호 파일로 추가하고 적용한 파일은 고치지 않는다, 기존 DB는 첫 실행 때 baseline으로 이력이 채워진다.

**Interfaces:**
- Consumes: `backend.schema_migrations.apply_migrations(conn, directory=MIGRATIONS_DIR) -> list[str]`

- [ ] **Step 1: 실패하는 테스트를 쓴다** (`tests/test_schema_migrations.py`에 추가)

```python
def test_every_caller_uses_the_shared_runner():
    root = Path(__file__).resolve().parents[1]
    for rel in ["backend/dart_etl.py", "scripts/build_retrieval_eval.py", "tests/conftest.py"]:
        text = (root / rel).read_text(encoding="utf-8")
        assert "apply_migrations" in text, rel
        assert not re.search(r"\d{3}_\w+\.sql", text), rel   # 파일 이름 하드코딩 금지

def test_compose_has_no_initdb_mounts():
    text = (Path(__file__).resolve().parents[1] / "docker-compose.yml").read_text(encoding="utf-8")
    assert "docker-entrypoint-initdb.d" not in text
```

- [ ] **Step 2: 실패를 확인한다** — `.venv\Scripts\python.exe -m pytest tests/test_schema_migrations.py -q -k "caller or compose"` → 2 failed.
- [ ] **Step 3: 위 파일들을 고친다.**
- [ ] **Step 4: 전체 테스트** — `MODULE4_TEST_DSN`을 일회용 컨테이너로 두고 `.venv\Scripts\python.exe -m pytest -q -m "not gpu"` → 전부 통과, DB 테스트 skip 없음.
- [ ] **Step 5: 커밋** — `refactor(migrations): 마이그레이션 적용 경로를 공통 함수 하나로 모으고 initdb 마운트를 없앤다`
