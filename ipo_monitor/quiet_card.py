"""One Discord digest of preclassified quiet sessions and new halt notices."""
from __future__ import annotations

from decimal import Decimal
from urllib.parse import quote

from .market import HALT_PAGE
from .presentation import _sec_url, clean_symbol, exchange_prefix, md

_LIST = "https://raw.githubusercontent.com/mathewcoatney/transhare-monitor/main/research/tradingview-listed.txt"
_RUNS = "https://github.com/mathewcoatney/transhare-monitor/actions/workflows/monitor.yml"
_MAX_EVENTS = 8
_MAX_HOLDS = 5


def _eligible(row):
    # The screen and snapshot validator own the numeric and filing rules.
    # Never infer a route from the older, broader volume-cross status.
    quiet = row.get("quiet") or {}
    if (row.get("screenable") is not True or row.get("halts")
            or not quiet.get("session") or not quiet.get("stats")):
        return False
    filing = quiet.get("filing") or {}
    evidence = filing.get("evidence")
    if quiet.get("route") == "watch":
        return filing.get("status") == "none" and evidence is None
    return (quiet.get("route") == "matched" and filing.get("status") == "matched"
            and isinstance(evidence, dict) and evidence.get("ticker") == row.get("ticker")
            and evidence.get("transaction_date") == quiet["session"]
            and isinstance(evidence.get("filed"), str) and evidence["filed"] >= quiet["session"]
            and all(type(evidence.get(k)) in (float, int) and 0 < evidence[k] < 10**32
                    for k in ("shares", "price"))
            and isinstance(evidence.get("url"), str)
            and 0 < len(_sec_url(evidence["url"])) <= 150)


def _ranked(rows):
    # Stable within each group. A larger multiple earns no extra priority.
    return sorted(filter(_eligible, rows), key=lambda r: r["quiet"]["route"] != "matched")


def selected(rows):
    """Use the same eight rows for the digest and its delivery receipt."""
    return _ranked(rows)[:_MAX_EVENTS]


def _units(text):
    return len(text.encode("utf-16-le")) // 2


def _hold(row):
    notices = sorted({f"{h['date']} · {h['code']} · {h['reason']}" for h in row["halts"]})
    value = md(", ".join(notices), 160)
    if _units(value) > 160:
        value = md(", ".join(notices), 80)
    return {"name": "HOLD  /  " + md(row["ticker"], 12), "value": value}


def _amount(value, *, price=False):
    number = Decimal(str(value))
    if number.adjusted() < -32:
        return str(number)
    if price and number.as_tuple().exponent >= -2:
        return f"{number:,.2f}"
    return f"{number.normalize():,f}"


def _event(row, budget):
    quiet = row["quiet"]
    stats = quiet["stats"]
    symbol, exchange = clean_symbol(row["ticker"]), exchange_prefix(row["exchange"])
    agent = md(row.get("agent"), 24).split()
    matched = quiet["route"] == "matched"
    label = "Form 4 match" if matched else "Watch only"
    name = f"{symbol}  ·  {label}  ·  Session {md(quiet['session'], 10)}"
    volume = f"≥{stats['volume_k']:,}k" if stats["volume_k"] else "<1k"

    # Avoid rounding a qualifying 9.9999× into the excluded 10× bucket.
    ratio = stats['rv'] / 10000
    rvol = f"{ratio:.4f}" if 9.995 <= ratio < 10 else f"{ratio:.2f}"
    lines = [
        f"**{rvol}× RVOL** · {volume} shares"
        f" · ${stats['dollars']:,} close × volume",
        f"Gap {stats['gap_bp'] / 100:+.2f}% · Close change {stats['change_bp'] / 100:+.2f}%"
        f" · Range {stats['range_bp'] / 100:.2f}%",
    ]
    if matched:
        evidence = quiet["filing"]["evidence"]
        shares = _amount(evidence["shares"])
        price = _amount(evidence["price"], price=True)
        lines.append(f"[Form 4]({_sec_url(evidence['url'])}) filed {md(evidence['filed'], 10)}"
                     f" · Purchase (P) · {shares} shares at ${price}")
    else:
        lines.append("No qualifying Form 4 found in this scan.")

    chart = "https://www.tradingview.com/chart/?symbol=" + quote(exchange + ":" + symbol, safe="")
    links = [f"[Chart]({chart})"] if symbol and exchange else []
    cik = str(row.get("cik", ""))
    if cik.isascii() and cik.isdigit() and len(cik) <= 10:
        links.append(f"[Filings](https://www.sec.gov/edgar/browse/?CIK={int(cik)}&owner=include)")
    ipo = _sec_url(row.get("url", ""))
    if ipo:
        links.append(f"[IPO]({ipo})")
    # Leave room for all five holds, eight events and verification links.
    # Drop optional links whole, preserving the primary Form 4 citation.
    value = "\n".join(lines)
    details = [f"{agent[0]} at IPO"] if agent else []
    for link in links:
        if _units(name + value + "\n" + " · ".join(details + [link])) <= budget:
            details.append(link)
    if details:
        value += "\n" + " · ".join(details)
    return {"name": name, "value": value}


def digest(rows, session, stamp, partial=False, held=None):
    """Render only when fresh halt coverage and something new are available."""
    if not stamp:
        return None
    fresh = _ranked(rows)
    if held is None:
        held = [r for r in rows if r.get("halts")]
    if not (fresh or held):
        return None

    matches = sum(r["quiet"]["route"] == "matched" for r in fresh)
    watches = len(fresh) - matches
    counts = [f"{matches} new Form 4 match{'es' if matches != 1 else ''}"]
    if watches:
        counts.append(f"{watches} watch only")
    if held:
        counts.append(f"{len(held)} new halt notice{'s' if len(held) != 1 else ''}")
    extra = max(0, len(fresh) - _MAX_EVENTS) + max(0, len(held) - _MAX_HOLDS)
    if extra:
        counts.append(f"{extra} more in report")
    description = ["**Partial data • inspect coverage**"] if partial else []
    description.append(" · ".join(counts))
    if fresh:
        description.append("RVOL compares each session with its prior 20-session average.")
    if matches:
        description.append("Code P can include private purchases. Each match shows one transaction. "
                           "Its contribution to the day's volume is unknown.")

    # Reserve 2,000 UTF-16 units for the notices, heading, footer and links.
    # With few results, use the spare room for the additional source links.
    visible = fresh[:_MAX_EVENTS]
    budget = min(1000, 4000 // max(1, len(visible)))
    fields = [_event(row, budget) for row in visible]
    fields.extend(_hold(row) for row in held[:_MAX_HOLDS])
    fields.append({"name": "Check today's gap and current halts", "value":
                   f"[Nasdaq halts]({HALT_PAGE}) · [Research list]({_LIST}) · [Run reports]({_RUNS})"})
    title = "Quiet volume" if fresh else "Halt review"
    embed = {"title": f"{title}  /  Through {md(session, 10)}",
             "description": "\n".join(description), "fields": fields,
             "color": 0xD99551 if held else 0x47B6BC,
             "footer": {"text": f"Paper research only • Halt snapshot {md(stamp[:16], 16)} UTC"}}
    return {"username": "Transhare • Volume review", "allowed_mentions": {"parse": []},
            "embeds": [embed]}
