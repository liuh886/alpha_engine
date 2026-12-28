"""Duration-matched SEC facts from a sealed research extract, never a live signal."""

from datetime import date, timedelta
from math import isfinite

FLOW = "NetCashProvidedByUsedInOperatingActivities"
INCOME = "NetIncomeLoss"
FIELDS = (FLOW, INCOME, "Assets")


def annual_cash(fields, signal):
    """Reject partial, ambiguous and amended years without reverting to older ones."""
    visible = []
    for field in FIELDS:
        for row in fields.get(field, []):
            if row["form"] not in ("10-K", "10-K/A"):
                continue
            filed = date.fromisoformat(row["filed"])
            if filed + timedelta(days=1) >= signal:
                continue
            end = date.fromisoformat(row["end"])
            if 0 <= (filed - end).days <= 120:
                visible.append((end, field, row))
    if not visible:
        return None, "no_visible_annual"
    latest = max(x[0] for x in visible)
    if (signal - latest).days > 485:
        return None, "stale"
    current = [(field, row) for end, field, row in visible if end == latest]
    if any(row["form"] != "10-K" for _, row in current):
        return None, "amended"
    docs = {(row.get("accn"), row["filed"]) for _, row in current}
    if len(docs) != 1 or not next(iter(docs))[0]:
        return None, "document"
    values = {}
    for field in FIELDS:
        matches = [r for k, r in current if k == field]
        if len(matches) != 1:
            return None, "missing_or_duplicate"
        row = matches[0]
        if row.get("val") is None or not isfinite(row["val"]):
            return None, "invalid_value"
        values[field] = row
    start = values[FLOW].get("start")
    if (
        not start
        or start != values[INCOME].get("start")
        or not 330 <= (latest - date.fromisoformat(start)).days <= 380
    ):
        return None, "duration"
    assets = values["Assets"]["val"]
    if assets <= 0:
        return None, "invalid_assets"
    income = values[INCOME]["val"]
    return dict(
        assets=assets, roa=income / assets, cash=(values[FLOW]["val"] - income) / assets
    ), None
