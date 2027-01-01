"""The bot screen's API: read results, save settings, ask for a run, and keep the user's own fills.

It never computes signals (scripts/bot_worker.py does, outside Uvicorn) and has no way to place an order.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal
import logging
from typing import Annotated, Literal

from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from backend import bot_ledger, bot_schedule, bot_signals, db
from backend.market_time import KST
from backend.serialization import dump


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/bot")
STOP_AT = Decimal("0.75")             # The engine sells everything when the account is 25% below its peak.
WORKER_SILENT = timedelta(seconds=30)
FIXED_BOTS = ("B", "C", "E", "S", "M", "P", "Q", "R", "T")
DEFAULTS = {"per_stock": Decimal("0.10"), "stop_loss": Decimal("0.15"), "cash_level": 4, "use_kodex": True, "excluded": []}
NO_STORE = {"Cache-Control": "no-store"}

Code = Annotated[str, StringConstraints(pattern=r"^[0-9A-Z]{6}$")]


class Refused(Exception):
    """A request the current state does not allow; the message is shown to the user."""

    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ExcludedStock(Body):
    code: Code
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]


class SettingsBody(Body):
    mode: Literal["virtual", "manual"]
    per_stock: Decimal = Field(ge=Decimal("0.05"), le=Decimal("0.50"), max_digits=6, decimal_places=4)
    stop_loss: Decimal = Field(ge=Decimal("0.05"), le=Decimal("0.30"), max_digits=6, decimal_places=4)
    cash_level: Literal[4, 6, 8]
    use_kodex: bool
    excluded: list[ExcludedStock] = Field(max_length=100)


class PowerBody(Body):
    enabled: bool


class RestartBody(Body):
    mode: Literal["virtual", "manual"]
    start_cash: Decimal = Field(ge=100_000, le=100_000_000, max_digits=11, decimal_places=0)
    algorithm: Literal["Y", "B", "C", "E", "S", "M", "P", "Q", "R", "T"] | None = None      # Left out: R for the virtual account, Y for the manual one.
    confirm: Literal[True]

    @model_validator(mode="after")
    def only_virtual_accounts_follow_fixed_bots(self):
        self.algorithm = self.algorithm or ("R" if self.mode == "virtual" else "Y")
        if self.algorithm in FIXED_BOTS and self.mode != "virtual":
            raise ValueError("bots B, C, E, S, M, P, Q, R and T are virtual only")
        return self


class FillBody(Body):
    trade_date: date
    side: Literal["buy", "sell"]
    stock_code: Code
    quantity: int = Field(ge=1, le=1_000_000)
    price: Decimal = Field(gt=0, le=100_000_000, max_digits=11, decimal_places=2)
    fee: Decimal = Field(default=Decimal(0), ge=0, le=10_000_000, max_digits=10, decimal_places=2)


def now() -> datetime:
    return datetime.now(KST)


async def rows(conn, sql, *args):
    return await (await conn.execute(sql, args)).fetchall()


async def one(conn, sql, *args):
    return await (await conn.execute(sql, args)).fetchone()


async def open_account(conn, mode):
    return await one(conn, "SELECT * FROM bot_accounts WHERE mode = %s AND closed_at IS NULL", mode)


async def log_change(conn, change):
    settings = await one(conn, "SELECT * FROM bot_settings WHERE id = 1")
    accounts = await rows(conn, "SELECT mode, start_cash, algorithm FROM bot_accounts WHERE closed_at IS NULL")
    record = {k: settings[k] for k in ("enabled", "mode", "cash_level", "use_kodex", "excluded")}
    record |= {k: str(settings[k]) for k in ("per_stock", "stop_loss")}
    record["start_cash"] = {a["mode"]: str(a["start_cash"]) for a in accounts}
    record["algorithm"] = {a["mode"]: a["algorithm"] for a in accounts}
    await conn.execute("INSERT INTO bot_settings_log (change, settings) VALUES (%s, %s)", (change, Jsonb(record)))


async def account_fills(conn, account):
    return await rows(conn, "SELECT id, trade_date, side, stock_code, name, quantity, price, fee FROM bot_fills "
                            "WHERE account_id = %s AND voided_at IS NULL ORDER BY trade_date, id", account["id"])


def ratio_pct(value, base):
    return (value / base * 100 - 100).quantize(Decimal("0.01")) if base else None


def live_manual(day, ledger, holdings):
    """The manual account as the fills say right now, at the last known closes."""
    prices = {code: Decimal(price) for code, price in ((day or {}).get("prices") or {}).items()}
    known = {h["stock_code"]: h for h in holdings}
    out, kodex = [], None
    for p in ledger.positions.values():
        # A close from before the purchase would show a gain or loss that never happened; use the paid price instead.
        price = prices.get(p.code) if day and p.since <= day["day"] else None
        value = ((price or p.average) * p.quantity).quantize(Decimal("0.01"))
        if p.code == bot_ledger.KODEX:
            kodex = {"quantity": p.quantity, "value": value}
            continue
        old = known.get(p.code)
        if old and old["note"] and old["bought_on"] == p.since:
            value, row = old["value"], dict(old)   # The share count looks wrong; keep the day's checked figures.
        else:
            # Without a close yet there is nothing to compare, so the return stays empty.
            row = {"stock_code": p.code, "part": "long", "name": p.name, "quantity": p.quantity, "bought_on": p.since,
                   "buy_price": p.average.quantize(Decimal("0.01")), "price": price, "value": value,
                   "return_pct": None if price is None else ratio_pct(price, p.average),
                   "stop_price": None, "top_pct": None, "held_days": None, "sell_reason": None, "note": None}
            if old and old["bought_on"] == p.since:   # Sold and bought again is a new holding with its own day count.
                row |= {k: old[k] for k in ("top_pct", "held_days", "sell_reason")}
        out.append(row)
    stock = sum((r["value"] for r in out), Decimal(0))
    kodex = kodex or {"quantity": 0, "value": Decimal(0)}
    return out, kodex, stock, ledger.cash + stock + kodex["value"]


async def snapshot(conn):
    moment = now()
    settings = await one(conn, "SELECT * FROM bot_settings WHERE id = 1")
    accounts = {a["mode"]: a for a in await rows(conn, "SELECT * FROM bot_accounts WHERE closed_at IS NULL")}
    account = accounts[settings["mode"]]
    worker = await one(conn, "SELECT *, seen_at > now() - %s AS alive FROM bot_worker WHERE id = 1", WORKER_SILENT)
    run = await one(conn, "SELECT * FROM bot_runs WHERE status <> 'requested' OR requested_at > now() - interval '1 day' "
                          "ORDER BY id DESC LIMIT 1")
    if run and run["account_id"] not in (None, account["id"]) and run["status"] != "running":
        run = None                   # The other account's last run says nothing about this one.
    history = await rows(conn, "SELECT day, equity, kospi, kodex_price, missed FROM bot_days WHERE account_id = %s "
                               "ORDER BY day", account["id"])
    day = await one(conn, "SELECT * FROM bot_days WHERE account_id = %s ORDER BY day DESC LIMIT 1", account["id"])
    holdings, actions, fills, trades, kodex, stock, cash, equity = [], [], [], [], None, Decimal(0), None, None
    if day:
        holdings = await rows(conn, "SELECT * FROM bot_holdings WHERE account_id = %s AND day = %s ORDER BY value DESC",
                              account["id"], day["day"])
        actions = await rows(conn, "SELECT id, side, stock_code, part, name, quantity, price, limit_price, reason FROM bot_actions "
                                   "WHERE account_id = %s AND day = %s ORDER BY seq", account["id"], day["day"])
        kodex = {"quantity": day["kodex_quantity"], "value": day["kodex_value"]}
        stock, cash, equity = day["stock_value"], day["cash"], day["equity"]
    if settings["mode"] == "manual":
        fills = await account_fills(conn, account)
        ledger = bot_ledger.replay(account["start_cash"], fills)
        closed = ledger.closed
        if day or fills:
            holdings, kodex, stock, equity = live_manual(day, ledger, holdings)
            cash = ledger.cash
            for h in holdings:
                h["stop_price"] = h["stop_price"] or (h["buy_price"] * (1 - settings["stop_loss"])).quantize(Decimal("0.01"))
    else:
        every = await rows(conn, "SELECT day, seq, side, stock_code, part, name, quantity, price, return_pct, reason "
                                 "FROM bot_trades WHERE account_id = %s ORDER BY day DESC, seq", account["id"])
        closed = bot_ledger.simulated_trades(every)
        trades = [{k: v for k, v in t.items() if k != "seq"} for t in every[:30]]
    summary = None
    if equity is not None:
        peak = max(equity, day["peak"] if day else account["start_cash"])
        first = history[0] if history else None
        share = lambda part: (part / equity * 100).quantize(Decimal("0.01")) if equity else Decimal(0)
        for h in holdings:
            h["weight_pct"] = share(h["value"])
        kodex["weight_pct"] = share(kodex["value"])
        summary = {
            "equity": equity, "return_pct": ratio_pct(equity, account["start_cash"]),
            "kospi_return_pct": ratio_pct(day["kospi"], first["kospi"]) if first else None,
            "kodex_return_pct": ratio_pct(day["kodex_price"], first["kodex_price"]) if first else None,
            "peak": peak, "drawdown_pct": ratio_pct(equity, peak), "stop_equity": (peak * STOP_AT).quantize(Decimal(1)),
            "to_stop": max(Decimal(0), (equity - peak * STOP_AT)).quantize(Decimal(1)),
            "killed_on": day["killed_on"] if day else None,
            "cash": cash, "cash_pct": share(cash), "stock_value": stock, "stock_pct": share(stock),
            "kodex_value": kodex["value"], "kodex_pct": kodex["weight_pct"], "kodex_quantity": kodex["quantity"],
            "invest_limit_pct": day and day["invest_limit"] is not None and (day["invest_limit"] * 100).quantize(Decimal("0.1")) or None,
        }
    finished = history[-1]["day"] if history else None
    tuning = {k: settings[k] for k in DEFAULTS}
    used = day and day["settings"]           # The rules this result was made with, not ones edited since.
    stop_loss = 1 - Decimal(str(used["stop"])) if used else settings["stop_loss"]
    fixed = account["algorithm"] in FIXED_BOTS      # These have no adjustable rules, so the saved ones do not concern them.
    active = run and run["status"] in ("requested", "running")
    return {
        "enabled": settings["enabled"], "mode": settings["mode"],
        "settings": tuning | {"start_cash": {m: a["start_cash"] for m, a in accounts.items()},
                              "algorithm": {m: a["algorithm"] for m, a in accounts.items()}},
        "defaults": DEFAULTS, "is_default": fixed or tuning == DEFAULTS,
        "started_at": account["created_at"].astimezone(KST).date(),
        "status": {
            "worker_alive": bool(worker["alive"]), "problem": worker["problem"] if worker["alive"] else None,
            "run": run and {"status": run["status"], "stage": run["stage"], "reason": run["reason"],
                            "at": (run["finished_at"] or run["started_at"] or run["requested_at"]).astimezone(KST).isoformat()},
            "last_computed_at": day["created_at"].astimezone(KST).isoformat() if day else None,
            "next_run_at": bot_schedule.next_run(moment, finished).isoformat() if settings["enabled"] else None,
            "can_run_now": settings["enabled"] and bot_schedule.can_run(moment) and not active,
        },
        "day": finished, "summary": summary, "holdings": [
            {k: h[k] for k in ("stock_code", "part", "name", "quantity", "bought_on", "buy_price", "price", "value",
                               "return_pct", "weight_pct", "stop_price", "top_pct", "held_days", "sell_reason", "note")} for h in holdings],
        "signals": {
            "state": bot_signals.state_of(settings["enabled"], finished, moment),
            "for_day": bot_schedule.next_session(finished) if finished else None,
            "settings_changed": not fixed and bot_signals.settings_changed(used, settings),
            "cards": bot_signals.cards(finished, stop_loss, holdings, actions, kodex,
                                       fills if settings["mode"] == "manual" else None),
        },
        "record": bot_ledger.record(closed),
        "actions": actions, "trades": trades, "fills": fills[::-1],
        "history": [{"day": h["day"], "equity": h["equity"], "kospi": h["kospi"], "kodex": h["kodex_price"],
                     "missed": h["missed"]} for h in history],
    }


async def answer(change=None):
    """Apply an optional change and return the whole screen, all in one transaction."""
    try:
        async with db.connection(row_factory=dict_row) as conn:
            if change:
                # Every change waits for this row, so two clicks or a finishing run cannot interleave.
                await conn.execute("SELECT 1 FROM bot_settings WHERE id = 1 FOR UPDATE")
                await change(conn)
            body = await snapshot(conn)
    except Refused as exc:
        return JSONResponse({"message": str(exc)}, status_code=exc.status, headers=NO_STORE)
    except bot_ledger.LedgerError as exc:
        return JSONResponse({"message": str(exc)}, status_code=422, headers=NO_STORE)
    except psycopg.Error as exc:
        logger.warning("Bot request failed (%s)", type(exc).__name__)
        return JSONResponse({"message": "봇 정보를 불러올 수 없습니다. DB가 켜져 있는지 확인해 주세요."}, status_code=503,
                            headers=NO_STORE)
    return Response(dump(body), media_type="application/json", headers=NO_STORE)


@router.get("")
async def read_bot():
    return await answer()


@router.put("/power")
async def set_power(body: PowerBody):
    async def change(conn):
        await conn.execute("UPDATE bot_settings SET enabled = %s, updated_at = now() WHERE id = 1", (body.enabled,))
        if not body.enabled:
            await conn.execute("UPDATE bot_runs SET status = 'cancelled', finished_at = now(), "
                               "reason = '봇을 꺼서 계산하지 않았습니다' WHERE status = 'requested'")
        await log_change(conn, "켬" if body.enabled else "끔")
    return await answer(change)


@router.put("/settings")
async def save_settings(body: SettingsBody):
    async def change(conn):
        excluded = {item.code: item.model_dump() for item in body.excluded}
        follows = (await open_account(conn, "virtual"))["algorithm"] if body.mode == "virtual" else "Y"
        if follows in FIXED_BOTS:
            saved = await one(conn, "SELECT * FROM bot_settings WHERE id = 1")
            asked = body.model_dump(exclude={"mode"}) | {"excluded": list(excluded.values())}
            if any(saved[key] != value for key, value in asked.items()):
                raise Refused(f"봇 {follows}는 정해진 값으로만 돌아 조정할 수 없습니다. 값을 바꾸려면 봇 Y로 다시 시작해 주세요.")
        await conn.execute(
            "UPDATE bot_settings SET mode = %s, per_stock = %s, stop_loss = %s, cash_level = %s, use_kodex = %s, "
            "excluded = %s, updated_at = now() WHERE id = 1",
            (body.mode, body.per_stock, body.stop_loss, body.cash_level, body.use_kodex, Jsonb(list(excluded.values()))))
        await log_change(conn, "설정 저장")
    return await answer(change)


@router.post("/run")
async def request_run():
    async def change(conn):
        if not (await one(conn, "SELECT enabled FROM bot_settings WHERE id = 1"))["enabled"]:
            raise Refused("봇이 꺼져 있습니다. 먼저 켜 주세요.")
        moment = now()
        if not bot_schedule.can_run(moment):
            raise Refused("평일 아침 7시 50분부터 저녁 8시 35분까지는 계산할 수 없습니다. 장이 끝나고 자료가 모두 나온 뒤에 계산합니다.")
        made = await one(conn, "INSERT INTO bot_runs (trigger, target_day) VALUES ('manual', %s) ON CONFLICT DO NOTHING "
                               "RETURNING id", bot_schedule.target_day(moment))
        if made is None:
            raise Refused("이미 계산하고 있습니다.")
    return await answer(change)


@router.post("/restart")
async def restart(body: RestartBody):
    async def change(conn):
        await conn.execute("UPDATE bot_accounts SET closed_at = now() WHERE mode = %s AND closed_at IS NULL", (body.mode,))
        await conn.execute("INSERT INTO bot_accounts (mode, start_cash, algorithm) VALUES (%s, %s, %s)",
                           (body.mode, body.start_cash, body.algorithm))
        await log_change(conn, "처음부터 다시 시작")
    return await answer(change)


@router.post("/fills")
async def add_fill(body: FillBody):
    async def change(conn):
        account = await manual_account(conn)
        opened, today = account["created_at"].astimezone(KST).date(), now().date()
        if not opened <= body.trade_date <= today:
            raise Refused(f"체결일은 계좌를 시작한 {opened:%m월 %d일}부터 오늘까지만 적을 수 있습니다.", 422)
        fills = await account_fills(conn, account)
        name = next((f["name"] for f in fills if f["stock_code"] == body.stock_code), None)
        if name is None:
            known = await one(conn, "SELECT name FROM bot_actions WHERE account_id = %s AND stock_code = %s "
                                    "ORDER BY id DESC LIMIT 1", account["id"], body.stock_code)
            if known is None:
                raise Refused("봇이 고른 적이 없는 종목은 적을 수 없습니다.", 422)
            name = known["name"]
        await conn.execute(
            "INSERT INTO bot_fills (account_id, trade_date, side, stock_code, name, quantity, price, fee) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (account["id"], body.trade_date, body.side, body.stock_code, name, body.quantity, body.price, body.fee))
        # Checked with the new row in place; a refusal rolls the insert back.
        bot_ledger.replay(account["start_cash"], await account_fills(conn, account))
    return await answer(change)


@router.delete("/fills/{fill_id}")
async def remove_fill(fill_id: int):
    async def change(conn):
        account = await manual_account(conn)
        gone = await one(conn, "UPDATE bot_fills SET voided_at = now() WHERE id = %s AND account_id = %s "
                               "AND voided_at IS NULL RETURNING id", fill_id, account["id"])
        if gone is None:
            raise Refused("이미 지운 기록입니다.", 404)
        bot_ledger.replay(account["start_cash"], await account_fills(conn, account))
    return await answer(change)


async def manual_account(conn):
    if (await one(conn, "SELECT mode FROM bot_settings WHERE id = 1"))["mode"] != "manual":
        raise Refused("체결은 '직접 매매' 방식에서만 적을 수 있습니다.")
    return await open_account(conn, "manual")
