"""Keep the bot screen up to date: once per trading evening, run the trial engine and store its result.

    .venv\\Scripts\\python.exe scripts/bot_worker.py     (scripts/dev.py starts it with the site)

Runs outside Uvicorn and on the CPU only. It does nothing while the switch is off. The engine itself runs in a
child process (scripts/bot_engine.py), so its memory is returned after each run and a crash cannot stop this loop.
No code here can send an order, and nothing here is sent to a language model or any outside service.
"""

from datetime import datetime, timedelta
from decimal import Decimal
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Json, Jsonb

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend import bot_ledger, bot_schedule  # noqa: E402
from backend.market_time import KST  # noqa: E402

POLL = 3
RETRY_AFTER = timedelta(minutes=30)
SETTLE = timedelta(minutes=2)          # Wait for the user to finish typing fills before computing the day again.
MAX_FAILURES = 4                      # Per trading day, for automatic runs; "지금 계산" can always try again.
TIMEOUT = 3 * 3600
LOCK = "hashtext('finguard.bot_worker')"
CENT = Decimal("0.01")
ENGINE_FILES = {"Y": ("v25_bot.py", "v25_data.py"), "B": ("v25_bot.py", "v25_data.py", "v90_live.py", "v90_bot.py"),
                "C": ("v25_bot.py", "v25_data.py", "v90_live.py", "v90_bot.py", "v91_mix.py", "v99_live.py")}
ENGINE_FILES["E"] = (*ENGINE_FILES["C"], "v113_live.py")
ENGINE_FILES["S"] = (*ENGINE_FILES["E"], "v122_live.py", "v124_live.py")
ENGINE_FILES["M"] = (*ENGINE_FILES["E"], "v135_live.py")
ENGINE_FILES["P"] = (*ENGINE_FILES["M"], "v149_live.py")
ENGINE_FILES["Q"] = (*ENGINE_FILES["P"], "v164_peer.py", "v165_live.py")
ENGINE_FILES["R"] = (*ENGINE_FILES["Q"], "v254_live.py")
ENGINE_FILES["T"] = (*ENGINE_FILES["R"], "v351_live.py")
B_SETTINGS = dict(per=.0625, stop=.85, mult=4, kodex=True, excluded=[])      # Fixed inside v90_live; kept with each day.
S_SETTINGS = B_SETTINGS | dict(per=.105)      # Bot S buys a fifth more of each long stock than C does.
C_SETTINGS = B_SETTINGS | dict(per=.0875)      # The most one stock may take; v99_live lowers a part's size to .0375 by market direction.


def number(value, step=CENT) -> Decimal:
    return Decimal(str(value)).quantize(step)


def engine_dir() -> Path | None:
    raw = (os.getenv("BOT_ENGINE_DIR") or "").strip()
    return (ROOT / raw).resolve() if raw else None


def engine_problem(algorithm="Y") -> str | None:
    folder = engine_dir()
    if folder is None:
        return "엔진 위치가 정해지지 않았습니다. .env에 BOT_ENGINE_DIR을 적고 사이트를 다시 켜 주세요."
    if not folder.is_dir():
        return "BOT_ENGINE_DIR에 적힌 폴더가 없습니다. 위치를 확인하고 사이트를 다시 켜 주세요."
    missing = [name for name in ENGINE_FILES[algorithm] if not (folder / name).is_file()]
    return f"엔진 폴더에 {', '.join(missing)} 파일이 없습니다." if missing else None


def engine_settings(row) -> dict:
    return dict(per=float(row["per_stock"]), stop=float(1 - row["stop_loss"]), mult=row["cash_level"],
                kodex=row["use_kodex"], excluded=[item["code"] for item in row["excluded"]])


def outdated(conn, account, target, settle=timedelta(0)) -> bool:
    """Manual mode: fills were typed in or removed after that day's result was made, and not in the last moments."""
    row = conn.execute(
        "SELECT max(greatest(f.created_at, f.voided_at)) AS changed, now() AS now FROM bot_fills f JOIN bot_days d "
        "ON d.account_id = f.account_id AND d.day = %s WHERE f.account_id = %s AND f.trade_date <= d.day "
        "AND greatest(f.created_at, f.voided_at) > d.created_at", (target, account["id"])).fetchone()
    return row["changed"] is not None and row["now"] - row["changed"] >= settle


