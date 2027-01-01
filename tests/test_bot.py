"""The bot screen end to end on a real PostgreSQL and a tiny fake engine (tests/fake_bot_engine)."""

import asyncio
from datetime import datetime, timedelta
from decimal import Decimal as D
import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import httpx
import pandas as pd
import psycopg
from psycopg.rows import dict_row
import pytest

from backend import bot_api, main
from backend.market_time import KST
from internal_headers import INTERNAL_HEADERS
from scripts import bot_engine, bot_worker

ROOT = Path(__file__).resolve().parents[1]
TABLES = "bot_fills, bot_actions, bot_holdings, bot_trades, bot_days, bot_scores, bot_runs, bot_accounts, bot_settings_log, bot_settings, bot_worker"
SETTINGS = dict(mode="virtual", per_stock="0.10", stop_loss="0.15", cash_level=4, use_kodex=True, excluded=[])


def call(method, path="", **options):
    async def send():
        options.setdefault("headers", INTERNAL_HEADERS)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
            return await client.request(method, "/api/v1/bot" + path, **options)

    loop = asyncio.SelectorEventLoop()        # psycopg needs it on Windows
    try:
        return loop.run_until_complete(send())
    finally:
        loop.close()


@pytest.mark.parametrize("change", [
    {"per_stock": "0.04"}, {"per_stock": "0.51"}, {"per_stock": "NaN"}, {"stop_loss": "0.31"}, {"stop_loss": "0"},
    {"cash_level": 5}, {"mode": "real"}, {"excluded": [{"code": "12", "name": "x"}]}, {"order": True},
])
def test_settings_outside_the_range_are_rejected_before_the_database(change):
    assert call("PUT", "/settings", json=SETTINGS | change).status_code == 422


@pytest.mark.parametrize("body", [
    {"mode": "virtual", "start_cash": "99999", "confirm": True}, {"mode": "virtual", "start_cash": "100000001", "confirm": True},
    {"mode": "virtual", "start_cash": "100000"}, {"mode": "virtual", "start_cash": "100000", "confirm": False},
    {"mode": "manual", "start_cash": "100000", "confirm": True, "algorithm": "B"},
    {"mode": "manual", "start_cash": "100000", "confirm": True, "algorithm": "C"},
    {"mode": "manual", "start_cash": "100000", "confirm": True, "algorithm": "E"},
    {"mode": "manual", "start_cash": "100000", "confirm": True, "algorithm": "S"},
    {"mode": "manual", "start_cash": "100000", "confirm": True, "algorithm": "M"},
    {"mode": "manual", "start_cash": "100000", "confirm": True, "algorithm": "P"},
    {"mode": "manual", "start_cash": "100000", "confirm": True, "algorithm": "Q"},
    {"mode": "manual", "start_cash": "100000", "confirm": True, "algorithm": "R"},
    {"mode": "manual", "start_cash": "100000", "confirm": True, "algorithm": "T"},
    {"mode": "virtual", "start_cash": "100000", "confirm": True, "algorithm": "D"},
])
def test_restart_needs_a_sane_amount_and_a_confirmation(body):
    assert call("POST", "/restart", json=body).status_code == 422


@pytest.mark.parametrize("method, path", [("GET", ""), ("PUT", "/power"), ("PUT", "/settings"), ("POST", "/run"),
                                          ("POST", "/restart"), ("POST", "/fills"), ("DELETE", "/fills/1")])
def test_every_route_needs_the_internal_token(method, path):
    assert call(method, path, headers={}).status_code == 401


