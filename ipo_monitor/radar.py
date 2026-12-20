"""Post-IPO follow-through. One prior-session volume digest, separate from IPO introductions."""
from __future__ import annotations

import argparse
import copy
import json
import logging
import os
import re
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import quiet
from .quiet_card import digest, selected
from .analysis import analyze_filing
from .delivery import DiscordWebhook
from .forward import observe, scorecard
from .market import (DIRECTORY, HALTS, HALT_PAGE, LISTINGS, STATUS, DataError, MarketClient,
                     measure, parse_directory, parse_halts, sec_pairs, sessions)
from .persistence import GitCheckpoint
from .presentation import clean_symbol, exchange_prefix, md
from .sec import FINALS, SecClient, SecError
from .state import StateStore

ROOT = Path("research")
LIST_PATH = ROOT / "tradingview-listed.txt"
RAW_LIST = "https://raw.githubusercontent.com/mathewcoatney/transhare-monitor/main/research/tradingview-listed.txt"
RUNS = "https://github.com/mathewcoatney/transhare-monitor/actions/workflows/monitor.yml"
EDGAR = "TranshareMonitor/3.0 (+https://github.com/mathewcoatney/transhare-monitor/issues)"
ET = ZoneInfo("America/New_York")


def final_record(sec, filing):
    """Reconstruct the IPO at the final prospectus date. Later 10-Ks are expected."""
    history = sec.history(filing.cik)
    f = sec.resolve(filing, history)
    if f.form not in FINALS or f.form != filing.form or f.cik != filing.cik or f.filed != filing.filed:
        raise DataError("Final disagrees with canonical SEC metadata.")
    a = analyze_filing(f, sec.document(f), history, as_of=date.fromisoformat(f.filed))
    record = dict(filed=f.filed, disposition=a.disposition, url=f.url)
    if a.eligible:
        record.update(ticker=clean_symbol(a.ticker), exchange=exchange_prefix(a.exchange),
                      agent=a.transfer_agent, spac=a.is_spac, issuer=a.company)
        if a.facts["ipo"].value == "First listed public offering":
            record["offering_type"] = "First listed public offering"
        for field in ["offered_shares", "offer_price", "underwriter", "operations", "domicile"]:
            if field in a.facts:
                record[field] = a.facts[field].value
    else:
        record["reason"] = a.reasons[0]
    return record


def inventory(sec, today, cache, errors):
    # Re-query the entire window to pick up late indexing and removals. Only
    # reconstruct newly seen accessions. The seed is public SEC evidence only.
    start = today - timedelta(days=729)
    hits = sec.search(start, today, forms=FINALS)
    if not hits and cache:
        raise DataError("Unexpectedly empty two-year discovery. Keeping prior coverage.")
    expected = {key for key, item in cache.items() if item.get("disposition") == "eligible"
                and start.isoformat() <= item["filed"] <= today.isoformat()}
    missing = expected.difference(f.key for f in hits)
    if missing:
        raise DataError(f"SEC search lost {len(missing)} in-window qualified filings. Inspect {min(missing)}.")
    result = {}
    for filing in hits:
        try:
            item = cache.get(filing.key)
            if item is None:
                item = final_record(sec, filing)
            if (item["filed"] != filing.filed or not item["url"].startswith(filing.directory_url + "/")
                    or item["disposition"] not in {"eligible", "review", "rejected"}):
                raise DataError("Cached prospectus does not match the filing.")
            result[filing.key] = item
        except (SecError, ValueError) as exc:
            errors.append(f"{filing.key} · {exc}")
    return result


def universe(records, pairs, directory):
    """Require the original symbol, current CIK, and exact exchange listing.
    Avoid silently switching post-merger symbols or converting units to shares.
    """
    rows, seen = [], set()
    for key, record in sorted(records.items(), key=lambda p: (p[1]["filed"], p[0])):
        if record["disposition"] != "eligible":
            continue
        cik = key.split(":")[0]
        symbol, exchange = record["ticker"], record["exchange"]
        line = dict(record, cik=cik, key=key, listed=False, screenable=False)
        rows.append(line)
        info = directory.get(symbol)
        pair = (cik, symbol, "NYSE" if exchange == "AMEX" else exchange)
        if cik in seen:
            line["status"] = "HOLD • additional final"
        elif not symbol or not exchange or clean_symbol(symbol) != symbol:
            line["status"] = "HOLD • unconfirmed instrument"
        elif (not info or exchange != info[0]
              or (pair not in pairs and (cik, symbol, exchange) not in pairs)):
            line["status"] = "HOLD • identity or venue not matched"
        else:
            seen.add(cik)
            line["listed"] = True
            line["instrument"] = info[2]
            flag = info[1]
            if record["spac"] or re.search(r"\b(?:warrants?|units?|rights?|preferred|debentures?)\b", info[2], re.I):
                line["status"] = "SEPARATE • SPAC or other security"
            elif flag in STATUS or (exchange == "NASDAQ" and flag != "N"):
                line["status"] = "HOLD • Nasdaq " + STATUS.get(flag, "unknown financial status")
            elif not re.fullmatch(r"[A-Z][A-Z0-9]{0,5}", symbol):
                line["status"] = "HOLD • unsupported symbol format"
            else:
                line["screenable"] = True
                line["status"] = "WAIT • market checks incomplete"
    return rows


