"""One engine run in its own process: read a job file, call the trial engine's own functions, write a result file.

    python scripts/bot_engine.py <engine dir> <job.json> <result.json>

scripts/bot_worker.py starts this. The engine (v25_bot.py, v25_data.py) lives outside the repository and is only
imported, never edited; its `run` command and its record/ folder are not used. Numbers here are the engine's floats;
the worker converts them to Decimal before they reach the database. Nothing here can send an order.
"""

import copy
from datetime import datetime, timedelta
import json
from pathlib import Path
import sys
import tempfile
import traceback
from types import SimpleNamespace

KODEX = "069500"
BOT = "SITE"          # The name this account's rule gets in the engine's rule table.
NO_KODEX = 1e15       # An opening price no account can afford: the engine then never buys the ETF.
WHY = {
    "일찍(점수)": "점수가 상위 10% 밖으로 내려갔습니다", "연장 뒤 점수 하락": "점수가 상위 10% 밖으로 내려갔습니다",
    "만기20": "산 지 20일이 됐고 점수가 상위 5% 밖입니다", "만기60": "산 지 60일이 됐습니다",
    "손절": "손절 가격까지 떨어졌습니다", "킬스위치": "계좌가 고점에서 25% 떨어져 모두 팝니다",
    "상장폐지": "상장 폐지로 정리했습니다", "한도": "총투자 한도를 넘었습니다", "한도_전량": "총투자 한도를 넘었습니다",
    "채움": "남는 투자금을 넣습니다", "줄임": "총투자 한도에 맞춰 줄입니다", "매수자금": "종목을 살 돈을 마련합니다",
    "쓰지 않음": "KODEX 200을 쓰지 않도록 정했습니다", "점수 상위 5": "점수가 상위 5위 안입니다",
    "거래 없음이나 상한가": "거래가 멈췄거나 상한가입니다", "이미 보유": "이미 들고 있거나 그날 판 종목입니다",
    "자리 없음": "더 담을 자리가 없습니다", "1주도 못 삼": "1주 값이 한 종목에 쓸 돈보다 큽니다",
}


def stage(text):
    print(f"@stage {text}", flush=True)


def why(text):
    return WHY.get(text, text)


def lock(path):
    """The engine's own lock, so a hand-started engine run and this one never overlap."""
    handle = open(path, "w")
    try:
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def rule_of(bot, settings):
    return bot.rule(per=settings["per"], cap=1., mult=settings["mult"], stop=settings["stop"])


def market(bot, day):
    """The day's market table as the engine sees it, and stock names."""
    tables = bot.tables(day)
    with tempfile.TemporaryDirectory(prefix="finguard-bot-") as work:
        x = bot.world(tables, day, Path(work) / "world")
        year = x.D[-1].year
        if not (bot.MODEL / str(year) / "rows.json").exists():
            stage("올해 모델 학습 중")
            bot.train(x, year, day)
        stage("점수 계산 중")
        scores = bot.score(x, year, (x.T.pos == len(x.D) - 1).values)
        z = bot.market(x, scores, tables.etf)
    return z, tables.long.drop_duplicates("code", keep="last").set_index("code").name


def step(bot, z, d, state, plan, kodex, slip):
    """The engine's fill for one day, plus the one thing it has no switch for: not using KODEX 200."""
    first = []
    if not kodex and not plan["missed"]:
        if state["etf_q"]:
            opened, quantity = float(z.eo[d]), state["etf_q"]
            state = {**state, "cash": state["cash"] + quantity * opened * (1 - bot.v.FEE - slip), "etf_q": 0}
            first = [dict(what="KODEX200", why="쓰지 않음", q=-quantity, won=opened)]
        z = copy.copy(z)
        z.eo = [NO_KODEX] * len(z.eo)
    state, events = bot.fill(z, d, state, plan, slip)
    return state, first + events


def tomorrow(bot, z, state):
    """The table with one more day whose prices equal the last close: filling a plan on it gives expected quantities."""
    import numpy as np
    import pandas as pd
    days = bot.maps(z)[1]
    t = len(z.D) - 1
    low = min([t, *(days[h["e"]] for h in state["held"].values())])
    out = SimpleNamespace(D=z.D[low:].append(pd.DatetimeIndex([z.D[t] + timedelta(days=1)])), codes=z.codes)
    for name in ("C", "O", "Lo", "traded", "limup", "won", "tax", "h1", "elig", "row", "eo", "ec", "vol"):
        a = np.asarray(getattr(z, name))
        setattr(out, name, np.concatenate([a[low:], a[-1:]]))
    out.O[-1] = out.Lo[-1] = out.C[-1]
    out.eo[-1], out.limup[-1] = out.ec[-1], False
    out.won = pd.DataFrame(out.won).ffill().values
    return out


def raw_price(z, i):
    """Last known unadjusted close."""
    import numpy as np
    column = z.won[-30:, i]
    known = column[np.isfinite(column)]
    return float(known[-1]) if len(known) else float(z.C[-1, i])