def test_the_bot_code_never_mentions_an_order_api():
    for name in ("backend/bot_api.py", "backend/bot_ledger.py", "backend/bot_schedule.py", "backend/bot_signals.py", "scripts/bot_worker.py", "scripts/bot_engine.py"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert not any(word in text for word in ("order-cash", "order_cash", "/trading/", "TTTC", "VTTC", "/orders", "backend.llm")), name


def test_a_missing_engine_is_explained(monkeypatch, tmp_path):
    monkeypatch.delenv("BOT_ENGINE_DIR", raising=False)
    assert "BOT_ENGINE_DIR" in bot_worker.engine_problem()
    monkeypatch.setenv("BOT_ENGINE_DIR", str(tmp_path / "none"))
    assert "폴더가 없습니다" in bot_worker.engine_problem()
    monkeypatch.setenv("BOT_ENGINE_DIR", str(tmp_path))
    assert "v25_bot.py" in bot_worker.engine_problem()
    for name in ("v25_bot.py", "v25_data.py"):
        (tmp_path / name).write_text("")
    assert bot_worker.engine_problem() is None and "v90_live.py" in bot_worker.engine_problem("B")


# ---------------------------------------------------------------- with PostgreSQL

class Bot:
    def __init__(self, conn, engine):
        self.conn, self.engine = conn, engine

    def evening(self, day, hour=21):
        """Run the worker once on the evening of an engine trading day."""
        (self.engine / "today.txt").write_text(day.replace("-", ""))
        self.clock = datetime.fromisoformat(day).replace(hour=hour, tzinfo=KST)
        return bot_worker.tick(self.conn, self.clock)

    def rows(self, sql, *args):
        return self.conn.execute(sql, args).fetchall()

    def dump(self):
        return {t: self.rows(f"SELECT * FROM {t}") for t in ("bot_days", "bot_holdings", "bot_actions", "bot_trades", "bot_scores")}

    def last_run(self):
        return self.rows("SELECT * FROM bot_runs ORDER BY id DESC LIMIT 1")[0]

    def start_on(self, day):
        self.conn.execute("UPDATE bot_accounts SET created_at = %s", (day + "T09:00+09:00",))


@pytest.fixture
def bot(db, database, tmp_path, monkeypatch):
    dsn, schema = database
    engine = tmp_path / "engine"
    shutil.copytree(ROOT / "tests" / "fake_bot_engine", engine)
    (engine / "model" / "2026").mkdir(parents=True)
    (engine / "model" / "2026" / "rows.json").write_text("{}")
    (engine / "b_model" / "2026").mkdir(parents=True)
    for name in ("l.pkl", *(f"d_{k}_{seed}.txt" for k in range(3) for seed in (1, 2, 3))):
        (engine / "b_model" / "2026" / name).write_text("")
    monkeypatch.setenv("BOT_ENGINE_DIR", str(engine))
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row, prepare_threshold=None) as conn:
        conn.execute(f"SET search_path TO {schema}, public")
        conn.execute(f"TRUNCATE {TABLES} RESTART IDENTITY")
        conn.execute("INSERT INTO bot_settings DEFAULT VALUES; INSERT INTO bot_worker DEFAULT VALUES; "
                     "INSERT INTO bot_accounts (mode, start_cash) VALUES ('virtual', 100000), ('manual', 100000)")
        bot = Bot(conn, engine)
        bot.clock = datetime(2026, 11, 3, 21, tzinfo=KST)
        monkeypatch.setattr(bot_api, "now", lambda: bot.clock)
        yield bot


def turn_on():
    assert call("PUT", "/power", json={"enabled": True}).status_code == 200


def test_it_starts_switched_off_and_does_nothing(bot):
    body = call("GET").json()
    assert (body["enabled"], body["mode"], body["summary"], body["is_default"]) == (False, "virtual", None, True)
    assert bot.evening("2026-11-03") is False
    assert call("POST", "/run").status_code == 409
    assert bot.rows("SELECT * FROM bot_runs") == [] and bot.rows("SELECT * FROM bot_days") == []


def test_virtual_account_fills_yesterdays_plan_and_repeats_change_nothing(bot):
    turn_on()
    assert bot.evening("2026-11-03", hour=12) is False        # Market hours
    assert bot.evening("2026-11-03") is True
    first = call("GET").json()
    assert first["summary"]["equity"] == "100000.00" and first["day"] == "2026-11-03"
    todo = [(a["side"], a["stock_code"], a["quantity"]) for a in first["actions"]]
    assert todo == [("buy", "000010", 1), ("buy", "000020", 1), ("buy", "069500", 6)]

    assert bot.evening("2026-11-03") is False
    before = bot.dump()
    assert call("POST", "/run").status_code == 200            # Asking again the same evening
    assert bot.evening("2026-11-03") is True
    assert bot.last_run()["status"] == "nothing" and bot.dump() == before

    assert bot.evening("2026-11-04") is True
    second = call("GET").json()
    assert [(h["stock_code"], h["quantity"], h["bought_on"]) for h in second["holdings"]] == [
        ("000020", 1, "2026-11-04"), ("000010", 1, "2026-11-04")]
    assert [(t["side"], t["quantity"]) for t in second["trades"]] == [("buy", 1), ("buy", 1), ("buy", 6)]
    s = second["summary"]
    assert D(s["cash"]) + D(s["stock_value"]) + D(s["kodex_value"]) == D(s["equity"])
    assert D(second["holdings"][0]["stop_price"]) == D(second["holdings"][0]["buy_price"]) * D("0.85")
    assert len(second["history"]) == 2