def screen(rows, market, today, errors, now, prepared=None, *, sec=None, cutoff=None):
    days = sessions(today - timedelta(days=60), today - timedelta(days=1))[-28:]
    as_of = days[-1].isoformat()
    # Fetch the halt snapshot AFTER slower price reads. No quotation-only
    # event or scheduled restart is treated as evidence of resumed trading.
    for row in rows:
        if not row["screenable"]:
            continue
        ticker = row["ticker"]
        try:
            if row["filed"] > days[-22].isoformat():
                row.update(measure({}, days, row["filed"]))
                continue
            if prepared is not None:
                metric = prepared.get(row["key"])
                if not metric or metric.get("status", "").startswith("HOLD"):
                    row["status"] = "HOLD • no verified volume window"
                    continue
                row.update(metric)
                continue
            bars = market.history(ticker, days[0], days[-1])
            row.update(measure(bars, days, row["filed"]))
            if "rvol" in row:
                row["review"] = quiet.windows(bars, days, row["filed"])
                quiet.investigate(row, sec, cutoff or now())
        except (ValueError, OSError) as exc:
            row["status"] = "HOLD • history unavailable"
            errors.append(f"{ticker} · {exc}")
    try:
        raw = market.fetch(HALTS)
        stamp, halts = parse_halts(raw, now())
    except (ValueError, OSError) as exc:
        stamp, halts = "", {}
        errors.append(f"Halt coverage unavailable · {exc}")
    for row in rows:
        if not row["listed"]:
            continue
        if not stamp:
            row.update(status="HOLD • halt feed unverified", screenable=False)
        elif row["ticker"] in halts:
            items = halts[row["ticker"]]
            codes = sorted(set(x["code"] for x in items))
            row.update(status="HOLD • halt record " + ", ".join(codes), halts=items, screenable=False)
    return as_of, stamp


def listed_text(rows):
    # Keep the research list even when a name has a financial or halt flag.
    names = sorted({r["exchange"] + ":" + r["ticker"] for r in rows if r["listed"] and not r["spac"]
                    and not r["status"].startswith("SEPARATE")
                    and not re.search(r"\b(?:warrants?|units?|rights?|preferred|debentures?)\b",
                                      r.get("instrument", ""), re.I)})
    return ",".join(names) + ("\n" if names else "")


def new_halts(rows, store):
    # Keep blocking every matched notice. Announce each newly observed code once.
    known = {fingerprint for event in store["outbox"].values() if event["status"] == "sent"
             for fingerprint in event.get("halt_keys", [])}
    held = []
    for row in rows:
        keys = [f"{row['cik']}:{row['ticker']}:{h['date']}:{h['time_et']}:{h['code']}"
                for h in row.get("halts", [])]
        if set(keys) - known:
            held.append(dict(row, halt_keys=keys))
    return held


def deliver_once(store, webhook, session, payload, now, halt_keys=(), quiet_keys=(), halt_only=None, *, namespace="volume"):
    """A separate receipt per closed session. Never replay an unconfirmed POST."""
    box = store.data["outbox"]
    key = namespace + ":" + session
    old = box.get(key, {})
    if old.get("status") == "sent":
        return "already sent"
    if any(e["status"] in {"sending", "uncertain"} for e in box.values()):
        return "uncertain"
    if not payload:
        return "quiet"
    if old.get("next_attempt_at") and now() < datetime.fromisoformat(old["next_attempt_at"]):
        return "cooldown"
    event = dict(cik="aggregate", filing_key=key, payload=payload, status="sending",
                 attempted_at=now().isoformat(), halt_keys=list(halt_keys), quiet_keys=list(quiet_keys))
    box[key] = event
    store.save()

    # A rebase or Discord cooldown can straddle the next opening bell. Check
    # immediately before every POST. An ambiguous response is never replayed.
    def timely():
        return now() < quiet.deadline(session)

    if quiet_keys and not timely():
        event.update(status="cancelled", error="Opening bell passed before delivery.")
        store.save()
        return deliver_once(store, webhook, session, halt_only, now, halt_keys)
    if quiet_keys and isinstance(webhook, DiscordWebhook):
        result = webhook.send(payload, before_post=timely)
    else:
        result = webhook.send(payload)
    event.update(status=result.status, message_id=result.message_id, error=result.error)
    if result.retry_after is not None:
        event["next_attempt_at"] = (now() + timedelta(seconds=result.retry_after)).isoformat()
    if result.status == "sent":
        event["sent_at"] = now().isoformat()
    store.save()
    if result.status == "cancelled" and quiet_keys:
        return deliver_once(store, webhook, session, halt_only, now, halt_keys)
    return result.status


