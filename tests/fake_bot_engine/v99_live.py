"""Stand-in for bot C. Like the real v99_live.py it changes v90_live in place and hands it over as `a`.

Its one visible change is that only the second quick stock is ordered.
"""
import v90_live as a

a.QUICK = a.QUICK[1:]