def test_missed_days_buy_nothing_but_still_stop_out(bot):
    turn_on()
    bot.evening("2026-11-03")
    (bot.engine / "drop.txt").write_text("2026-11-06")
    bot.evening("2026-11-09")                                  # 4th filled; 5th, 6th and 9th were missed
    assert [r["missed"] for r in bot.rows("SELECT missed FROM bot_days ORDER BY day")] == [False, False, True, True, True]
    late = bot.rows("SELECT day, side, stock_code, reason FROM bot_trades WHERE day > '2026-11-04'")
    assert [(str(t["day"]), t["side"], t["stock_code"]) for t in late] == [("2026-11-06", "sell", "000010")]
    assert "손절" in late[0]["reason"]


def test_new_settings_apply_from_the_next_run(bot):
    turn_on()
    bot.evening("2026-11-03")
    before = bot.dump()
    changed = SETTINGS | dict(per_stock="0.20", use_kodex=False, excluded=[{"code": "000020", "name": "다라"}])
    body = call("PUT", "/settings", json=changed).json()
    assert body["is_default"] is False and bot.dump() == before
    bot.evening("2026-11-04")
    body = call("GET").json()
    # The plan made under the old settings was filled as planned; only the new plan follows the new ones.
    assert [t["quantity"] for t in body["trades"]] == [1, 1, 6]
    assert [(a["side"], a["stock_code"], a["quantity"]) for a in body["actions"]] == [
        ("sell", "069500", 6), ("skip", "000010", None), ("skip", "000020", None)]
    bot.evening("2026-11-05")
    assert call("GET").json()["summary"]["kodex_quantity"] == 0
    assert [r["change"] for r in bot.rows("SELECT change FROM bot_settings_log ORDER BY id")] == ["켬", "설정 저장"]


def fill(**changes):
    return call("POST", "/fills", json=dict(trade_date="2026-11-04", side="buy", stock_code="000010", quantity=2,
                                            price="5050", fee="10") | changes)


def test_manual_account_follows_only_typed_fills(bot):
    bot.start_on("2026-11-03")
    assert fill().status_code == 409                          # Virtual mode keeps its own numbers
    turn_on()
    call("PUT", "/settings", json=SETTINGS | {"mode": "manual"})
    bot.evening("2026-11-03")
    bot.clock += timedelta(days=1)

    assert fill(quantity=1).status_code == 200                # Partial fill, then the rest
    body = fill(quantity=1, price="5150", fee="0").json()
    (held,) = body["holdings"]
    assert (held["quantity"], held["buy_price"]) == (2, "5100.00") and body["summary"]["cash"] == "89790.00"
    # The last close is older than the purchase, so no gain or loss is shown yet.
    assert (held["price"], held["return_pct"], held["value"]) == (None, None, "10200.00")
    assert fill(stock_code="000020", side="sell").status_code == 422
    assert fill(side="sell", quantity=3).status_code == 422
    assert "모자랍니다" in fill(quantity=100).json()["message"]
    assert fill(stock_code="999990").status_code == 422
    assert fill(trade_date="2026-11-05").status_code == 422 and fill(trade_date="2026-11-02").status_code == 422
    assert len(call("GET").json()["fills"]) == 2              # Refused fills left nothing behind

    bot.evening("2026-11-04")
    body = call("GET").json()
    # The untouched buy of 000020 and KODEX 200 did not happen.
    assert [(h["stock_code"], h["quantity"]) for h in body["holdings"]] == [("000010", 2)]
    assert body["trades"] == [] and body["summary"]["kodex_quantity"] == 0
    assert D(body["summary"]["equity"]) == D(body["summary"]["cash"]) + 2 * D(body["holdings"][0]["price"])
    assert D(body["holdings"][0]["stop_price"]) == D("4335.00")
    assert ("buy", "000020") in [(a["side"], a["stock_code"]) for a in body["actions"]]
    assert bot.rows("SELECT count(*) AS n FROM bot_days WHERE account_id = 1")[0]["n"] == 0


