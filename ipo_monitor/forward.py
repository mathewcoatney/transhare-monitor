"""A prospective observation ledger. No execution or inferred fills."""
from datetime import date, datetime, time, timedelta
from statistics import mean, median
from zoneinfo import ZoneInfo

from .market import sessions

EASTERN = ZoneInfo("America/New_York")


def observe(book, rows, session, stamp):
    # Every uncapped cross enters the same prospective study, independent of
    # Discord's display limit or a failed receipt. Never backfill a late signal.
    day = date.fromisoformat(session)
    target = sessions(day + timedelta(days=1), day + timedelta(days=10))[0]
    opening = datetime.combine(target, time(9, 30), tzinfo=EASTERN)
    current = {row["key"]: row for row in rows}
    for obs in book.values():
        if obs.get("outcome") != "pending" or obs["target"] > session:
            continue
        row = current.get(obs["key"])
        if (obs["target"] < session or row is None or row["ticker"] != obs["ticker"]
                or row.get("open_close_pct") is None):
            obs["outcome"] = "missing"
            continue
        obs.update(outcome="observed", gross_pct=row["open_close_pct"],
                   follow_status=row["status"])
    for row in rows:
        if row["status"] != "NEW 3×" or not row["screenable"]:
            continue
        key = session + ":" + row["cik"]
        if key in book:
            continue
        strong = row.get("up_top")
        if strong is None:  # compatibility with the initial 3.0 packet
            strong = row["direction"] == "UP" and (row.get("close_location") or 0) >= .75
        book[key] = {k: row[k] for k in ("ticker","key","rvol","change_pct","close_location")}
        book[key].update(session=session, recorded_at=stamp.isoformat(), target=target.isoformat(),
                         cohort="up + top quarter" if strong else "other crosses",
                         outcome="pending" if stamp < opening else "late")


def scorecard(book):
    parts = ["## Forward research", "",
             "The next session's open-to-close change is a gross benchmark. It does not model fills, "
             "halts or costs. All timely crosses count, even if the card was capped or never received. "
             "A missing bar stays missing. Late observations are excluded.", "",
             "| Event close | Recorded | Measured | Pending | Missing | Late | Mean | Median | Worst |",
             "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for cohort in ("up + top quarter", "other crosses"):
        rows = [x for x in book.values() if x.get("cohort") == cohort]
        pct = [r["gross_pct"] for r in rows if r["outcome"] == "observed"]
        numbers = [len(rows), len(pct)] + [sum(r["outcome"] == s for r in rows)
                                          for s in ("pending", "missing", "late")]
        results = [f"{fn(pct):+.2f}%" if pct else "—" for fn in (mean, median, min)]
        parts.append("| " + " | ".join([cohort, *map(str, numbers), *results]) + " |")
    return "\n".join(parts) + "\n"
