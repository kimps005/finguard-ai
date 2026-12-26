"""A tiny stand-in for bot B: the fake engine's long side, plus quick limit orders on two fixed stocks.

Function names, argument order and stored shapes follow the real v90_live.py. dip.txt names the one day whose low
reaches the quick orders.
"""
import copy
import math
from types import SimpleNamespace

import numpy as np
import pandas as pd
import v25_bot as b

BOT, SLIP, W = "B/Y#0", .001, 5 / 8
HOLD, COST = 5, .00015 + SLIP
m = SimpleNamespace(SEEDS=(1, 2, 3), HOLD=HOLD)
x = SimpleNamespace(NOW=dict(wy=W, wd=W, book={}))
QUICK = ("000010", "000040")          # The first one is also a long pick.


def tables(day):
    q = b.tables(day)
    z = b.market(b.world(q, day, None), None, None)
    dip = b.data.HERE / "dip.txt"
    if dip.exists():
        z.Lo[z.D == pd.Timestamp(dip.read_text().strip())] *= .95
    p = SimpleNamespace(D=z.D, codes=z.codes, C=z.C, O=z.O, L=z.Lo)
    return z, p, q.long.set_index("code").name


v = SimpleNamespace(OUT=b.data.HERE / "b_out", MODEL=b.data.HERE / "b_model", tables=tables,
                    next_day=lambda d: d + pd.Timedelta(days=1))


def ready(z, p, days):
    z = copy.copy(z)
    z.O, z.Lo = z.O.copy(), z.Lo.copy()
    x.NOW.update(px=p, at={c: i for i, c in enumerate(p.codes)}, ix={d: i for i, d in enumerate(p.D)}, book={days[-1]: QUICK})
    b.SIZE[BOT] = b.rule(per=.1 * W, cap=1.)
    return z


def limit(z, t, c):
    return math.floor(float(z.won[t, x.NOW["at"][c]]) * .98) - 0.


def pack(st, t):
    C, at = x.NOW["px"].C, x.NOW["at"]
    dh = {c: {"값": h["u"] * C[t, at[c]], "산값비": h["b"] / C[t, at[c]], "q": h["q"], "e": str(x.NOW["px"].D[h["e"]].date()), "k": h["k"]}
          for c, h in st["dh"].items()}
    return {**st, "dh": dh}


def unpack(q, z):
    C, at, ix = x.NOW["px"].C, x.NOW["at"], x.NOW["ix"]
    t, st = ix[pd.Timestamp(q["day"])], copy.deepcopy(q)
    for c, h in q["dh"].items():
        e = ix[pd.Timestamp(h["e"])]
        st["dh"][c] = dict(u=h["값"] / C[t, at[c]], b=h["산값비"] * C[t, at[c]], q=h["q"], e=e, due=e + HOLD, k=h["k"])
    return st


def make(z, t, st):
    p = b.plan(z, t, st, BOT)
    p["d"] = [] if p.get("kill") else [[c, 2, limit(z, t, c)] for c in x.NOW["book"][z.D[t]] if c not in st["dh"]]
    p["l"] = {q["code"]: int(q["code"] == "000020") for q in p["buys"]}
    return p


def fill(z, p_, d, st, pl):
    at, dh, cash, ev = x.NOW["at"], dict(st["dh"]), st["cash"], []
    pl = {**pl, "L": 99. if pl["missed"] else pl["L"] * W}
    for c, h in list(dh.items()):
        if d >= h["due"]:
            price = z.O[d, at[c]]
            cash += h["u"] * price * (1 - COST - .002)
            ev.append(dict(what="D매도", code=c, why="만기", q=h["q"], net=float(price * (1 - COST - .002) / (h["b"] * (1 + COST)) - 1)))
            del dh[c]
    size = st["eq"] * .1 * W
    orders = [(c, w, math.floor(size / (w * (1 + COST)))) for c, _, w in pl.get("d", ())]
    held = sum(w * n * (1 + COST) for _, w, n in orders)
    r, long = b.fill(z, d, {**st, "cash": cash - held}, pl, SLIP)
    cash = r["cash"] + held
    for c, w, n in orders:
        if z.Lo[d, at[c]] < w:
            cash -= n * w * (1 + COST)
            dh[c] = dict(u=float(n), b=w, q=n, e=d, due=d + HOLD, k=2)
            ev.append(dict(what="D매수", code=c, why="깊이2", q=n, won=w))
    r["cash"], r["dh"] = cash, dh
    r["stock"] += sum(h["u"] * float(z.C[d, at[c]]) for c, h in dh.items())
    r["eq"] = cash + r["stock"] + r["etf"]
    r["peak"] = max(st["peak"], r["eq"])
    return r, [*long, *ev]


def preview(z, p, st, pl, names):
    t, at, out = len(z.D) - 1, x.NOW["at"], {"팔기": [], "사기": [], "지정가": []}
    row = lambda c, q, **more: {"code": c, "이름": str(names.get(c, c)), "주": q} | more
    out["팔기"] = [row(c, h["q"], 까닭="5거래일이 됨", 쪽="단타") for c, h in st["dh"].items() if t + 1 >= h["due"]]
    out["지정가"] = [row(c, math.floor(st["eq"] * .1 * W / (w * (1 + COST))), 값=w) for c, _, w in pl["d"]]
    q = SimpleNamespace(**vars(z))
    q.D = z.D.append(pd.DatetimeIndex([z.D[-1] + pd.Timedelta(days=1)]))
    q.maps = None
    del q.maps
    for k in ("C", "O", "Lo", "traded", "limup", "won", "tax", "h1", "elig", "row", "eo", "ec", "vol"):
        a = np.asarray(getattr(z, k))
        setattr(q, k, np.concatenate([a, a[-1:]]))
    q.O[-1] = q.Lo[-1] = q.C[-1]
    for e in fill(q, p, t + 1, copy.deepcopy(st), pl)[1]:
        if e["what"] == "매도":
            out["팔기"].append(row(e["code"], e["q"], 까닭=e["why"], 쪽="오래"))
        elif e["what"] == "매수":
            close = float(z.won[t, at[e["code"]]])
            out["사기"].append(row(e["code"], e["q"], 종가=close, 지정가=close * .99 if pl["l"][e["code"]] else None))
        elif e["what"] == "KODEX200":
            out["사기" if e["q"] > 0 else "팔기"].append(row("069500", abs(e["q"]), 지정가=None, 까닭=e["why"], 쪽="남는 돈"))
    return out