def test_fills_typed_after_the_run_refresh_that_day_and_removal_is_checked(bot):
    bot.start_on("2026-11-03")
    turn_on()
    call("PUT", "/settings", json=SETTINGS | {"mode": "manual"})
    bot.evening("2026-11-03")
    bot.evening("2026-11-04")
    bought = fill().json()["fills"][0]["id"]
    assert bot.evening("2026-11-04") is False                 # Still being typed
    bot.conn.execute("UPDATE bot_fills SET created_at = created_at - interval '5 minutes'; "
                     "UPDATE bot_days SET created_at = created_at - interval '10 minutes'")
    assert bot.evening("2026-11-04") is True
    assert bot.rows("SELECT stock_code FROM bot_holdings") == [{"stock_code": "000010"}]
    assert len(bot.rows("SELECT * FROM bot_days")) == 2 and bot.evening("2026-11-04") is False

    fill(side="sell", quantity=2)
    assert call("DELETE", f"/fills/{bought}").status_code == 422
    assert len(call("GET").json()["fills"]) == 2


def test_manual_stop_uses_the_price_the_user_paid(bot):
    bot.start_on("2026-11-03")
    turn_on()
    call("PUT", "/settings", json=SETTINGS | {"mode": "manual"})
    bot.evening("2026-11-03")
    (bot.engine / "drop.txt").write_text("2026-11-05")
    bot.clock += timedelta(days=1)
    fill(price="5100")
    bot.evening("2026-11-05")
    body = call("GET").json()
    assert "손절" in body["holdings"][0]["sell_reason"]
    assert ("sell", "000010", 2) in [(a["side"], a["stock_code"], a["quantity"]) for a in body["actions"]]


@pytest.mark.parametrize("trouble, reason", [("short", "자료 검사 실패"), ("crash", "계산 오류 ValueError")])
def test_engine_trouble_is_shown_without_its_details_and_retried_later(bot, trouble, reason):
    turn_on()
    (bot.engine / "today.txt").write_text(trouble)
    at = datetime(2026, 11, 3, 21, tzinfo=KST)
    assert bot_worker.tick(bot.conn, at) is True
    run = call("GET").json()["status"]["run"]
    assert run["status"] == "failed" and reason in run["reason"] and "secret" not in json.dumps(run)
    bot.conn.execute("UPDATE bot_runs SET finished_at = %s", (at,))
    assert bot_worker.tick(bot.conn, at + timedelta(minutes=5)) is False
    (bot.engine / "today.txt").write_text("20261103")
    assert bot_worker.tick(bot.conn, at + timedelta(minutes=31)) is True
    assert bot.last_run()["status"] == "done"


def test_a_run_cut_off_midway_starts_again(bot):
    turn_on()
    bot.conn.execute("INSERT INTO bot_runs (trigger, target_day, status, account_id) VALUES ('auto', '2026-11-03', 'running', 1)")
    bot_worker.recover(bot.conn)
    assert bot.evening("2026-11-03") is True and bot.last_run()["status"] == "done"


def test_missing_engine_folder_reaches_the_screen(bot, monkeypatch):
    turn_on()
    call("GET")
    monkeypatch.setenv("BOT_ENGINE_DIR", str(bot.engine / "gone"))
    assert bot_worker.tick(bot.conn, bot.clock) is False
    status = call("GET").json()["status"]
    assert status["worker_alive"] and "폴더가 없습니다" in status["problem"]


def test_turning_off_during_a_run_discards_it(bot, monkeypatch):
    turn_on()
    real = bot_worker.run_engine

    def switch_off_first(job, on_stage, keep_going):
        result = real(job, on_stage, keep_going)
        call("PUT", "/power", json={"enabled": False})
        assert keep_going() is False
        return result

    monkeypatch.setattr(bot_worker, "run_engine", switch_off_first)
    bot.evening("2026-11-03")
    assert bot.last_run()["status"] == "cancelled" and bot.rows("SELECT * FROM bot_days") == []


