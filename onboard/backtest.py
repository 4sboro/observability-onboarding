"""Approximate backtest: how often would each monitor have breached over the last N days?

Approximate because Datadog rolls long time ranges up into coarser points, so short
spikes can be averaged away. Treat the result as a noise estimate, not an exact count.
"""

from __future__ import annotations

import operator
import re

from .datadog import Datadog

OPS = {">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le}
QUERY_RE = re.compile(r"^(?:avg|sum|min|max)\(last_\w+\):(?P<expr>.+) (?P<cmp>>=|<=|>|<) (?P<thr>[-0-9.eE]+)$")


def split_monitor_query(query: str) -> tuple[str, str, float]:
    m = QUERY_RE.match(query)
    if not m:
        raise ValueError(f"unexpected monitor query format: {query}")
    return m["expr"], m["cmp"], float(m["thr"])


def backtest_monitor(dd: Datadog, monitor: dict, days: int = 30) -> dict:
    expr, cmp, thr = split_monitor_query(monitor["query"])
    series = dd.query(expr, days * 86400)
    points = [p[1] for s in series for p in s.get("pointlist", []) if p[1] is not None]
    breaches = sum(1 for v in points if OPS[cmp](v, thr))
    return {
        "key": monitor["key"],
        "name": monitor["name"],
        "points": len(points),
        "breaching_points": breaches,
        "max": max(points) if points else None,
        "min": min(points) if points else None,
        "no_data": not points,
    }
