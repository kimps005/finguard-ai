"""Build the issuer-scoped retrieval benchmark corpus from real OpenDART filings.

  receipts  list every filing the service's ETL would see for each issuer and period
            (OpenDART list.json with corp_code and dates, no type filter) and write
            data/eval/retrieval_receipts.json
  fetch     download each receipt's document.xml into data/eval/raw/ (git-ignored) and
            record whether the service chunker can read it
  ingest    create a separate evaluation database, apply the migrations and run the
            service's DartETL._ingest offline: list.json comes from the receipts file,
            document.xml from raw/. The operating database is never touched.
  stats     print chunk counts per issuer search scope

The DART key is read from the environment or .env and never printed.
"""

import argparse
import asyncio
from collections import Counter
from datetime import date
import json
import os
from pathlib import Path
import sys
import time
from zipfile import BadZipFile, is_zipfile

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "data" / "eval"
RAW = EVAL / "raw"
RECEIPTS = EVAL / "retrieval_receipts.json"
DART_API = "https://opendart.fss.or.kr/api/"
START, END = date(2026, 8, 1), date(2026, 11, 27)
EVAL_DB = "finguard_eval"
MIGRATIONS = ["001_module1.sql", "004_module4.sql", "005_stock_market.sql", "006_price_card_log.sql",
              "007_overhang_refixing.sql", "008_price_card_two_levels.sql"]

# The 47 filings approved for question writing. Every other filing in scope is a distractor.
TARGETS = {
    "00398701": {"20261119000274": "CB", "20261119000285": "CB", "20261126000724": "CB",
                 "20261126000731": "CB", "20260917800658": "SUPPLY", "20261105800489": "EARNINGS"},
    "01412725": {"20261013000355": "CB", "20261013000372": "BW", "20260915800271": "SUPPLY",
                 "20261127800155": "SUPPLY", "20261028800429": "EARNINGS"},
    "01095722": {"20261126000689": "CB", "20261126000721": "BW", "20261103900445": "EARNINGS"},
    "00877059": {"20260828000001": "RIGHTS", "20260910800388": "SUPPLY", "20261002800830": "SUPPLY",
                 "20261103800043": "SUPPLY", "20261021800344": "EARNINGS"},
    "00124540": {"20260917800057": "SUPPLY", "20261013800134": "SUPPLY", "20261030800384": "SUPPLY",
                 "20261123800132": "SUPPLY", "20261027800048": "EARNINGS"},
    "00618410": {"20260911000600": "RIGHTS", "20261002000524": "RIGHTS", "20261015000184": "RIGHTS",
                 "20260911000607": "CB", "20261001900530": "MAJOR_HOLDER"},
    "00787057": {"20261001900577": "MAJOR_HOLDER", "20261028900680": "MAJOR_HOLDER",
                 "20261014000405": "RIGHTS", "20261022000365": "CB"},
    "00103547": {"20261117000256": "RIGHTS", "20261117000259": "CB", "20261125900782": "MAJOR_HOLDER"},
    "01440153": {"20260824000320": "RIGHTS", "20260824000329": "CB", "20260915900649": "MAJOR_HOLDER",
                 "20260918900615": "SUPPLY"},
    "00138279": {"20261001800285": "MAJOR_HOLDER", "20261020800241": "SUPPLY", "20261102800404": "EARNINGS"},
    "00164830": {"20261028800208": "EARNINGS", "20261028800202": "EARNINGS", "20261020800226": "SUPPLY",
                 "20261020800229": "SUPPLY"},
}


def dotenv() -> dict[str, str]:
    path = ROOT / ".env"
    if not path.exists():
        return {}
    pairs = (line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines()
             if "=" in line and not line.lstrip().startswith("#"))
    return {k.strip(): v.strip().strip('"').strip("'") for k, v in pairs}


def api_key() -> str:
    key = os.getenv("DART_API_KEY") or dotenv().get("DART_API_KEY")
    if not key:
        raise SystemExit("DART_API_KEY가 환경변수나 .env에 없습니다.")
    return key


def dart_get(client, endpoint, **params):
    for attempt in range(3):
        try:
            response = client.get(DART_API + endpoint, params={"crtfc_key": api_key(), **params}, timeout=60)
            response.raise_for_status()
            return response
        except httpx.HTTPError as exc:
            # Never echo the request URL: it carries the key.
            error = type(exc).__name__
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"DART {endpoint} 요청 실패 ({error})")