def test_restart_opens_a_new_account_and_keeps_the_old_records(bot):
    turn_on()
    bot.evening("2026-11-03")
    again = {"mode": "virtual", "start_cash": "300000", "confirm": True, "algorithm": "Y"}
    body = call("POST", "/restart", json=again).json()
    assert body["settings"]["algorithm"] == {"virtual": "Y", "manual": "Y"}
    assert body["summary"] is None and body["settings"]["start_cash"] == {"virtual": "300000.00", "manual": "100000.00"}
    assert len(bot.rows("SELECT * FROM bot_days")) == 1
    assert bot.evening("2026-11-03") is True and call("GET").json()["summary"]["equity"] == "300000.00"


def signals(body):
    return [(c["signal"], c["stock_code"]) for c in body["signals"]["cards"]]


def test_signals_merge_the_to_do_with_the_holdings_and_expire(bot):
    body = call("GET").json()
    assert (body["signals"]["state"], body["signals"]["cards"], body["record"]["count"]) == ("none", [], 0)
    turn_on()
    bot.evening("2026-11-03")
    body = call("GET").json()
    assert (body["signals"]["state"], body["signals"]["for_day"]) == ("now", "2026-11-04")
    assert signals(body) == [("buy", "000010"), ("buy", "000020"), ("buy", "069500")]

    bot.evening("2026-11-04")
    body = call("GET").json()
    assert sorted(signals(body)) == [("hold", "000010"), ("hold", "000020"), ("hold", "069500")]
    assert body["signals"]["settings_changed"] is False
    changed = call("PUT", "/settings", json=SETTINGS | dict(stop_loss="0.20")).json()
    assert changed["signals"]["settings_changed"] is True and changed["signals"]["cards"] == body["signals"]["cards"]

    bot.clock = datetime(2026, 11, 5, 16, tzinfo=KST)          # The day these were for has closed
    assert call("GET").json()["signals"]["state"] == "old"
    assert call("PUT", "/power", json={"enabled": False}).json()["signals"]["state"] == "off"


def test_a_killed_account_only_sells(bot):
    turn_on()
    bot.evening("2026-11-03")
    bot.evening("2026-11-04")
    bot.conn.execute("UPDATE bot_days SET state = jsonb_set(state::jsonb, '{killed}', '\"2026-11-04\"')::json, killed_on = day "
                     "WHERE day = '2026-11-04'")
    bot.evening("2026-11-05")
    body = call("GET").json()
    assert body["summary"]["killed_on"] == "2026-11-04"
    assert sorted(signals(body)) == [("sell", "000010"), ("sell", "000020"), ("sell", "069500")]


def test_the_virtual_record_counts_real_sales_of_the_open_account_only(bot):
    turn_on()
    bot.evening("2026-11-03")
    (bot.engine / "drop.txt").write_text("2026-11-06")
    bot.evening("2026-11-09")
    body = call("GET").json()
    record, (sold,) = body["record"], [t for t in body["trades"] if t["side"] == "sell"]
    assert (record["count"], record["wins"], record["best"], record["enough"]) == (1, 0, None, False)
    assert D(record["worst"]["return_pct"]) == D(sold["return_pct"]).quantize(D("0.01"))
    assert record["stocks"][0]["trades"][0]["bought_on"] == "2026-11-04"
    # Neither the manual account nor a restarted one inherits it.
    assert call("PUT", "/settings", json=SETTINGS | {"mode": "manual"}).json()["record"]["count"] == 0
    call("PUT", "/settings", json=SETTINGS)
    assert call("POST", "/restart", json={"mode": "virtual", "start_cash": "100000", "confirm": True}).json()["record"]["count"] == 0


def follow_b(bot, cash=1_000_000, algorithm="B"):
    """An open virtual account that follows bot B, C or E."""
    bot.conn.execute("UPDATE bot_accounts SET algorithm = %s, start_cash = %s WHERE mode = 'virtual' AND closed_at IS NULL", (algorithm, cash))