def actions(bot, z, state, plan, kodex, slip, names, excluded):
    ahead = tomorrow(bot, z, state)
    after, events = step(bot, ahead, len(ahead.D) - 1, state, plan, kodex, slip)
    sells, buys, skips, etf, etf_why = [], [], [], 0, []
    for e in events:
        if e["what"] == "KODEX200":
            etf += e["q"]
            etf_why.append(e["why"])
            continue
        row = dict(code=e["code"], name=str(names.get(e["code"], e["code"])), reason=why(e["why"]))
        if e["what"] == "매도":
            sells.append(row | dict(side="sell", q=e["q"], price=e["won"]))
        elif e["what"] == "매수":
            buys.append(row | dict(side="buy", q=e["q"], price=e["won"]))
        else:
            skips.append(row | dict(side="skip", q=None, price=raw_price(z, bot.maps(z)[0][e["code"]])))
    sold = {r["code"] for r in sells}
    skips += [dict(side="skip", code=c, name=str(names.get(c, c)), q=None, price=None,
                   reason="팔아야 하지만 거래가 멈춰 있습니다") for c in plan["sells"] if c not in sold]
    skips += [dict(side="skip", code=b["code"], name=str(names.get(b["code"], b["code"])), q=None, price=b["won"],
                   reason="사지 않을 종목으로 정했습니다") for b in excluded]
    if etf:
        buys.append(dict(side="buy" if etf > 0 else "sell", code=KODEX, name="KODEX 200", q=abs(etf),
                         price=float(z.ec[-1]), reason=why(etf_why[-1])))
    elif kodex and not state["etf_q"] and not plan.get("kill"):
        rest, price = plan["L"] * plan["prev"] - after["stock"], float(z.ec[-1])
        if .05 * plan["prev"] < rest < price * (1 + bot.v.FEE + slip):
            skips.append(dict(side="skip", code=KODEX, name="KODEX 200", q=None, price=price,
                              reason="1주 값이 남은 투자금보다 큽니다"))
    return sells + buys + skips


def day_row(z, d, state, missed, events, names):
    trades = []
    for e in events:
        if e["what"] == "안 삼":
            continue
        code = KODEX if e["what"] == "KODEX200" else e["code"]
        buy = e["what"] == "매수" or (code == KODEX and e["q"] > 0)
        trades.append(dict(side="buy" if buy else "sell", code=code, q=abs(e["q"]), price=e["won"],
                           name="KODEX 200" if code == KODEX else str(names.get(code, code)),
                           net=e.get("net"), reason=why(e["why"]), part=e.get("part", "long")))
    return dict(day=str(z.D[d].date()), eq=state["eq"], cash=state["cash"], stock=state["stock"], etf=state["etf"],
                etf_q=state["etf_q"], kodex=float(z.ec[d]), kospi=float(z.kospi[d]), peak=state["peak"],
                killed=state["killed"], missed=missed, trades=trades)


def holdings(bot, z, state, plan, stop, slip, names):
    at, days = bot.maps(z)
    out = []
    for c, h in state["held"].items():
        i, base = at[c], float(z.O[days[h["e"]], at[c]])
        price, change = raw_price(z, i), float(z.C[-1, i]) / base
        value = h["cost"] / (1 + bot.v.FEE + slip) * change
        out.append(dict(code=c, name=str(names.get(c, c)), q=max(1, round(value / price)), bought=h["e"],
                        buy=price / change, price=price, value=value, change=change - 1, stop=price / change * stop,
                        top=1 - h["last"], days=len(h["ranks"]), sell=why(plan["sells"][c]) if c in plan["sells"] else None))
    return out


def simulated(bot, z, job, names, slip):
    """Virtual account: fill the last plan at the real open, then only stops and due sells for days that were missed."""
    account, rows, t = job["account"], [], len(z.D) - 1
    if account["state"] is None:
        state = bot.start(str(z.D[t].date()), account["start_cash"])
        rows.append(day_row(z, t, state, False, [], names))
    else:
        state, plan = account["state"], account["plan"]
        old = account["settings"]
        bot.SIZE[BOT] = rule_of(bot, old)
        for d in range(bot.maps(z)[1][account["last_day"]] + 1, t + 1):
            missed = plan["missed"]
            state, events = step(bot, z, d, state, plan, old["kodex"], slip)
            rows.append(day_row(z, d, state, missed, events, names))
            plan = bot.plan(z, d, state, BOT, missed=True)
    return state, rows


