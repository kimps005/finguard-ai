"""Stand-in for bot M. Like the real v135_live.py it takes bot E's v90_live and lowers the limit in the plan."""
from v113_live import a

_make = a.make


def make(z, t, state):
    plan = _make(z, t, state)
    return plan | dict(L=plan["L"] / 2)


a.make = make