def test_bot_b_keeps_a_long_and_a_quick_holding_of_one_stock_apart(bot):
    follow_b(bot)
    turn_on()
    bot.evening("2026-11-03")
    assert bot.last_run()["status"] == "done"
    todo = [(a["side"], a["stock_code"], a["part"], a["limit_price"]) for a in call("GET").json()["actions"]]
    assert todo == [("buy", "000010", "long", None), ("buy", "000020", "long", "7999.20"), ("buy", "069500", "long", None),
                    ("buy", "000010", "quick", "4949.00"), ("buy", "000040", "quick", "2969.00")]
    (day,) = bot.rows("SELECT * FROM bot_days")
    assert day["state"]["dh"] == {} and day["plan"]["d"] == [["000010", 2, 4949.0], ["000040", 2, 2969.0]]
    assert day["settings"]["per"] == .0625 and day["invest_limit"] == 1

    (bot.engine / "dip.txt").write_text("2026-11-04")           # Both quick orders are reached
    bot.evening("2026-11-04")
    body = call("GET").json()
    held = {(h["stock_code"], h["part"]): h for h in body["holdings"]}
    assert set(held) == {("000010", "long"), ("000020", "long"), ("000010", "quick"), ("000040", "quick")}
    assert held["000010", "quick"]["buy_price"] == "4949.00" and held["000010", "quick"]["stop_price"] is None
    assert held["000010", "long"]["stop_price"] is not None and held["000010", "quick"]["held_days"] == 1
    s = body["summary"]
    assert D(s["cash"]) + D(s["stock_value"]) + D(s["kodex_value"]) == D(s["equity"])
    assert abs(sum(D(h["value"]) for h in held.values()) - D(s["stock_value"])) < D("0.05")
    cards = {(c["stock_code"], c["part"]): c for c in body["signals"]["cards"]}
    assert cards["000010", "quick"]["signal"] == cards["000010", "long"]["signal"] == "hold"
    assert "11월 11일 시가에 팝니다" in cards["000010", "quick"]["exit"] and body["signals"]["settings_changed"] is False


def test_bot_c_runs_its_own_engine_file_and_keeps_its_own_size(bot):
    follow_b(bot, algorithm="C")
    turn_on()
    bot.evening("2026-11-03")
    assert bot.last_run()["status"] == "done"
    quick = [a["stock_code"] for a in call("GET").json()["actions"] if a["part"] == "quick"]
    (day,) = bot.rows("SELECT * FROM bot_days")
    assert quick == ["000040"] and day["settings"]["per"] == .0875
    (bot.engine / "v99_live.py").unlink()
    assert "v99_live.py" in bot_worker.engine_problem("C") and bot_worker.engine_problem("B") is None


def test_bot_e_runs_its_own_engine_file_on_top_of_bot_c(bot):
    follow_b(bot, algorithm="E")
    turn_on()
    bot.evening("2026-11-03")
    assert bot.last_run()["status"] == "done"
    quick = [(a["stock_code"], a["limit_price"]) for a in call("GET").json()["actions"] if a["part"] == "quick"]
    (day,) = bot.rows("SELECT * FROM bot_days")
    assert quick == [("000040", "2959.00")] and day["settings"]["per"] == .0875
    (bot.engine / "v113_live.py").unlink()
    assert "v113_live.py" in bot_worker.engine_problem("E") and bot_worker.engine_problem("C") is None


def test_bot_s_reports_the_smaller_part_it_may_invest(bot):
    follow_b(bot, algorithm="S")
    turn_on()
    bot.evening("2026-11-03")
    assert bot.last_run()["status"] == "done"
    (day,) = bot.rows("SELECT * FROM bot_days")
    assert day["invest_limit"] == D(str(day["plan"]["L"])) / 2 and day["settings"]["per"] == .105
    (bot.engine / "v124_live.py").unlink()
    assert "v124_live.py" in bot_worker.engine_problem("S") and bot_worker.engine_problem("E") is None


def test_bot_m_plans_with_the_lowered_limit(bot):
    follow_b(bot, algorithm="M")
    turn_on()
    bot.evening("2026-11-03")
    assert bot.last_run()["status"] == "done"
    (day,) = bot.rows("SELECT * FROM bot_days")
    assert day["plan"]["L"] == .4 and day["settings"]["per"] == .0875
    (bot.engine / "v135_live.py").unlink()
    assert "v135_live.py" in bot_worker.engine_problem("M") and bot_worker.engine_problem("E") is None


