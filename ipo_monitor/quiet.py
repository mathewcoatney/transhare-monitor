"""Seven auditable checks for a quiet session and separately disclosed purchases.

Bars describe activity, never participant identity. No future price or later
filing may be attached to an earlier observation in the forward ledger.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_UP
from zoneinfo import ZoneInfo

from .market import sessions

ET = ZoneInfo("America/New_York")
# Unconfirmed patterns remain in the report unless explicitly requested.
SEND_UNCONFIRMED = False
FIELDS = {"rv", "volume_k", "dollars", "gap_bp", "change_bp", "range_bp",
          "high_bp", "low_bp", "prior_rv", "prior_k", "drift_bp", "swing_bp"}
RULES = ("identity", "relative volume", "liquidity", "price action",
         "recent activity", "disclosure", "delivery")


def deadline(session):
    day = date.fromisoformat(session)
    following = sessions(day + timedelta(days=1), day + timedelta(days=10))[0]
    return datetime.combine(following, time(9, 30), ET)


def statistics(bars, days, filed):
    """No raw quote history in the public handoff. Preserve threshold direction."""
    if len(days) != 26 or days[0].isoformat() < filed:
        return None
    data = [bars.get(d) for d in days]
    if any(bar is None or bar.day != day or bar.volume <= 0 for bar, day in zip(data, days)):
        return None

    def rv(i):
        # Truncation preserves exact comparisons against 3x and 10x.
        return 200_000 * data[i].volume // sum(row.volume for row in data[i-20:i])

    def bp(x, base):
        # Away from zero preserves inclusive absolute ceilings.
        return int((x * 10_000 / base).to_integral_value(rounding=ROUND_UP))

    closes = [Decimal(str(row.close)) for row in data]
    last, ref = data[-1], closes[-2]
    op, hi, lo = (Decimal(str(v)) for v in (last.open, last.high, last.low))
    return dict(rv=rv(25), volume_k=last.volume // 1000,
                dollars=int(last.volume * closes[-1]),
                gap_bp=bp(op-ref, ref), change_bp=bp(closes[-1]-ref, ref),
                range_bp=bp(hi-lo, ref), high_bp=bp(hi-ref, ref), low_bp=bp(lo-ref, ref),
                prior_rv=max(rv(i) for i in range(20, 25)),
                prior_k=max(bar.volume for bar in data[20:25]) // 1000,
                drift_bp=bp(ref-closes[19], closes[19]),
                # Floor preserves the strict <40% discontinuity rule.
                swing_bp=max(int(10_000 * abs(b-a) / a) for a, b in zip(closes[:24], closes[1:25])))


def price_checks(s):
    reasons = []
    if abs(s["gap_bp"]) > 500:
        reasons.append("opening gap over 5%")
    if abs(s["change_bp"]) > 500:
        reasons.append("close move over 5%")
    if not 0 < s["range_bp"] <= 1000:
        reasons.append("flat or wide range")
    if s["high_bp"] > 1000 or s["low_bp"] < -1000:
        reasons.append("intraday excursion over 10%")
    return reasons


def reasons(s):
    """Each exclusion has an observable explanation. No inferred insider score."""
    if not s:
        return ["26 consecutive post-filing sessions required"]
    out = []
    if not 30_000 <= s["rv"] < 100_000:
        out.append("extreme RVOL" if s["rv"] >= 100_000 else "below 3×")
    if s["volume_k"] >= 1000:
        out.append("at least 1M shares")
    if not 100_000 <= s["dollars"] < 5_000_000:
        out.append("thin turnover" if s["dollars"] < 100_000 else "turnover at least $5M")
    out += price_checks(s)
    if s["prior_rv"] >= 30_000 or s["prior_k"] >= 1000:
        out.append("another high-volume day in prior five")
    if abs(s["drift_bp"]) > 1000:
        out.append("prior five-session move over 10%")
    if s["swing_bp"] >= 4000:
        out.append("baseline discontinuity")
    return out


def expanded(s):
    return bool(price_checks(s) or s["rv"] >= 30_000 or s["volume_k"] >= 1000
                or s["dollars"] >= 5_000_000)


def windows(bars, days, filed):
    """Revisit up to two earlier sessions for disclosures that arrived later."""
    result = []
    for end in range(max(26, len(days)-2), len(days)+1):
        metrics = statistics(bars, days[end-26:end], filed)
        if not metrics:
            result.clear()
            continue
        result.append(dict(session=days[end-1].isoformat(), stats=metrics))
    return result


def later_move(entries):
    # Even individually quiet days can add up to a material move. Signed
    # basis points round away from zero. Apply the same ±5% limit cumulatively.
    ratio = Decimal(1)
    for item in entries:
        stats = item["stats"]
        ratio *= 1 + Decimal(stats["change_bp"]) / 10000
        if expanded(stats) or abs(ratio - 1) > Decimal("0.05"):
            return True
    return False


def candidate(review):
    for index in range(len(review)-1, -1, -1):
        entry = review[index]
        if not reasons(entry["stats"]):
            return entry, later_move(review[index+1:])
    return None, False


def investigate(row, sec, cutoff):
    from .disclosures import search
    entry, moved = candidate(row.get("review", []))
    if entry and not moved:
        entry["filing"] = search(sec, row["cik"], row["ticker"], entry["session"], cutoff)


def validate_review(review, metric, session, record, cik, cutoff):
    """Reject injected decisions, impossible price paths and cross-issuer filings."""
    from .disclosures import validate_result
    if not isinstance(review, list) or len(review) > 3:
        raise ValueError("Invalid review window count.")
    if not review:
        return
    end = date.fromisoformat(session)
    expected = sessions(end-timedelta(days=60), end)
    for item, day in zip(review, expected[-len(review):]):
        if (not isinstance(item, dict) or set(item) not in ({"session", "stats"}, {"session","stats","filing"})
                or item["session"] != day.isoformat()
                or expected[expected.index(day)-25].isoformat() < record["filed"]):
            raise ValueError("Review sessions must be consecutive, complete and post-filing.")
        s = item["stats"]
        if (not isinstance(s, dict) or set(s) != FIELDS or
                any(type(v) is not int or abs(v) > 10**16 for v in s.values()) or
                any(s[k] < 0 for k in ("rv", "volume_k", "dollars", "range_bp", "prior_k", "prior_rv", "swing_bp"))
                or s["low_bp"] < -10000 or not s["low_bp"] <= s["gap_bp"] <= s["high_bp"]
                or not s["low_bp"] <= s["change_bp"] <= s["high_bp"]
                or abs(s["high_bp"]-s["low_bp"]-s["range_bp"]) > 2):
            raise ValueError("Malformed quiet-volume measurements.")
    for i, nxt in enumerate(review):
        for prev in review[:i]:
            before, after = prev["stats"], nxt["stats"]
            if (after["prior_rv"] < before["rv"] or after["prior_k"] < before["volume_k"]
                    or after["swing_bp"] + 1 < abs(before["change_bp"])):
                raise ValueError("Successive high-volume measurements disagree.")
    if len(review) > 1 and abs(review[-2]["stats"]["rv"] - round(metric["previous_rvol"]*10_000)) > 1:
        raise ValueError("Prior session RVOL does not agree with the rolling window.")
    last = review[-1]["stats"]
    if (abs(last["rv"]-round(metric["rvol"]*10_000)) > 1
            or abs(last["change_bp"]-round(metric["change_pct"]*100)) > 1
            or not 0 <= metric["close_times_volume"]-last["dollars"] <= 1
            or last["prior_rv"]+1 < round(metric["previous_rvol"]*10_000)
            or (last["rv"] >= 30_000) != (metric["status"] in {"CONTINUATION","NEW 3×"})
            or (not reasons(last) and metric["status"] != "NEW 3×")):
        raise ValueError("Quiet-volume inputs conflict with the market summary.")
    event, moved = candidate(review)
    for item in review:
        if item is event and not moved:
            validate_result(item.get("filing"), cik, item["session"], cutoff, record["ticker"])
        elif "filing" in item:
            raise ValueError("Misplaced ownership evidence.")


def decide(row, session, at, seen, *, send_unconfirmed=None):
    """Distinguish the event date, public evidence time and delivery cutoff."""
    if not row.get("screenable") or row.get("halts") or row.get("status") not in {"NEW 3×","CONTINUATION","BELOW 3×"}:
        return dict(route="held", reasons=[row.get("status", "unverified")])
    review = row.get("review", [])
    if not review or review[-1]["session"] != session:
        return dict(route="excluded", reasons=["no verified 26-session window"])
    event, moved = candidate(review)
    if event is None:
        return dict(route="excluded", reasons=reasons(review[-1]["stats"]))
    decision = dict(event, route="research", reasons=[])
    filing = event.get("filing", {})
    status = filing.get("status", "unavailable")
    if moved:
        decision.update(route="expanded", reasons=["subsequent price or volume expansion"])
    elif at >= deadline(session):
        decision.update(route="late", reasons=["next opening bell passed"])
    elif status == "matched" and filing.get("evidence"):
        decision["route"] = "matched"
    elif (SEND_UNCONFIRMED if send_unconfirmed is None else send_unconfirmed) and status == "none" and event["session"] == session:
        decision["route"] = "watch"
    else:
        decision["reasons"].append({"none":"no qualifying public purchase found", "amendment":"amendment requires review"}.get(status, "purchase evidence unavailable"))
    if decision["route"] in {"watch", "matched"}:
        key = f"{row['cik']}:{event['session']}:{decision['route']}"
        if key in seen:
            decision.update(route="duplicate", reasons=["previously delivered"])
        else:
            decision["receipt_key"] = key
    return decision
