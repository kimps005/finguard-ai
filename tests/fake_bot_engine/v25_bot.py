"""A tiny stand-in for the trial engine: four stocks, fixed prices, the same function names and shapes."""
import math
from types import SimpleNamespace

import numpy as np
import pandas as pd
import v25_data as data

MODEL = data.V25 / "model"
SLIPS = ((.001, "0.1%"), (.002, "0.2%"))
SIZE = {}
v = SimpleNamespace(FEE=.00015)
r2 = SimpleNamespace(KILL=.75)
CODES = ["000010", "000020", "000030", "000040"]
DAYS = pd.bdate_range("2026-11-02", periods=30)
BASE = np.array([5_000., 8_000., 20_000., 3_000.])


def rule(sell="W", per=.05, cap=.5, mult=4, stop=.85):
    return dict(sell=sell, per=per, cap=cap, mult=mult, stop=stop)


def tables(day):
    names = pd.DataFrame({"code": CODES, "name": ["가나", "다라", "마바", "사아"]})
    return SimpleNamespace(long=names, etf=None)


def world(q, day, work):
    D = DAYS[DAYS <= pd.Timestamp(day)]
    return SimpleNamespace(D=D, T=pd.DataFrame({"pos": range(len(D))}))


def score(x, year, rows):
    return None


def train(x, year, day):
    raise AssertionError("the fake model is already there")


def market(x, S, etf):
    n = len(x.D)
    C = BASE * (1 + .01 * np.arange(n))[:, None]
    drop = data.HERE / "drop.txt"               # From this day on, the first stock is 20% down.
    if drop.exists():
        C[x.D >= pd.Timestamp(drop.read_text().strip()), 0] *= .8
    ones, h1 = np.ones(C.shape, bool), np.full(C.shape, np.nan)
    h1[-1] = [.9, .8, .7, .1]
    return SimpleNamespace(D=x.D, codes=np.array(CODES), C=C, O=C.copy(), Lo=C.copy(), traded=ones, limup=~ones,
                           won=C.copy(), tax=np.full(n, .002), h1=h1, elig=ones, row=ones, eo=np.full(n, 10_000.),
                           ec=np.full(n, 10_000.), vol=np.zeros(n), kospi=2_000. + 10 * np.arange(n))


def maps(z):
    return {c: i for i, c in enumerate(z.codes)}, {str(d.date()): i for i, d in enumerate(z.D)}


def ranks(z, t):
    q = pd.Series(z.h1[t]).rank(pct=True).values
    return q, np.argsort(-z.h1[t])[:2] if np.isfinite(z.h1[t]).any() else []


def start(day, cap):
    return dict(day=day, cash=float(cap), etf_q=0, peak=float(cap), eq=float(cap), stock=0., etf=0., killed=None,
                held={}, stuck=0, mdd=0.)


def plan(z, t, s, bot, missed=False):
    m = SIZE[bot]
    sells = {c: "일찍(점수)" for c, h in s["held"].items() if len(h["ranks"]) >= 4 and h["ranks"][-1] < .5}
    if missed:
        return dict(bot=bot, missed=True, sells=sells, buys=[])
    if s["killed"]:
        return dict(bot=bot, missed=False, L=0., prev=s["eq"], sells={c: "킬스위치" for c in s["held"]}, buys=[], kill=True)
    q, top = ranks(z, t)
    return dict(bot=bot, missed=False, L=min(1., m["mult"] * (s["eq"] - .8 * s["peak"]) / s["eq"]), prev=s["eq"], sells=sells,
                buys=[dict(code=str(z.codes[c]), h1=float(z.h1[t, c]), rank=float(q[c]), won=float(z.won[t, c])) for c in top], kill=False)


def fill(z, d, s, p, slip):
    m, (at, day), ev = SIZE[p["bot"]], maps(z), []
    s = {**s, "held": {c: {**h, "ranks": list(h["ranks"])} for c, h in s["held"].items()}}
    H, bc, sc, po = s["held"], 1 + v.FEE + slip, 1 - v.FEE - slip, float(z.eo[d])
    base = lambda c: float(z.O[day[H[c]["e"]], at[c]])
    value = lambda c: H[c]["cost"] / bc * float(z.C[d, at[c]]) / base(c)
    if p.get("kill") and s["etf_q"]:
        s["cash"] += s["etf_q"] * po * sc
        ev.append(dict(what="KODEX200", why="킬스위치", q=-s["etf_q"], won=po)); s["etf_q"] = 0
    for c in list(H):
        px = float(z.O[d, at[c]])
        if c in p["sells"] or px <= base(c) * H[c].get("stop", m["stop"]):
            net = px * (sc - .002) / (base(c) * bc) - 1
            h = H.pop(c); s["cash"] += h["cost"] * (1 + net)
            ev.append(dict(what="매도", code=c, why=p["sells"].get(c, "손절"), q=h["q"], net=net, won=px))
    if not p["missed"] and not p.get("kill"):
        for b in p["buys"]:
            c, px = b["code"], float(z.O[d, at[b["code"]]])
            k = 0 if c in H else math.floor(min(p["prev"] * m["per"], s["cash"]) / (px * bc))
            if not k:
                ev.append(dict(what="안 삼", code=c, why="이미 보유" if c in H else "1주도 못 삼")); continue
            H[c] = dict(e=str(z.D[d].date()), q=k, cost=k * px * bc, h1=b["h1"], last=b["rank"], ranks=[])
            s["cash"] -= k * px * bc
            ev.append(dict(what="매수", code=c, why="점수 상위 5", q=k, won=px))
        gap = p["L"] * p["prev"] - sum(map(value, H)) - s["etf_q"] * po
        k = math.floor(min(gap, s["cash"] / bc) / po) if gap > .05 * p["prev"] else 0
        if k > 0:
            s["cash"] -= k * po * bc; s["etf_q"] += k
            ev.append(dict(what="KODEX200", why="채움", q=k, won=po))
    r = ranks(z, d)[0]
    for c, h in H.items():
        h["last"] = float(r[at[c]]) if np.isfinite(r[at[c]]) else h["last"]
        h["ranks"].append(h["last"])
    s["stock"], s["etf"] = sum(map(value, H)), s["etf_q"] * float(z.ec[d])
    s["eq"] = s["cash"] + s["stock"] + s["etf"]
    s["peak"], s["day"] = max(s["peak"], s["eq"]), str(z.D[d].date())
    if not s["killed"] and s["eq"] <= s["peak"] * r2.KILL:
        s["killed"] = s["day"]
    return s, ev