def load_receipts() -> dict:
    return json.loads(RECEIPTS.read_text(encoding="utf-8"))


def save_receipts(data: dict) -> None:
    RECEIPTS.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def cmd_receipts(_args):
    issuers = {}
    with httpx.Client() as client:
        for corp_code, targets in TARGETS.items():
            rows, page = [], 1
            while True:
                payload = dart_get(client, "list.json", corp_code=corp_code, bgn_de=START.strftime("%Y%m%d"),
                                   end_de=END.strftime("%Y%m%d"), page_no=page, page_count=100).json()
                if payload["status"] == "013":
                    break
                if payload["status"] != "000":
                    raise RuntimeError(f"list.json status {payload['status']} for {corp_code}")
                rows += payload["list"]
                if page >= int(payload["total_page"]):
                    break
                page += 1
                time.sleep(0.2)
            listed = {row["rcept_no"] for row in rows}
            if missing := set(targets) - listed:
                raise RuntimeError(f"{corp_code} 범위에 승인된 공시가 없습니다: {sorted(missing)}")
            issuers[corp_code] = {
                "corp_name": rows[0]["corp_name"], "stock_code": rows[0]["stock_code"],
                # Keep list.json's order and fields: the offline ETL replays them verbatim.
                "filings": [{**{k: row[k] for k in ("corp_code", "corp_name", "stock_code", "corp_cls",
                                                    "report_nm", "rcept_no", "flr_nm", "rcept_dt", "rm")},
                             "role": "target" if row["rcept_no"] in targets else "distractor",
                             "eval_type": targets.get(row["rcept_no"])} for row in rows],
            }
            print(f"{corp_code} {issuers[corp_code]['corp_name']}: {len(rows)}건")
    save_receipts({"source": "OpenDART list.json (corp_code, bgn_de, end_de; 유형 필터 없음 = dart_etl._ingest와 동일)",
                   "period": [START.isoformat(), END.isoformat()], "issuers": issuers})


def readable(path: Path) -> str | None:
    """None if the service chunker can index the archive, else the reason it would fail."""
    from backend.dart_etl import _document_chunks

    if not is_zipfile(path):
        return "zip 아님: " + path.read_bytes()[:200].decode("utf-8", "replace").replace("\n", " ")
    try:
        _document_chunks(path.read_bytes())
    except (BadZipFile, ValueError) as exc:
        return f"{type(exc).__name__}: {exc}"
    return None


def cmd_fetch(args):
    import warnings
    from bs4 import XMLParsedAsHTMLWarning
    warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

    data = load_receipts()
    RAW.mkdir(parents=True, exist_ok=True)
    downloaded = 0
    with httpx.Client() as client:
        for issuer in data["issuers"].values():
            for filing in issuer["filings"]:
                path = RAW / f"{filing['rcept_no']}.zip"
                if args.force or not path.exists():
                    path.write_bytes(dart_get(client, "document.xml", rcept_no=filing["rcept_no"]).content)
                    downloaded += 1
                    time.sleep(0.2)
                reason = readable(path)
                filing["ingestable"] = reason is None
                filing.pop("skip_reason", None)
                if reason:
                    filing["skip_reason"] = reason
    save_receipts(data)
    skipped = [(f["rcept_no"], f["report_nm"], f["skip_reason"]) for i in data["issuers"].values()
               for f in i["filings"] if not f["ingestable"]]
    print(f"새로 받은 원문 {downloaded}건, 서비스 청커가 읽지 못하는 원문 {len(skipped)}건")
    for row in skipped:
        print("  ", *row)


def pg_env(database: str) -> dict[str, str]:
    env = dotenv()
    values = {"PGHOST": env.get("PGHOST", "127.0.0.1"), "PGPORT": env.get("PGPORT", "5432"),
              "PGUSER": env.get("POSTGRES_USER", ""), "PGPASSWORD": env.get("POSTGRES_PASSWORD", "")}
    values = {k: os.environ.get(k, v) for k, v in values.items()}
    # .env first: ingest points PGDATABASE at the eval DB before stats runs in the same process.
    operating = env.get("POSTGRES_DB") or os.environ.get("PGDATABASE")
    if database == operating:
        raise SystemExit("평가용 DB 이름이 운영 DB와 같습니다.")
    return {**values, "PGDATABASE": database, "_ADMIN_DB": operating or "postgres"}