def build_job(conn, settings, account, target) -> dict:
    # A day whose fills changed is computed again from the day before it.
    before = target if outdated(conn, account, target) else target + timedelta(days=1)
    last = conn.execute("SELECT * FROM bot_days WHERE account_id = %s AND day < %s ORDER BY day DESC LIMIT 1",
                        (account["id"], before)).fetchone()
    info = dict(mode=account["mode"], algorithm=account["algorithm"], start_cash=float(account["start_cash"]),
                last_day=last["day"].isoformat() if last else None, state=last and last["state"],
                plan=last and last["plan"], settings=last and last["settings"])
    ranks = {}
    if account["mode"] == "manual":
        ledger = manual_ledger(conn, account, target)
        kodex = ledger.positions.pop(bot_ledger.KODEX, None)
        info |= dict(cash=float(ledger.cash), kodex_q=kodex.quantity if kodex else 0,
                     peak=float(last["peak"] if last else account["start_cash"]),
                     killed=last["killed_on"].isoformat() if last and last["killed_on"] else None,
                     positions=[dict(code=p.code, name=p.name, q=p.quantity, average=float(p.average),
                                     since=p.since.isoformat()) for p in ledger.positions.values()])
        if ledger.positions:
            rows = conn.execute("SELECT day, ranks FROM bot_scores WHERE day >= %s",
                                (min(p.since for p in ledger.positions.values()),))
            ranks = {row["day"].isoformat(): {c: row["ranks"][c] for c in ledger.positions if c in row["ranks"]}
                     for row in rows}
    used = {"B": B_SETTINGS, "C": C_SETTINGS, "E": C_SETTINGS, "S": S_SETTINGS, "M": C_SETTINGS, "P": C_SETTINGS, "Q": C_SETTINGS, "R": C_SETTINGS, "T": C_SETTINGS}.get(account["algorithm"]) or engine_settings(settings)
    return dict(target=target.isoformat(), settings=used, account=info, ranks=ranks)


def manual_ledger(conn, account, until):
    fills = conn.execute("SELECT * FROM bot_fills WHERE account_id = %s AND voided_at IS NULL AND trade_date <= %s",
                         (account["id"], until)).fetchall()
    return bot_ledger.replay(account["start_cash"], fills)


def run_engine(job, on_stage, keep_going) -> dict:
    """Run scripts/bot_engine.py. keep_going() is asked every few seconds; False stops the engine."""
    with tempfile.TemporaryDirectory(prefix="finguard-bot-job-") as folder:
        source, target = Path(folder) / "job.json", Path(folder) / "result.json"
        source.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"} | {
            "CUDA_VISIBLE_DEVICES": "", "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
        flags = {"creationflags": subprocess.BELOW_NORMAL_PRIORITY_CLASS} if os.name == "nt" else {}
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "scripts" / "bot_engine.py"), str(engine_dir()), str(source), str(target)],
            cwd=engine_dir(), env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", **flags)
        stages = []

        def read():
            for line in proc.stdout:
                if line.startswith("@stage "):
                    stages.append(line[7:].strip())

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        began, shown = time.monotonic(), None
        try:
            while True:
                try:
                    proc.wait(timeout=1)
                    break
                except subprocess.TimeoutExpired:
                    pass
                if stages and stages[-1] != shown:
                    shown = stages[-1]
                    on_stage(shown)
                if not keep_going():
                    return dict(status="cancelled", reason="봇을 끄거나 계좌를 바꿔 계산을 멈췄습니다")
                if time.monotonic() - began > TIMEOUT:
                    return dict(status="failed", reason="세 시간 안에 끝나지 않아 멈췄습니다")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            reader.join(timeout=5)
        if not target.exists():
            return dict(status="failed", reason="엔진이 결과를 남기지 못하고 꺼졌습니다. 다시 계산하면 이어서 합니다")
        return json.loads(target.read_text(encoding="utf-8"))


def current(conn, lock=False):
    settings = conn.execute("SELECT * FROM bot_settings WHERE id = 1" + (" FOR UPDATE" if lock else "")).fetchone()
    account = conn.execute("SELECT * FROM bot_accounts WHERE mode = %s AND closed_at IS NULL",
                           (settings["mode"],)).fetchone()
    return settings, account


