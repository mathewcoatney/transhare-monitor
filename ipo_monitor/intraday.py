"""Publish new SEC accessions independently of the daily research run."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from . import daily, filing_receipts as receipts, listings, weekday
from .delivery import DiscordWebhook
from .models import Filing
from .persistence import GitCheckpoint
from .presentation import clean_symbol, md, plain
from .sec import ACCESSION, AGENTS, SecAccessLimit, SecClient, SecError, SecUnavailable, valid_document
from .state import _read_json

PACKET = Path("output/filings.json")
REQUEST = Path("research/intraday-request.json")
CHECKPOINT_INTERVAL = timedelta(minutes=25)
NAMES = {"Transhare": "Transhare", "VStock": "VStock", "V Stock": "VStock"}
QUERIES = (*AGENTS, *listings.SIGNALS)
CLOCK = weekday.CT


def open_date(stamp):
    day = weekday.open_day(stamp)
    # Cover EDGAR operating hours and an extra hour for index lag.
    if day and 5 <= stamp.astimezone(CLOCK).hour < 22:
        return day
    return None


def window(state, day):
    first = date.fromisoformat(state["launch"]["date"])
    last = state["last_complete_scan_utc"]
    if not last:
        return first
    stamp = datetime.fromisoformat(last)
    if not stamp.tzinfo or not first <= stamp.astimezone(CLOCK).date() <= day:
        raise ValueError("Invalid filing coverage date.")
    return max(first, stamp.astimezone(CLOCK).date() - timedelta(days=7))


def covered(state):
    return (set(state["launch"]["baseline"]) | receipts.daily_covered()
            | {a for a, r in state["outbox"].items() if r["status"] in receipts.BLOCKED})


def discover(sec, start, day, known):
    """Search every form and attachment. A separate issuer join covers unnamed exchange events."""
    counts, errors, items = {}, [], {}
    exchange = defaultdict(dict)
    details = {}

    def add(f, name, prior=None):
        label, doc = details.get(f.key, ("", ""))
        row = items.setdefault(f.accession, dict(filing=f.to_dict(), issuer=plain(label)[:190],
                              document=doc, names=[], earlier={}, ticker=""))
        if (row["filing"]["form"], row["filing"]["filed"]) != (f.form, f.filed):
            raise SecError("SEC searches disagree on a filing identity.")
        if name not in row["names"]:
            row["names"].append(name)
        if prior:
            row["earlier"][name] = prior.to_dict()

    stopped = False
    for query in QUERIES:
        if stopped:
            errors.append(query)
            continue
        try:
            by_name = query in AGENTS
            args = {"name": query} if by_name else {"form": query}
            hits = sec.listing_hits(start, day, details=details, **args)
            counts[query] = len({f.accession for f in hits})
            for f in hits:
                if f.accession in known:
                    continue
                if by_name:
                    add(f, NAMES[query])
                elif f.accession not in items:
                    exchange[f.cik][f.accession] = f
        except (SecError, ValueError, KeyError, TypeError, OSError) as exc:
            errors.append(query)
            # Do not continue sending queries through access limits or long cooldowns.
            stopped = isinstance(exc, SecAccessLimit)
            detail = str(exc) if isinstance(exc, SecUnavailable) else type(exc).__name__
            daily.report(f"SEC source failed · {query} · {detail}")

    # A CERT may never mention the agent. Connect it to an actual earlier
    # filing for the same CIK, with a link and an explicit historical label.
    ciks = sorted(exchange)
    for offset in range(0, len(ciks), 25):
        group = ciks[offset:offset + 25]
        for query in AGENTS:
            if stopped:
                errors.append("history")
                break
            try:
                hits = sec.listing_hits(start - timedelta(days=729), day, name=query, ciks=group)
                for prev in sorted(hits, key=lambda f: (f.filed, f.accession)):
                    for f in exchange.get(prev.cik, {}).values():
                        if (0 <= (date.fromisoformat(f.filed) - date.fromisoformat(prev.filed)).days < 730
                                and f.accession != prev.accession):
                            add(f, NAMES[query], prev)
            except (SecError, ValueError, KeyError, TypeError, OSError) as exc:
                errors.append("history")
                stopped = isinstance(exc, SecAccessLimit)
                daily.report(f"SEC issuer history failed · {query} · {type(exc).__name__}")
    return items, counts, sorted(set(errors))


def enrich(sec, item):
    """Best-effort ticker and acceptance time. No dependence on price or exchange data."""
    f = Filing.from_dict(item["filing"])
    try:
        h = sec.history(f.cik, since=date.fromisoformat(f.filed))
        exact = next((v for v in h.filings if v.key == f.key and v.form == f.form and v.filed == f.filed), None)
        if not exact:
            return
        item["issuer"] = plain(h.name)[:190]
        item["filing"]["accepted_at"] = exact.accepted_at
        if len(h.tickers) == 1:
            item["ticker"] = clean_symbol(h.tickers[0])
    except SecAccessLimit:
        raise
    except (SecError, ValueError, TypeError, OSError):
        pass  # A new filing can be in search before issuer metadata agrees.


def validate(row, start, day):
    f = Filing.from_dict(row["filing"])
    if (not re.fullmatch(r"[0-9]{10}", f.cik) or not int(f.cik) or not ACCESSION.fullmatch(f.accession)
            or not 0 < len(f.form) <= 50 or not start <= date.fromisoformat(f.filed) <= day
            or not row["names"] or not set(row["names"]) <= set(NAMES.values())
            or row["ticker"] != clean_symbol(row["ticker"]) or len(row["issuer"]) > 190
            or (row["document"] and (not valid_document(row["document"]) or len(row["document"]) > 165))):
        raise ValueError("Malformed filing evidence.")
    if row["earlier"]:
        if f.form not in listings.EXCHANGE_FORMS or set(row["earlier"]) != set(row["names"]):
            raise ValueError("Invalid exchange association.")
        for proof in row["earlier"].values():
            p = Filing.from_dict(proof)
            if (p.cik != f.cik or not ACCESSION.fullmatch(p.accession) or p.accession == f.accession
                    or not 0 <= (date.fromisoformat(f.filed) - date.fromisoformat(p.filed)).days < 730):
                raise ValueError("Mismatched prior evidence.")
    return f


def card(row):
    f = Filing.from_dict(row["filing"])
    agent = " + ".join(sorted(row["names"]))
    symbol = (row["ticker"] + "  ·  ") if row["ticker"] else ""
    title = f"{symbol}{md(f.form, 50)}  ·  {agent}"
    issuer = md(row["issuer"], 190) or "CIK " + f.cik
    context = "EDGAR found the name in this filing or an attachment. The agent’s role needs review."
    links = [f"[Open filing]({f.index_url})"]
    if row["earlier"]:
        context = "Exchange filing for an issuer with an earlier name match. Check the current agent and listing status."
        for name, data in sorted(row["earlier"].items()):
            prior = Filing.from_dict(data)
            links.append(f"[{name} · {prior.filed}]({prior.index_url})")
    elif row["document"]:
        links.append(f"[Matching document]({f.directory_url}/{row['document']})")
    stamp = "Filed " + f.filed
    if f.accepted_at:
        try:
            value = datetime.fromisoformat(f.accepted_at.replace("Z", "+00:00"))
            if value.tzinfo:
                stamp += value.astimezone(CLOCK).strftime("  ·  Accepted %b %d at %I:%M %p CT")
        except ValueError:
            pass
    return {"username": "Transhare • SEC filings", "allowed_mentions": {"parse": []}, "embeds": [{
        "title": title, "url": f.index_url, "color": 0xE2A242 if row["earlier"] else 0x51BFD1,
        "description": f"**{issuer}**\n{stamp}\n\n{context}\n\n" + "  ·  ".join(links),
        "footer": {"text": f"SEC  •  {f.accession}  •  CIK {f.cik}"}}]}


def collect(sec, state, clock):
    day = clock.astimezone(CLOCK).date()
    start = window(state, day)
    if start > day:
        raise ValueError("Future intraday launch date.")
    known = covered(state)
    rows, counts, errors = discover(sec, start, day, known)
    metadata = not errors
    for acc, row in rows.items():
        if validate(row, start, day).accession != acc:
            raise ValueError("Incorrect accession key.")
        if metadata:
            try:
                enrich(sec, row)
            except SecAccessLimit:
                metadata = False
    daily.report(f"Intraday SEC · {start} through {day} · {len(rows)} new · "
                 f"{sec.requests} requests · {json.dumps(counts, sort_keys=True)}")
    if errors:
        daily.report("Incomplete SEC coverage · " + ", ".join(errors))
    return dict(start=start.isoformat(), day=day.isoformat(), collected_at=clock.isoformat(),
                rows=rows, counts=counts, errors=errors)


def owner_request(env):
    """The only permitted wake-up commit is one owner change to the request marker."""
    before, after = env.get("BEFORE_SHA", ""), env.get("GITHUB_SHA", "")
    if (env.get("GITHUB_ACTOR") != daily.OWNER or env.get("PUSH_FORCED") != "false"
            or not all(daily.SHA.fullmatch(v) and int(v, 16) for v in (before, after))
            or not REQUEST.is_file() or REQUEST.is_symlink() or REQUEST.stat().st_size > 512):
        return False

    def git(*args):
        return subprocess.check_output(["git", *args], timeout=20)

    return (git("show", "-s", "--format=%P", after).decode().strip() == before
            and git("diff", "--no-renames", "--name-only", "-z", before, after, "--") == bytes(REQUEST) + b"\0"
            and git("show", f"{after}:{REQUEST}") == REQUEST.read_bytes())


def trigger(env, clock):
    if (env.get("GITHUB_REPOSITORY") != daily.REPOSITORY or env.get("GITHUB_REF") != "refs/heads/main"
            or not re.fullmatch(r"\d+", env["GITHUB_RUN_ID"])):
        raise ValueError("Intraday publication requires the original repository and main.")
    day = open_date(clock)
    if not day:
        return None
    event = env["GITHUB_EVENT_NAME"]
    if event == "schedule":
        return "schedule"
    if event == "workflow_dispatch":
        if env.get("DELIVER_INPUT") == "true" and env.get("GITHUB_ACTOR") == daily.OWNER:
            return "manual"
        return "preview"
    if event == "push" and owner_request(env):
        data = _read_json(REQUEST)
        sent = datetime.fromisoformat(data["requested_at"])
        if (list(data) == ["requested_at"] and sent.tzinfo and open_date(sent) == day
                and timedelta(minutes=-2) <= clock - sent < timedelta(hours=1)):
            return "request"
    return None


def prepare(env, preview=False):
    clock = weekday.now()
    source = "preview" if preview else trigger(env, clock)
    if not source:
        daily.report("Outside the publication window or no authorized request.")
        return
    if env.get("DISCORD_WEBHOOK_URL"):
        raise ValueError("Collection must have no webhook.")
    state = receipts.load().data
    packet = collect(SecClient(weekday.sec_identity(env)), state, clock)
    if source == "preview":
        if packet["errors"]:
            raise ValueError("Incomplete intraday preview.")
        for item in packet["rows"].values():
            card(item)
        daily.report("Read-only intraday preview complete.")
        return
    last = state["last_complete_scan_utc"]
    if (not packet["rows"] and not packet["errors"] and last and source == "schedule"
            and state["last_run"].get("status") == "complete"
            and timedelta(0) <= clock - datetime.fromisoformat(last) < CHECKPOINT_INTERVAL):
        daily.report("No new SEC filings. Recent checkpoint still current.")
        return
    PACKET.parent.mkdir(exist_ok=True)
    weekday.stage(packet, env, source, path=PACKET)
    with open(env["GITHUB_OUTPUT"], "a") as fp:
        fp.write("has_new=" + ("true" if packet["rows"] else "false") + "\n")


def receive(env, state, source, clock):
    if PACKET.is_symlink() or not 0 < PACKET.stat().st_size <= 3_000_000:
        raise ValueError("Missing or oversized intraday collection.")
    if hashlib.sha256(PACKET.read_bytes()).hexdigest() != env["EXPECTED_SHA256"]:
        raise ValueError("Intraday checksum mismatch.")
    data = _read_json(PACKET)
    day = open_date(clock)
    allowed = (daily.IPO, daily.MARKET, daily.RECEIPT, daily.READY, weekday.radar.LIST_PATH)
    if (not day or data["day"] != day.isoformat() or data["trigger"] != source
            or data["run"] != env["GITHUB_RUN_ID"] or data["attempt"] != env["GITHUB_RUN_ATTEMPT"]
            or not weekday.same_inputs(data["revision"], allowed)):
        raise ValueError("Mismatched intraday run or source revision.")
    stamp = datetime.fromisoformat(data["collected_at"])
    if (not stamp.tzinfo or open_date(stamp) != day or not timedelta(0) <= clock-stamp < timedelta(minutes=30)
            or data["start"] != window(state, day).isoformat()
            or (state["last_complete_scan_utc"] and stamp <= datetime.fromisoformat(state["last_complete_scan_utc"]))):
        raise ValueError("Stale intraday packet.")
    if (not data["errors"] and set(data["counts"]) != set(QUERIES)) or any(
            type(n) is not int or n < 0 for n in data["counts"].values()):
        raise ValueError("Incomplete intraday source counts.")
    for acc, item in data["rows"].items():
        if acc != validate(item, date.fromisoformat(data["start"]), day).accession:
            raise ValueError("Mismatched intraday filing.")
    return data


def publish(store, packet, run_id, connect, now):
    """Update the research index and checkpoint before and after each POST."""
    state, day = store.data, date.fromisoformat(packet["day"])
    box = state["outbox"]
    skip = covered(state)
    rows = [(acc, item) for acc, item in packet["rows"].items() if acc not in skip]
    rows.sort(key=lambda pair: (pair[1]["filing"]["filed"], pair[1]["filing"]["accepted_at"], pair[0]),
              reverse=True)
    for acc, row in box.items():
        if row["status"] == "sending":
            row.update(status="uncertain", error="Interrupted after intent. Reconcile this accession.")
        if acc in skip and row["status"] in ("failed", "pending"):
            row["status"] = "cancelled"
    sent, problem, hook = 0, False, None
    for acc, item in rows:
        if open_date(now()) != day:
            problem = True
            break
        prior = box.get(acc, {})
        if prior.get("next_attempt_at") and now() < datetime.fromisoformat(prior["next_attempt_at"]):
            problem = True
            continue
        if hook is None:
            hook = connect()
            if not hook.check().ready:
                problem = True
                break
        f = Filing.from_dict(item["filing"])
        event = dict(cik=f.cik, filing_key=f.key, form=f.form, filed=f.filed,
                     names=item["names"], payload=card(item), status="sending", attempted_at=now().isoformat())
        box[acc] = event
        store.save()
        result = hook.send(event["payload"], before_post=lambda: open_date(now()) == day)
        event.update(status=result.status, message_id=result.message_id, error=result.error)
        if result.status == "sent":
            sent += 1
            event["sent_at"] = now().isoformat()
        else:
            if result.retry_after is not None:
                event["next_attempt_at"] = (now() + timedelta(seconds=result.retry_after)).isoformat()
            problem = True
        store.save()
        if result.status != "sent":
            break
    held = sum(r["status"] in {"sending", "uncertain"} for r in box.values())
    queued = sum(r["status"] in {"pending", "failed"} for r in box.values())
    complete = not (packet["errors"] or queued or problem or open_date(now()) != day)
    if complete:
        state["last_complete_scan_utc"] = packet["collected_at"]
    status = "partial" if not complete else ("review" if held else "complete")
    state["last_run"] = dict(status=status, as_of=packet["day"], search_start=packet["start"],
                             collected_at=packet["collected_at"], completed_at=now().isoformat(),
                             run=daily.RUNS + run_id, counts=packet["counts"], errors=packet["errors"],
                             new_posts=sent, queued=queued, held=held)
    store.save()
    daily.report(f"SEC index · {status} · {sent} new posts · {queued} pending · {held} held.")
    if not complete or held:
        raise ValueError("Intraday coverage or delivery needs review. Saved receipts are protected.")


def deliver(env):
    clock = weekday.now()
    source = trigger(env, clock)
    if not source or source == "preview":
        return
    store = receipts.load(GitCheckpoint(Path.cwd(), receipts.LEDGER))
    packet = receive(env, store.data, source, clock)
    publish(store, packet, env["GITHUB_RUN_ID"], lambda: DiscordWebhook(env["DISCORD_WEBHOOK_URL"]), weekday.now)


def main():
    try:
        action, = sys.argv[1:]
        if action == "deliver":
            deliver(os.environ)
        elif action in ("preview", "prepare"):
            prepare(os.environ, action == "preview")
        else:
            raise ValueError("Invalid intraday action.")
        return 0
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        # Never print transport exception text, credentials, responses or message IDs.
        daily.report(f"Intraday {type(exc).__name__} · Check the last recorded coverage and run stage.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
