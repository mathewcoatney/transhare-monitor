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
        decision = row.get("quiet", {})
        event = decision.get("session")
        if (row["screenable"] and decision.get("route") == "matched" and event and event < session):
            # A filing published later creates a new prospective record only
            # when known. The original event and its outcome stay frozen.
            original = book.get(f"{event}:{row['cik']}", {})
            # A capped or unsent card has no delivery receipt. That does not
            # make a previously observed, timely filing new on the next pass.
            known = original.get("lane") == "Form 4 by next open" and original.get("outcome") != "late"
            if not known:
                follow = f"filing:{row['cik']}:{event}"
                book.setdefault(follow, dict(key=row["key"], ticker=row["ticker"], session=session,
                    source_session=event, recorded_at=stamp.isoformat(), target=target.isoformat(),
                    lane="delayed Form 4", outcome="pending" if stamp < opening else "late"))
        if row["status"] != "NEW 3×" or not row["screenable"]:
            continue
        key = session + ":" + row["cik"]
        if key in book:
            continue
        strong = row.get("up_top")
        if strong is None:  # compatibility with the initial 3.0 packet
            strong = row["direction"] == "UP" and (row.get("close_location") or 0) >= .75
        book[key] = {k: row[k] for k in ("ticker","key","rvol","change_pct","close_location")}
        if decision:
            if session == event:
                filing = decision.get("filing", {}).get("status")
                book[key]["lane"] = "Form 4 by next open" if filing == "matched" else "quiet, unconfirmed"
            else:
                book[key]["lane"] = "excluded crosses" if row.get("review") else "insufficient history"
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
    for cohort in ("Form 4 by next open", "delayed Form 4", "quiet, unconfirmed", "excluded crosses", "insufficient history",
                   "up + top quarter", "other crosses"):
        rows = [x for x in book.values() if cohort in (x.get("lane"), x.get("cohort"))]
        pct = [r["gross_pct"] for r in rows if r["outcome"] == "observed"]
        numbers = [len(rows), len(pct)] + [sum(r["outcome"] == s for r in rows)
                                          for s in ("pending", "missing", "late")]
        results = [f"{fn(pct):+.2f}%" if pct else "—" for fn in (mean, median, min)]
        parts.append("| " + " | ".join([cohort, *map(str, numbers), *results]) + " |")
    parts.extend(["", "The last two rows use the original close-position grouping and overlap the new groups. "
                  "A delayed filing starts its own clock when the report is observable. No earlier return is credited to it."])
    return "\n".join(parts) + "\n"
