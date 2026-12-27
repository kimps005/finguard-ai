"""Stand-in for bot E. Like the real v113_live.py it takes bot C's v90_live and changes one more thing in place.

Its one visible change is that the quick order asks 10 won less.
"""
from v99_live import a

_limit = a.limit
a.limit = lambda z, t, c: _limit(z, t, c) - 10