def create_database(env):
    with psycopg.connect(host=env["PGHOST"], port=env["PGPORT"], user=env["PGUSER"], password=env["PGPASSWORD"],
                         dbname=env["_ADMIN_DB"], autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (env["PGDATABASE"],)).fetchone():
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(env["PGDATABASE"])))
    os.environ.update({k: v for k, v in env.items() if not k.startswith("_")})
    with psycopg.connect(autocommit=True) as conn:
        for name in MIGRATIONS:
            # 001 is not idempotent; 004-006 are (conftest applies 004 twice).
            if name == "001_module1.sql" and conn.execute("SELECT to_regclass('stock_master')").fetchone()[0]:
                continue
            conn.execute((ROOT / "backend" / "migrations" / name).read_text(encoding="utf-8"))


def offline_transport(data: dict) -> httpx.MockTransport:
    by_corp = {c: [f for f in i["filings"] if f["ingestable"]] for c, i in data["issuers"].items()}

    def handle(request: httpx.Request) -> httpx.Response:
        endpoint = request.url.path.rsplit("/", 1)[-1]
        params = request.url.params
        if endpoint == "list.json":
            rows = [{k: v for k, v in f.items() if k not in ("role", "eval_type", "ingestable", "skip_reason")}
                    for f in by_corp[params["corp_code"]]]
            return httpx.Response(200, json={"status": "000", "total_page": 1, "list": rows})
        if endpoint == "document.xml":
            return httpx.Response(200, content=(RAW / f"{params['rcept_no']}.zip").read_bytes())
        # CB/BW/EB decision endpoints only feed overhang_events, which retrieval never reads.
        return httpx.Response(200, json={"status": "013", "message": "offline"})

    return httpx.MockTransport(handle)


async def ingest(data):
    from backend import dart_rag
    from backend.dart_etl import DartETL

    start, end = (date.fromisoformat(d) for d in data["period"])
    async with httpx.AsyncClient(transport=offline_transport(data)) as http:
        etl = DartETL(redis=None, http=http, api_key="offline")
        await dart_rag.warm_up()
        for corp_code, issuer in data["issuers"].items():
            began = time.perf_counter()
            # The production path below the Redis lock and stock_master lookup in ingest_stock.
            await etl._ingest(corp_code, start, end)
            print(f"{corp_code} {issuer['corp_name']}: {time.perf_counter() - began:.0f}s", flush=True)


def cmd_ingest(args):
    import warnings
    from bs4 import XMLParsedAsHTMLWarning
    warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

    data = load_receipts()
    if any("ingestable" not in f for i in data["issuers"].values() for f in i["filings"]):
        raise SystemExit("먼저 fetch를 실행하세요.")
    create_database(pg_env(args.database))
    # psycopg async cannot run on Windows' default Proactor loop (same as eval_ragas.py).
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None) as runner:
        runner.run(ingest(data))
    cmd_stats(args)


def cmd_stats(args):
    os.environ.update({k: v for k, v in pg_env(args.database).items() if not k.startswith("_")})
    data = load_receipts()
    with psycopg.connect() as conn:
        rows = conn.execute("SELECT corp_code, rcept_no, length(chunk_text) FROM dart_chunks").fetchall()
    by_corp = Counter(r[0] for r in rows)
    print(f"{'corp_code':9} {'기업':14} {'공시':>4} {'청크':>6} {'정답후보공시 청크':>8} {'평균길이':>6}")
    for corp_code, issuer in data["issuers"].items():
        targets = {f["rcept_no"] for f in issuer["filings"] if f["role"] == "target"}
        mine = [r for r in rows if r[0] == corp_code]
        print(f"{corp_code:9} {issuer['corp_name']:14} {len({r[1] for r in mine}):>4} {by_corp[corp_code]:>6} "
              f"{sum(r[1] in targets for r in mine):>8} {sum(r[2] for r in mine) // max(len(mine), 1):>6}")
    print(f"합계 청크 {len(rows)}, 평균 길이 {sum(r[2] for r in rows) // max(len(rows), 1)}자")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["receipts", "fetch", "ingest", "stats"])
    parser.add_argument("--database", default=EVAL_DB, help="평가용 DB 이름 (운영 DB와 같으면 거부)")
    parser.add_argument("--force", action="store_true", help="fetch: 이미 받은 원문도 다시 받기")
    args = parser.parse_args()
    {"receipts": cmd_receipts, "fetch": cmd_fetch, "ingest": cmd_ingest, "stats": cmd_stats}[args.command](args)


if __name__ == "__main__":
    main()
