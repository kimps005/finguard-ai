"""A tiny stand-in for the trial engine's data module: the last trading day is whatever today.txt says."""
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
V25 = HERE


class NotReady(Exception):
    pass


def asof(now):
    return now.strftime("%Y%m%d")


def deadline(day):
    return datetime(9999, 1, 1)


def update(now, log=print):
    day = (HERE / "today.txt").read_text().strip()
    if day == "crash":
        raise ValueError("secret=should-not-be-shown")
    if day == "short":
        raise NotReady("자료 검사 실패: 종목 수가 2% 넘게 줄었다")
    log("engine chatter")
    return day, None