def save(conn, job, account_id, result) -> bool:
    """Store one result in one transaction. A manual day replaces its older copy; False if the account changed meanwhile."""
    with conn.transaction():
        settings, account = current(conn, lock=True)
        if not settings["enabled"] or account["id"] != account_id:
            return False
        days, holdings = result["days"], result["holdings"]
        manual, last = account["mode"] == "manual", days[-1]
        if manual:
            for table in ("bot_holdings", "bot_actions", "bot_days"):
                conn.execute(f"DELETE FROM {table} WHERE account_id = %s AND day = %s", (account_id, last["day"]))
        for row in days:
            final = row is last
            stock, kodex_price = number(row["stock"]), number(row["kodex"])
            kodex, equity = number(row["etf"]), number(row["eq"])
            if manual:
                # Money the user typed in stays Decimal end to end; only market prices come from the engine.
                ledger = manual_ledger(conn, account, row["day"])
                stock = sum((number(h["price"]) * h["q"] for h in holdings), Decimal(0))
                kodex = kodex_price * row["etf_q"]
                equity = ledger.cash + stock + kodex
            peak = number(row["peak"]) if not manual else max(number(job["account"]["peak"]), equity)
            prices = {x["code"]: str(number(x["price"])) for x in [*result["actions"], *holdings] if x["price"]}
            conn.execute(
                "INSERT INTO bot_days (account_id, day, equity, cash, stock_value, kodex_value, kodex_quantity, "
                "kodex_price, kospi, peak, invest_limit, missed, killed_on, settings, state, plan, prices) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (account_id, row["day"], equity, equity - stock - kodex, stock, kodex, row["etf_q"], kodex_price,
                 number(row["kospi"]), max(peak, equity),
                 number(result.get("limit", result["plan"]["L"]), Decimal("0.000001")) if final else None, row["missed"], row["killed"],
                 *((Jsonb(job["settings"]), Json(result["state"]), Json(result["plan"]),
                    Jsonb(prices | {bot_ledger.KODEX: str(kodex_price)})) if final else (None,) * 4)))
            for seq, t in enumerate(row["trades"], 1):
                conn.execute(
                    "INSERT INTO bot_trades (account_id, day, seq, side, stock_code, name, quantity, price, return_pct, "
                    "reason, part) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (account_id, row["day"], seq, t["side"], t["code"], t["name"], t["q"], number(t["price"]),
                     percent(t["net"]), t["reason"], t["part"]))
        for h in holdings:
            value = number(h["price"]) * h["q"] if manual else number(h["value"])
            conn.execute(
                "INSERT INTO bot_holdings (account_id, day, stock_code, name, quantity, bought_on, buy_price, price, "
                "value, return_pct, weight_pct, stop_price, top_pct, held_days, sell_reason, note, part) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (account_id, last["day"], h["code"], h["name"], h["q"], h["bought"], number(h["buy"]),
                 number(h["price"]), value, percent(h["change"]), (value / equity * 100).quantize(Decimal("0.0001")),
                 None if h["stop"] is None else number(h["stop"]), percent(h["top"]), h["days"], h["sell"], h.get("note"),
                 h.get("part", "long")))
        for seq, a in enumerate(result["actions"], 1):
            conn.execute(
                "INSERT INTO bot_actions (account_id, day, seq, side, stock_code, name, quantity, price, reason, part, "
                "limit_price) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (account_id, last["day"], seq, a["side"], a["code"], a["name"], a["q"],
                 None if a["price"] is None else number(a["price"]), a["reason"], a.get("part", "long"),
                 None if a.get("limit") is None else number(a["limit"])))
        conn.execute("INSERT INTO bot_scores (day, ranks) VALUES (%s, %s) ON CONFLICT (day) DO NOTHING",
                     (last["day"], Jsonb(result["ranks"])))
    return True


def percent(ratio) -> Decimal | None:
    return None if ratio is None else (Decimal(str(ratio)) * 100).quantize(Decimal("0.0001"))


def finish(conn, run_id, status, reason=None, day=None):
    conn.execute("UPDATE bot_runs SET status = %s, stage = NULL, reason = %s, trading_day = %s, finished_at = now() "
                 "WHERE id = %s", (status, reason, day, run_id))


def beat(conn, problem):
    conn.execute("UPDATE bot_worker SET seen_at = now(), problem = %s WHERE id = 1", (problem,))