def test_bot_p_keeps_the_lowered_limit_and_plans_its_own_quick_trades(bot):
    follow_b(bot, algorithm="P")
    turn_on()
    bot.evening("2026-11-03")
    assert bot.last_run()["status"] == "done"
    (day,) = bot.rows("SELECT * FROM bot_days")
    assert day["plan"]["L"] == .4 and day["plan"]["depths"] == 4 and day["settings"]["per"] == .0875
    (bot.engine / "v149_live.py").unlink()
    assert "v149_live.py" in bot_worker.engine_problem("P") and bot_worker.engine_problem("M") is None


def test_bot_q_keeps_what_p_does_and_plans_with_similar_stocks(bot):
    follow_b(bot, algorithm="Q")
    turn_on()
    bot.evening("2026-11-03")
    assert bot.last_run()["status"] == "done"
    (day,) = bot.rows("SELECT * FROM bot_days")
    assert day["plan"]["L"] == .4 and day["plan"]["depths"] == 4 and day["plan"]["peers"] == 15
    assert day["settings"]["per"] == .0875
    for name in ("v165_live.py", "v164_peer.py"):
        (bot.engine / name).unlink()
        assert name in bot_worker.engine_problem("Q") and bot_worker.engine_problem("P") is None


def test_bot_r_keeps_what_q_does_and_plans_with_larger_trees(bot):
    follow_b(bot, algorithm="R")
    turn_on()
    bot.evening("2026-11-03")
    assert bot.last_run()["status"] == "done"
    (day,) = bot.rows("SELECT * FROM bot_days")
    assert day["plan"]["L"] == .4 and day["plan"]["peers"] == 15 and day["plan"]["leaves"] == 127
    assert day["settings"]["per"] == .0875
    (bot.engine / "v254_live.py").unlink()
    assert "v254_live.py" in bot_worker.engine_problem("R") and bot_worker.engine_problem("Q") is None


def test_bot_t_keeps_what_r_does_and_never_shows_a_limit_above_the_account(bot):
    follow_b(bot, algorithm="T")
    turn_on()
    bot.evening("2026-11-03")
    assert bot.last_run()["status"] == "done"
    (day,) = bot.rows("SELECT * FROM bot_days")
    assert day["plan"]["leaves"] == 127 and day["plan"]["연말"] == 1.25 and day["plan"]["L"] == .5
    assert day["settings"]["per"] == .0875 and 0 < day["invest_limit"] <= 1
    (bot.engine / "v351_live.py").unlink()
    assert "v351_live.py" in bot_worker.engine_problem("T") and bot_worker.engine_problem("R") is None


def test_restart_follows_r_unless_told_otherwise_and_old_accounts_stay_y(bot):
    turn_on()
    bot.evening("2026-11-03")
    assert call("GET").json()["settings"]["algorithm"] == {"virtual": "Y", "manual": "Y"}
    body = call("POST", "/restart", json={"mode": "virtual", "start_cash": "1000000", "confirm": True}).json()
    assert body["settings"]["algorithm"] == {"virtual": "R", "manual": "Y"} and body["summary"] is None
    body = call("POST", "/restart", json={"mode": "manual", "start_cash": "500000", "confirm": True}).json()
    assert body["settings"]["algorithm"] == {"virtual": "R", "manual": "Y"}
    assert [(a["mode"], a["algorithm"]) for a in bot.rows("SELECT * FROM bot_accounts ORDER BY id")] == [
        ("virtual", "Y"), ("manual", "Y"), ("virtual", "R"), ("manual", "Y")]
    bot.evening("2026-11-03")
    days = bot.rows("SELECT account_id, state FROM bot_days ORDER BY account_id")
    assert [(d["account_id"], "dh" in d["state"]) for d in days] == [(1, False), (3, True)]
    for algorithm in ("B", "C", "E", "S", "M", "P", "Q", "R", "T"):
        with pytest.raises(psycopg.errors.CheckViolation):
            bot.conn.execute("UPDATE bot_accounts SET algorithm = %s WHERE mode = 'manual'", (algorithm,))


