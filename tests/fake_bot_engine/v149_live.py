"""Stand-in for bot P. Like the real v149_live.py it takes bot M's v90_live and changes only the quick trades it plans."""
from v135_live import a

_make = a.make


def make(z, t, state):
    return _make(z, t, state) | dict(depths=4)


a.make = make
