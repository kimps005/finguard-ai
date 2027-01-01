"""Stand-in for bot T. Like the real v351_live.py it takes bot R's v90_live and raises the limit and both parts for some evenings."""
from v254_live import a

_make = a.make


def make(z, t, state):
    plan = _make(z, t, state)
    now = a.x.NOW
    now.update(wy=now["wy"] * 1.25, wd=now["wd"] * 1.25)
    return plan | {"L": plan["L"] * 1.25, "연말": 1.25}


a.make = make