def report(rows, summary):
    lines = ["# Post-IPO volume review", "",
             f"Completed session **{summary['session']}** • {summary['screened']} measured • "
             f"{summary['crosses']} new 3× events • {summary['held']} held • {summary['delivery']}", "",
             f"Nasdaq halt snapshot UTC {summary['halt_snapshot'] or 'UNAVAILABLE'}. "
             "A missing record or a scheduled restart cannot establish tradability.", "",
             f"[Current halt notices]({HALT_PAGE}) · [Listed research universe]({RAW_LIST})", ""]
    if summary["errors"]:
        lines += ["**Partial coverage**", ""] + ["- " + md(e) for e in summary["errors"]] + [""]
    lines += ["## Quiet relative volume", "",
              f"{summary['quiet_candidates']} new quiet sessions • {summary['purchase_matches']} eligible Form 4 matches • "
              f"{summary['late']} late • {summary['disclosure_unavailable']} disclosure checks unavailable", "",
              "Only qualifying direct Form 4 purchases are matched. Code P includes private purchases. "
              "The trading tape cannot identify buyers. Current-session gaps must be checked separately.", "",
              "| Symbol | Event | RVOL | Shares, thousands (floor) | Gap | Close Δ | Range | Routing or exclusion |",
              "|---|---|---:|---:|---:|---:|---:|---|"]
    for r in rows:
        decision = r["quiet"]
        if r["status"] != "NEW 3×" and not decision.get("session"):
            continue
        tape = decision.get("stats") or (r.get("review") or [{}])[-1].get("stats")
        metrics = (f"{tape['rv']/10000:.2f}× | {tape['volume_k']} | {tape['gap_bp']/100:+.2f}% | "
                   f"{tape['change_bp']/100:+.2f}% | {tape['range_bp']/100:.2f}%") if tape else "— | — | — | — | —"
        detail = md(" · ".join([decision["route"], *decision["reasons"]]), 260)
        evidence = decision.get("filing", {}).get("evidence")
        if evidence:
            detail += f" [Form 4 filed {evidence['filed']}]({evidence['url']})"
        lines.append(f"| {r['ticker']} | {decision.get('session', summary['session'])} | {metrics} | {detail} |")
    lines += ["", "The quiet TradingView file includes research candidates without filing confirmation. "
              "The full table also includes extended moves excluded from the quiet screen.", "",
              "| Symbol | Agent at IPO | Final filed | Volume / 20 | Δ close | Close in range | Status |",
              "| --- | --- | --- | ---: | ---: | ---: | --- |"]
    for row in sorted(rows, key=lambda r: (not bool(r.get("halts")), r["status"] != "NEW 3×", -r.get("rvol", 0))):
        name = row["ticker"] or md(row["issuer"], 40)
        pos = row.get("close_location")
        location = f"{pos:.0%}" if pos is not None else "—"
        ratio = f"{row['rvol']:.2f}×" if "rvol" in row else "—"
        change = f"{row['change_pct']:+.2f}%" if "change_pct" in row else "—"
        lines.append(f"| [{name}]({row['url']}) | {row['agent'].split()[0]} | {row['filed']} "
                     f"| {ratio} | {change} | {location} | {md(row['status'])} |")
    lines += ["", "A new cross moves from below 3× to at least 3× the preceding 20-session mean. "
              "The close's position is measured from session low to high. Neither predicts direction. "
              "The listing check uses current identifiers. Verify splits, recent supply, spread and venue before studying execution.", ""]
    return "\n".join(lines)


