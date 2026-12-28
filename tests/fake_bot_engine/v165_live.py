"""Stand-in for bot Q. Like the real v165_live.py it takes bot P's v90_live and changes only which quick trades it plans."""
from v149_live import a

_make = a.make


def make(z, t, state):
    return _make(z, t, state) | dict(peers=15)


a.make = make