def typed_in(bot, z, job, slip):
    """Manual account: the engine's state rebuilt from the user's own fills. Returns (state, stop hits, holdings)."""
    import numpy as np
    account, stop, t = job["account"], job["settings"]["stop"], len(z.D) - 1
    at, today, cost = bot.maps(z)[0], bot.ranks(z, t)[0], 1 + bot.v.FEE + slip
    held, hits, rows, stock = {}, {}, [], 0.
    for p in account["positions"]:
        i = at[p["code"]]
        e = next((d for d in range(t + 1) if str(z.D[d].date()) >= p["since"] and np.isfinite(z.O[d, i])), t)
        price, quantity, average, note = raw_price(z, i), p["q"], p["average"], None
        split = float(z.won[e, i] / z.C[e, i]) / (price / float(z.C[t, i]))
        if abs(split - 1) > .01 and abs(average / float(z.won[e, i]) - 1) < .3:
            # The share count changed (split or similar) after a purchase typed in at the old price.
            quantity, average = max(1, round(quantity * split)), average / split
            note = "주식 수가 바뀐 것 같습니다. 증권사 앱의 수량과 맞는지 확인하세요"
        ranks, last = [], 1.
        for d in range(e, t + 1):
            known = job["ranks"].get(str(z.D[d].date()), {}).get(p["code"])
            last = known if known is not None else last
            ranks.append(last)
        if np.isfinite(today[i]):
            last = ranks[-1] = float(today[i])
        line, scale = average * stop, price / float(z.C[t, i])
        lows = z.Lo[e:t + 1, i][z.traded[e:t + 1, i]]
        if len(lows) and np.nanmin(lows) * scale <= line:
            hits[p["code"]] = "손절"
        base, value = float(z.O[e, i]), quantity * price
        held[p["code"]] = dict(e=str(z.D[e].date()), q=quantity, cost=cost * value * base / float(z.C[t, i]), h1=0.,
                               last=last, ranks=ranks, stop=line / scale / base)
        stock += value
        rows.append(dict(code=p["code"], name=p["name"], q=quantity, bought=p["since"], buy=average, price=price,
                         value=value, change=price / average - 1, stop=line, top=1 - last, days=len(ranks), note=note))
    etf = account["kodex_q"] * float(z.ec[t])
    equity = account["cash"] + stock + etf
    peak = max(account["peak"], equity)
    day = str(z.D[t].date())
    state = dict(day=day, cash=account["cash"], etf_q=account["kodex_q"], peak=peak, eq=equity, stock=stock, etf=etf,
                 killed=account["killed"] or (day if equity <= peak * bot.r2.KILL else None), held=held, stuck=0,
                 mdd=min(0., equity / peak - 1))
    return state, hits, rows


def compute(engine, job):
    import numpy as np
    sys.path.insert(0, str(engine))
    stage("엔진 여는 중")
    import v25_bot as bot
    import v25_data as data
    holder = lock(data.V25 / "lock")
    if holder is None:
        return dict(status="not_ready", reason="엔진이 다른 곳에서 이미 돌고 있습니다")
    try:
        stage("자료 받는 중")
        day = data.update(datetime.now(), lambda *a: print(*a, flush=True))[0]
        iso = f"{day[:4]}-{day[4:6]}-{day[6:]}"
        if job["account"]["last_day"] and iso <= job["account"]["last_day"]:
            return dict(status="same", day=iso)
        if iso < job["target"]:
            raise data.NotReady("그날 장 자료가 아직 올라오지 않았습니다")
        end = data.deadline(data.asof(datetime.now()))
        if datetime.now() >= end:
            raise data.NotReady("다음 장이 이미 열려 할 일을 늦게 만들지 않습니다")
        stage("계산 준비 중")
        z, names = market(bot, day)
        stage("할 일 만드는 중")
        settings, slip, t = job["settings"], bot.SLIPS[0][0], len(z.D) - 1
        hits, rows = {}, None
        if job["account"]["mode"] == "manual":
            state, hits, rows = typed_in(bot, z, job, slip)
            days = [day_row(z, t, state, False, [], names)]
        else:
            state, days = simulated(bot, z, job, names, slip)
        bot.SIZE[BOT] = rule_of(bot, settings)
        plan = bot.plan(z, t, state, BOT)
        plan["sells"] = hits | plan["sells"]
        excluded = [b for b in plan["buys"] if b["code"] in settings["excluded"]]
        plan["buys"] = [b for b in plan["buys"] if b["code"] not in settings["excluded"]]
        if rows is None:
            rows = holdings(bot, z, state, plan, settings["stop"], slip, names)
        else:
            rows = [r | dict(sell=why(plan["sells"][r["code"]]) if r["code"] in plan["sells"] else None) for r in rows]
        todo = actions(bot, z, state, plan, settings["kodex"], slip, names, excluded)
        top = bot.ranks(z, t)[0]
        ranks = {str(c): round(float(r), 10) for c, r in zip(z.codes, top) if np.isfinite(r)}
        if datetime.now() >= end:
            raise data.NotReady("계산이 끝나기 전에 장이 열렸습니다")
        return dict(status="done", day=iso, days=days, state=state, plan=plan, holdings=rows, actions=todo, ranks=ranks)
    except data.NotReady as exc:
        return dict(status="not_ready", reason=str(exc))
    finally:
        holder.close()


def main(engine, job_file, result_file):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        result = compute(Path(engine), json.loads(Path(job_file).read_text(encoding="utf-8")))
        text = json.dumps(result, ensure_ascii=False, allow_nan=False, default=lambda x: x.item())
    except Exception as exc:  # noqa: BLE001  An error text can hold an address or a key, so only its place is kept.
        at = traceback.extract_tb(exc.__traceback__)[-1]
        text = json.dumps(dict(status="failed", reason=f"계산 오류 {type(exc).__name__} ({Path(at.filename).name}:{at.lineno})"))
    Path(result_file).write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main(*sys.argv[1:])