@pytest.mark.parametrize("algorithm", ["B", "C", "E", "S", "M", "P", "Q", "R", "T"])
def test_fixed_bots_cannot_be_tuned_but_the_account_kind_can_still_change(bot, algorithm):
    follow_b(bot, algorithm=algorithm)
    for change in (dict(per_stock="0.20"), dict(stop_loss="0.10"), dict(cash_level=6), dict(use_kodex=False),
                   dict(excluded=[{"code": "000020", "name": "다라"}])):
        refused = call("PUT", "/settings", json=SETTINGS | change)
        assert refused.status_code == 409 and f"봇 {algorithm}" in refused.json()["message"]
    assert call("PUT", "/settings", json=SETTINGS).status_code == 200
    # The manual account keeps its own rules; going back must not carry a change into B.
    changed = SETTINGS | dict(per_stock="0.20")
    assert call("PUT", "/settings", json=changed | {"mode": "manual"}).status_code == 200
    body = call("PUT", "/settings", json=changed).json()
    assert body["mode"] == "virtual" and body["is_default"] is True


def test_bot_b_sells_quick_holdings_on_the_fifth_day_even_when_days_were_missed(bot):
    follow_b(bot)
    turn_on()
    bot.evening("2026-11-03")
    (bot.engine / "dip.txt").write_text("2026-11-04")
    bot.evening("2026-11-04")
    bot.evening("2026-11-10")
    body = call("GET").json()
    due = [(a["stock_code"], a["reason"]) for a in body["actions"] if a["side"] == "sell" and a["part"] == "quick"]
    assert due == [("000010", "산 지 5거래일이 됐습니다"), ("000040", "산 지 5거래일이 됐습니다")]
    bot.evening("2026-11-13")
    trades = bot.rows("SELECT day, stock_code, part, return_pct FROM bot_trades WHERE side = 'sell' AND part = 'quick' ORDER BY seq")
    assert [(str(t["day"]), t["stock_code"]) for t in trades] == [("2026-11-11", "000010"), ("2026-11-11", "000040")]
    assert [r["missed"] for r in bot.rows("SELECT missed FROM bot_days ORDER BY day")] == [
        False, False, False, True, True, True, False, True, True]
    record = call("GET").json()["record"]
    assert [(s["stock_code"], s["part"]) for s in record["stocks"]] == [("000040", "quick"), ("000010", "quick")]
    assert record["stocks"][1]["trades"][0]["bought_on"] == "2026-11-04"


def test_bot_b_learns_a_missing_model_from_the_year_before(bot):
    follow_b(bot)
    turn_on()
    bot.evening("2026-11-03")
    assert bot.last_run()["status"] == "done" and not (bot.engine / "b_model" / "2027").exists()

    learned = []
    live = SimpleNamespace(v=SimpleNamespace(MODEL=bot.engine / "b_model", next_day=lambda d: pd.Timestamp(2027, 1, 5),
                                             train=lambda *args: learned.append(args)))
    for days in (["2026-12-29", "2026-12-30"], ["2026-12-30", "2027-01-04"]):      # On time, then a late start
        bot_engine.b_models(live, SimpleNamespace(D=pd.DatetimeIndex(days)))
    assert learned == [(2027, "20261230"), (2027, "20261230")]


def test_the_manual_record_and_signals_follow_fills_and_forget_removed_ones(bot):
    bot.start_on("2026-11-03")
    turn_on()
    call("PUT", "/settings", json=SETTINGS | {"mode": "manual"})
    bot.evening("2026-11-03")
    bot.clock += timedelta(days=1)
    body = fill(quantity=1, price="5000", fee="0").json()      # The whole to-do for this stock
    assert ("hold", "000010") in signals(body) and ("buy", "000020") in signals(body)
    body = fill(side="sell", quantity=1, price="5100", fee="50").json()
    assert (body["record"]["count"], body["record"]["average_pct"]) == (1, "1.00")
    assert body["record"]["stocks"][0]["trades"][0]["profit"] == "50.00"
    body = call("DELETE", f"/fills/{body['fills'][0]['id']}").json()
    assert body["record"]["count"] == 0 and ("hold", "000010") in signals(body)