def due(conn, account, now) -> bool:
    """Whether the evening run for this account is still owed."""
    if not bot_schedule.can_run(now):
        return False
    target = bot_schedule.target_day(now)
    if (conn.execute("SELECT 1 FROM bot_days WHERE account_id = %s AND day >= %s", (account["id"], target)).fetchone()
            and not outdated(conn, account, target, SETTLE)):
        return False
    past = conn.execute("SELECT status, finished_at FROM bot_runs WHERE account_id = %s AND target_day = %s "
                        "AND status IN ('nothing', 'failed') ORDER BY id DESC", (account["id"], target)).fetchall()
    if any(row["status"] == "nothing" for row in past) or len(past) >= MAX_FAILURES:
        return False
    return not past or now - past[0]["finished_at"] >= RETRY_AFTER


def execute(conn, run, settings, account):
    conn.execute("UPDATE bot_runs SET status = 'running', stage = '시작하는 중', started_at = now(), account_id = %s "
                 "WHERE id = %s", (account["id"], run["id"]))

    def keep_going():
        beat(conn, None)
        latest, open_account = current(conn)
        return latest["enabled"] and open_account["id"] == account["id"]

    def on_stage(text):
        conn.execute("UPDATE bot_runs SET stage = %s WHERE id = %s", (text, run["id"]))
        print(text, flush=True)

    try:
        job = build_job(conn, settings, account, run["target_day"])
        result = run_engine(job, on_stage, keep_going)
        if result["status"] == "done":
            if save(conn, job, account["id"], result):
                finish(conn, run["id"], "done", day=result["day"])
            else:
                finish(conn, run["id"], "cancelled", "봇을 끄거나 계좌를 바꿔 결과를 쓰지 않았습니다")
        elif result["status"] == "same":
            finish(conn, run["id"], "nothing", "새로 끝난 거래일이 없어 결과가 그대로입니다", result["day"])
        else:
            finish(conn, run["id"], "cancelled" if result["status"] == "cancelled" else "failed", result["reason"])
    except psycopg.OperationalError:
        raise
    except Exception as exc:  # noqa: BLE001  The loop must outlive one bad run; keep details out of the screen.
        print(f"run failed ({type(exc).__name__})", file=sys.stderr, flush=True)
        reason = str(exc) if isinstance(exc, bot_ledger.LedgerError) else f"결과를 저장하지 못했습니다 ({type(exc).__name__})"
        finish(conn, run["id"], "failed", reason)


def tick(conn, now) -> bool:
    """One look at the database. Returns True when a run was started."""
    settings, account = current(conn)
    problem = engine_problem(account["algorithm"])
    beat(conn, problem)
    run = conn.execute("SELECT * FROM bot_runs WHERE status = 'requested'").fetchone()
    if not settings["enabled"]:
        if run:
            finish(conn, run["id"], "cancelled", "봇이 꺼져 있어 계산하지 않았습니다")
        return False
    if problem:
        if run:
            finish(conn, run["id"], "failed", problem)
        return False
    if run is None:
        if not due(conn, account, now):
            return False
        run = conn.execute("INSERT INTO bot_runs (trigger, target_day) VALUES ('auto', %s) ON CONFLICT DO NOTHING "
                           "RETURNING *", (bot_schedule.target_day(now),)).fetchone()
        if run is None:
            return False
    execute(conn, run, settings, account)
    return True


def recover(conn):
    # "cancelled" is not counted as a failure, so tonight's run starts again at once.
    conn.execute("UPDATE bot_runs SET status = 'cancelled', stage = NULL, finished_at = now(), "
                 "reason = '계산하다가 꺼져 처음부터 다시 합니다' WHERE status = 'running'")


def serve():
    with psycopg.connect(autocommit=True, row_factory=dict_row) as conn:
        while not conn.execute(f"SELECT pg_try_advisory_lock({LOCK}) AS ok").fetchone()["ok"]:
            time.sleep(POLL)              # Another copy is running; take over if it stops.
        recover(conn)
        while True:
            tick(conn, datetime.now(KST))
            time.sleep(POLL)


def main():
    while True:
        try:
            serve()
        except psycopg.OperationalError as exc:
            print(f"database unavailable ({type(exc).__name__}); retrying", file=sys.stderr, flush=True)
            time.sleep(10)
        except KeyboardInterrupt:
            return


if __name__ == "__main__":
    main()