def run(sec, market, store, seed, out, *, webhook=None, now=lambda: datetime.now(timezone.utc),
        publish=None, packet=None, cutoff=None):
    today = now().astimezone(ET).date()
    errors = []
    state = store.data if webhook else copy.deepcopy(store.data)
    cache = {**seed, **state.get("recent_finals", {})}
    prepared = None
    if packet is not None:
        if packet["session"] != sessions(today - timedelta(days=10), today - timedelta(days=1))[-1].isoformat():
            raise DataError("Wrong daily session in volume snapshot.")
        records = {k: seed[k] for k in packet["seed_keys"]}
        records.update(packet["other_finals"])
        pairs = {tuple(pair) for pair in packet["matched"]}
        prepared = {k: dict(m, review=packet.get("quiet_reviews", {}).get(k, []))
                    for k, m in packet["metrics"].items()}
    else:
        records = inventory(sec, today, cache, errors)
        pairs = sec_pairs(sec.json(LISTINGS))
    discovery_complete = not errors
    directory = parse_directory(market.fetch(DIRECTORY), today)
    rows = universe(records, pairs, directory)
    if records and not any(r["listed"] for r in rows):
        raise DataError("No matched securities. Check directory coverage before updating the list.")
    session, stamp = screen(rows, market, today, errors, now, prepared, sec=sec, cutoff=cutoff)
    seen = {event for message in state["outbox"].values() if message["status"] == "sent"
            for event in message.get("quiet_keys", [])}
    decision_time = now()
    for row in rows:
        row["quiet"] = quiet.decide(row, session, decision_time, seen)
        if errors and row["quiet"]["route"] in {"matched","watch"}:
            row["quiet"].update(route="held", reasons=["incomplete scan"])
    review_rows = [r for r in rows if r["quiet"]["route"] in {"matched","watch","research","late"}]
    watches = [r for r in review_rows if r["quiet"]["session"] == session]
    text = listed_text(rows)
    held = new_halts(rows, state)
    payload = digest(rows, session, stamp, partial=bool(errors), held=held)
    if state["outbox"].get("volume:" + session, {}).get("status") == "sent":
        payload = None
    summary = dict(session=session, halt_snapshot=stamp, finals=len(records),
                   quiet_candidates=len(watches),
                   purchase_matches=sum(r["quiet"]["route"] == "matched" for r in rows),
                   quiet_eligible=len(selected(rows)), late=sum(r["quiet"]["route"] == "late" for r in rows),
                   disclosure_unavailable=sum(r["quiet"].get("filing", {}).get("status") == "unavailable" for r in rows),
                   newly_seen_halts=len(held), research_symbols=len(text.strip().split(",")) if text else 0,
                   dispositions=dict(Counter(v["disposition"] for v in records.values())),
                   listed=sum(r["listed"] for r in rows), screened=sum("rvol" in r for r in rows),
                   crosses=sum(r["status"] == "NEW 3×" for r in rows),
                   held=sum(r["status"].startswith("HOLD") for r in rows),
                   delivery="preview" if payload else "quiet", errors=errors)
    out.mkdir(parents=True, exist_ok=True)
    (out / "tradingview-listed.txt").write_text(text)
    study = sorted({r["exchange"] + ":" + r["ticker"] for r in watches})
    (out / "tradingview-quiet.txt").write_text(",".join(study) + ("\n" if study else ""))
    (out / "volume.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False) + "\n")
    (out / "volume-preview.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    (out / "finals.json").write_text(json.dumps(records, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    book = state.setdefault("observations", {})
    if stamp and not errors:
        observe(book, rows, session, now())
    (out / "forward.json").write_text(json.dumps(book, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    if webhook:
        if publish and text and discovery_complete:
            publish(text)
        state["recent_finals"] = {k: v for k, v in records.items() if k not in seed}
        state["last_run"] = summary
        store.save()
        keys = [key for row in held[:5] for key in row["halt_keys"]]
        signals = [r["quiet"]["receipt_key"] for r in selected(rows)]
        halt_only = digest([], session, stamp, partial=bool(errors), held=held)
        summary["delivery"] = deliver_once(store, webhook, session, payload, now, keys, signals, halt_only)
        if summary["delivery"] in {"failed", "uncertain", "cooldown"}:
            errors.append("Discord volume digest " + summary["delivery"])
    summary["healthy"] = not errors
    if webhook:
        store.save()
    (out / "volume-health.json").write_text(json.dumps(summary, indent=2) + "\n")
    (out / "volume.md").write_text(report(rows, summary) + "\n" + scorecard(book), encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deliver", action="store_true", help="Enable durable scheduled digest on main.")
    args = parser.parse_args()
    try:
        path = Path("market_state.json")
        webhook = commit = publish = None
        if args.deliver:
            webhook = DiscordWebhook(os.environ.get("DISCORD_WEBHOOK_URL", ""))
            commit = GitCheckpoint(Path.cwd(), path)
            def publish(text):
                if LIST_PATH.exists() and LIST_PATH.read_text() == text:
                    return
                checkpoint = GitCheckpoint(Path.cwd(), LIST_PATH)
                LIST_PATH.write_text(text)
                checkpoint()
        store = StateStore(path, checkpoint=commit)
        with (ROOT / "finals.json").open(encoding="utf-8") as f:
            seed = json.load(f)
        summary = run(SecClient(os.getenv("SEC_USER_AGENT") or EDGAR), MarketClient(),
                      store, seed, Path("output"), webhook=webhook, publish=publish)
        print(json.dumps(summary, indent=2))
        return int(not summary["healthy"])
    except (ValueError, RuntimeError, OSError) as exc:
        logging.error("Volume screen stopped safely: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
