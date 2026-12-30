"""Stand-in for bot R. Like the real v254_live.py it takes bot Q's v90_live and changes only which quick trades it plans."""
from v165_live import a

_make = a.make


def make(z, t, state):
    return _make(z, t, state) | dict(leaves=127)


a.make = make
