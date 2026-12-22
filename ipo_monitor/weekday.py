"""Independent weekday SEC collection and receipt-checked Discord delivery.

The read-only job creates data for this run only. The sender reloads current
history and listings. A broken watchlist never suppresses a verified IPO.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time
from zoneinfo import ZoneInfo

from . import __version__, daily, filing_receipts, listings, radar, snapshot
from .delivery import DiscordWebhook
from .models import Assessment
from .presentation import render_alert
from .engine import Monitor
from .market import (DIRECTORY, HALTS, LISTINGS, DataError, MarketClient, parse_directory,
                     parse_halts, sec_pairs, sessions)
from .persistence import GitCheckpoint
from .sec import SecClient, SecError
from .state import StateStore, _read_json

CT = ZoneInfo("America/Chicago")
REQUEST = daily.READY
OUT = Path("output")
PACKET = OUT / "weekday.json"
SEED = Path("research/finals.json")
# Pinned workflow data, never executed. Keep the original public EDGAR
# identification out of logs, files and artifacts, including checkout errors.
ORIGINAL = "8e0894cbd9181d859ff46cc95457a27013e780ea:.github/workflows/monitor.yml"


def now():
    return datetime.now(timezone.utc)


def sec_identity(env):
    identity = env.get("SEC_USER_AGENT", "").strip()
    if not identity:
        original = subprocess.check_output(["git", "show", ORIGINAL], stderr=subprocess.DEVNULL, timeout=20)
        match = re.search(rb'(?m)^\s*SEC_USER_AGENT: "([^"\r\n]+)"\s*$', original)
        if match:
            identity = match[1].decode()
    if not re.fullmatch(r"[^\r\n]+\s+[^\s@]+@[^\s@]+\.[^\s@]+", identity):
        raise ValueError("Supply a declared project name and email in SEC_USER_AGENT.")
    return identity


def open_day(clock):
    central, eastern = clock.astimezone(CT).date(), clock.astimezone(radar.ET).date()
    if central == eastern and central.weekday() < 5:
        return central
    return None


def trigger(env, day):
    if env.get("GITHUB_REPOSITORY") != daily.REPOSITORY or env.get("GITHUB_REF") != "refs/heads/main":
        raise ValueError("Production runs require the original repository and main branch.")
    event = env.get("GITHUB_EVENT_NAME")
    if event == "schedule":
        return "schedule"
    if event == "workflow_dispatch":
        return "manual" if env.get("DELIVER_INPUT") == "true" else "preview"
    if event == "push" and daily.single_publication(env):
        if _read_json(REQUEST) != {"date": day.isoformat()}:
            raise ValueError("Invalid or expired weekday request.")
        return "request"
    return None


def gate(env, clock):
    today = open_day(clock)
    if not today:
        daily.report("Weekend or date rollover. No delivery or changes to history.")
        return None
    source = trigger(env, today)
    if not source:
        daily.report("No authorized publication request. No action.")
        return None
    day = today.isoformat()
    if source != "preview":
        if not all(p.is_file() and not p.is_symlink() for p in (daily.IPO, daily.MARKET, daily.RECEIPT)):
            raise ValueError("Missing production ledger or receipt. Restore history before continuing.")
        if daily.already_finished(day, daily.confirmed(day, details=True)):
            daily.report(f"{day} already complete. Verified stored Discord receipts. No repeat delivery.")
            return None
    return today, source


def build(sec, today, seed):
    """No webhook, quote history or write credentials. Collect facts only."""
    monitor = Monitor(sec, StateStore(daily.IPO, "seen_filings.json"), as_of=today)
    health = monitor.run(out_dir=OUT)
    if not (health["healthy"] and health["scan_complete"]):
        errors = health["errors"]
        if errors and "SEC HTTP 403" in errors[0]:
            raise ValueError("SEC HTTP 403. Check SEC contact and runner eligibility. No coverage recorded.")
        reason = str(errors[0]) if errors else ""
        # Only disclose client-generated summaries. Keep raw input, URLs,
        # response bodies and runner contact details out of the build log.
        if not re.fullmatch(r"(?:CIK [0-9]+: )?(?:SEC |Unexpected SEC |Search hit |Invalid |Issuer |Missing )"
                            r"[A-Za-z0-9 .,()/;:-]{1,190}", reason):
            reason = "Inspect health.json for the failing issuer or source."
        raise ValueError(f"SEC filing coverage incomplete after {health.get('sec_requests', 0)} requests. {reason}")
    session = sessions(today - timedelta(days=10), today - timedelta(days=1))[-1].isoformat()
    data = dict(version=__version__, as_of=today.isoformat(), collected_at=health["started_at"],
                start=health["search_start"], discovered=health["discovered"], assessed=health["assessed"],
                assessments=_read_json(OUT / "candidates.json"), session=session,
                seed_keys=[], other_finals={}, matched=[], metrics={}, quiet_reviews={},
                inventory_ready=False)
    daily.report(f"SEC review through {today} · {health['discovered']} filings · "
                 f"{health['assessed']} issuers · {health['queued']} queued.")
    data["discovered_by_form"] = health["discovered_by_form"]
    market_state = StateStore(daily.MARKET).data
    recent = market_state.get("recent_finals", {})
    try:
        errors = []
        records = radar.inventory(sec, today, {**recent, **seed}, errors)
        if errors or not records:
            raise ValueError(errors[0] if errors else "Incomplete final prospectus inventory.")
        if isinstance(getattr(sec, "coverage_errors", None), list) and sec.coverage_errors:
            raise ValueError(sec.coverage_errors[0])
        pairs = sec_pairs(sec.json(LISTINGS))
        matched = []
        for key, row in records.items():
            if row["disposition"] != "eligible":
                continue
            cik, symbol, venue = key.split(":")[0], row["ticker"], row["exchange"]
            if (cik, symbol, venue) in pairs or (venue == "AMEX" and (cik, symbol, "NYSE") in pairs):
                matched.append([cik, symbol, venue])
        if not matched:
            raise ValueError("No verified listing identities.")
        data.update(seed_keys=sorted(k for k in records if k in seed),
                    other_finals={k:v for k,v in records.items() if k not in seed},
                    matched=matched, inventory_ready=True)
    except (SecError, ValueError, OSError, KeyError, TypeError) as exc:
        data["inventory_error"] = str(exc)[:240] if isinstance(exc, (SecError, ValueError)) else type(exc).__name__
        daily.report("Listing inventory incomplete. Keep the last list and retry. " + data["inventory_error"])
    if data["inventory_ready"]:
        try:
            previous = _read_json(daily.RECEIPT)
            start = min(date.fromisoformat(data["start"]),
                        date.fromisoformat(previous["as_of"]) - timedelta(days=7))
            ipos = [(k.split(":")[0], v["filed"]) for k,v in records.items() if v.get("disposition") == "eligible"]
            ipos.extend((r["filing"]["cik"], r["filing"]["filed"]) for r in data["assessments"]
                        if r["disposition"] == "eligible")
            extra = listings.collect(sec, start, today, market_state, _read_json(listings.SEED), ipos)
            listings.validate(extra, today)
            identities = set(extra["book"])
            extra["pairs"] = [list(x) for x in sorted(pairs) if x[0] in identities]
            data["exchange_review"] = extra
            daily.report(f"Exchange review · {extra['exchange_issuers']} issuers with registrations or certificates · "
                         f"{extra['name_issuers']} agent search candidates · {len(identities)} tracked.")
        except (SecError, ValueError, OSError, KeyError, TypeError) as exc:
            data["inventory_ready"] = False
            data["inventory_error"] = str(exc)[:180] if isinstance(exc,(SecError, ValueError)) else type(exc).__name__
            daily.report("Exchange review incomplete. The prior watchlist stays in place. " + data["inventory_error"])
    if isinstance(getattr(sec, "coverage", None), list):
        data["sec_coverage"] = sec.coverage
        data["coverage_errors"] = sec.coverage_errors
        daily.report("SEC filing counts · " + json.dumps(data["discovered_by_form"], sort_keys=True))
    return data


def verified_halts(market, clock):
    # Nasdaq occasionally returns an HTML error with HTTP 200. Retry invalid
    # content only. The HTTP client already handles transport errors and 429s.
    for attempt in range(3):
        raw = market.fetch(HALTS)
        try:
            return parse_halts(raw, clock())
        except (ValueError, OSError):
            if attempt == 2:
                raise
            time.sleep(2 ** (attempt + 1))


def venue(packet, seed, market, clock, *, allow_partial=False):
    """Use live Nasdaq symbols and notices. No bar or volume inputs."""
    if packet["inventory_ready"] is not True or packet.get("coverage_errors") or "exchange_review" not in packet:
        raise ValueError("Watchlist inventory incomplete. The prior list remains in place.")
    records = {k:seed[k] for k in packet["seed_keys"]}
    records.update(packet["other_finals"])
    directory = parse_directory(market.fetch(DIRECTORY), date.fromisoformat(packet["as_of"]))
    rows = radar.universe(records, {tuple(t) for t in packet["matched"]}, directory)
    extra = packet["exchange_review"]
    additions, cards = listings.match(extra, {tuple(t) for t in extra["pairs"]}, directory)
    saved = StateStore(daily.MARKET).data
    outbox = saved["outbox"]
    cards = [(identity, row) for identity, row in cards
             if outbox.get("listing:" + identity, {}).get("status") != "sent"
             and "listing:" + identity not in saved.get("filing_updates", {})]
    known = {(r["cik"],r["ticker"]) for r in rows if r["listed"]}
    rows.extend(r for r in additions if (r["cik"],r["ticker"]) not in known)
    (OUT / "listing-review.json").write_text(json.dumps(extra, ensure_ascii=False, indent=2)+"\n")
    daily.report(f"Exchange directory matches · {len(additions)} · {len(cards)} listing cards pending.")
    text = radar.listed_text(rows)
    if not text:
        raise ValueError("No matched company listings. Keeping the prior watchlist.")
    try:
        stamp, halts = verified_halts(market, clock)
    except (ValueError, OSError):
        if not allow_partial:
            raise
        stamp, halts = "", {}
        daily.report("Halt status unavailable. Save independent listing alerts and retry the halt check.")
    preview = [listings.card(row, halt_unknown=not stamp) for _, row in cards]
    (OUT / "listing-preview.json").write_text(json.dumps(preview, ensure_ascii=False, indent=2)+"\n")
    for row in rows:
        if row["listed"] and row["ticker"] in halts:
            row["halts"] = halts[row["ticker"]]
        if not stamp:
            row["halt_status"] = "Unavailable"
        row.pop("screenable", None)
        if row["status"].startswith("WAIT"):
            row["status"] = "LISTED"
    (OUT / "listings.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n")
    (OUT / "tradingview-listed.txt").write_text(text)
    return rows, text, stamp, cards


def head():
    return subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, timeout=20).strip()


def prepare(env):
    allowed = gate(env, now())
    if not allowed:
        return
    day, source = allowed
    seed = _read_json(SEED)
    packet = build(SecClient(sec_identity(env), check_finals=True), day, seed)
    snapshot.validate(packet, seed, now())
    if source == "preview":
        rows, text, stamp, cards = venue(packet, seed, MarketClient(), now)
        daily.report(f"Preview · {len(text.strip().split(','))} listed companies. No Discord access.")
        return
    if open_day(now()) != day:
        raise ValueError("Date changed during collection. Do not deliver.")
    stage(packet, env, source)


def stage(packet, env, source, path=PACKET):
    packet.update(revision=head(), run=env["GITHUB_RUN_ID"], attempt=env["GITHUB_RUN_ATTEMPT"], trigger=source)
    raw = (json.dumps(packet, ensure_ascii=False, allow_nan=False, sort_keys=True) + "\n").encode()
    path.write_bytes(raw)
    with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"sha256={hashlib.sha256(raw).hexdigest()}\nready=true\n")


def same_inputs(revision, allowed=()):
    """Only independently checkpointed ledgers may change during collection."""
    if revision == head():
        return True
    if not allowed or not daily.SHA.fullmatch(revision):
        return False
    if subprocess.run(["git", "merge-base", "--is-ancestor", revision, "HEAD"], timeout=20).returncode:
        return False
    touched = subprocess.check_output(
        ["git", "diff", "--no-renames", "--name-only", "-z", revision, "HEAD", "--"], timeout=20)
    return set(touched.decode().split("\0")) - {""} <= {str(p) for p in allowed}


def load(env, seed, day, source):
    if PACKET.is_symlink() or not 0 < PACKET.stat().st_size <= 3_000_000:
        raise ValueError("Missing or oversized collection.")
    if hashlib.sha256(PACKET.read_bytes()).hexdigest() != env.get("EXPECTED_SHA256"):
        raise ValueError("Run packet checksum mismatch.")
    packet = snapshot.validate(_read_json(PACKET), seed, now())
    allowed = () if source == "integration" else (filing_receipts.LEDGER, "research/intraday-request.json")
    if (packet["as_of"] != day.isoformat() or not same_inputs(packet["revision"], allowed)
            or packet["run"] != env["GITHUB_RUN_ID"] or packet["attempt"] != env["GITHUB_RUN_ATTEMPT"]
            or packet["trigger"] != source or packet["metrics"] or packet["quiet_reviews"]):
        raise ValueError("Wrong run, revision, date or packet type. Collect fresh data.")
    return packet


class WeekdayHook:
    def __init__(self, day):
        self.day = day
        self.filings = filing_receipts.load().data["outbox"]
        self.client = DiscordWebhook(os.environ.get("DISCORD_WEBHOOK_URL", ""))

    def timely(self):
        return open_day(now()) == self.day

    def send(self, payload):
        return self.client.send(payload, before_post=self.timely)

    def upgrade(self, store, identity, payload, accessions):
        target = filing_receipts.prior_message(self.filings, accessions)
        if not target:
            return False
        result = self.client.edit(target, payload, before_post=self.timely)
        if result.status != "sent" or not result.edited or result.message_id != target:
            raise ValueError("Existing filing update unconfirmed. No second post attempted.")
        # Replacing the same embeds is safe to repeat if this checkpoint fails.
        store.data.setdefault("filing_updates", {})[identity] = dict(
            date=self.day.isoformat(), message_id=target, accessions=accessions)
        return True


def upgrade_ipos(monitor, packet, hook):
    """Credit introductions to the original SEC post. Keep edits outside the POST ledger."""
    state = monitor.store.data
    for data in packet["assessments"]:
        a = Assessment.from_dict(data)
        f = a.filing
        age = (monitor.as_of - date.fromisoformat(f.filed)).days
        if (not a.eligible or f.accession not in hook.filings or not 0 <= age <= monitor.alert_max_age_days
                or monitor._announced(state, f.cik, a.ticker)):
            continue
        if hook.upgrade(monitor.store, f.key, render_alert(a, as_of=monitor.as_of), [f.accession]):
            old = hook.filings[f.accession]
            state["issuers"].setdefault(f.cik, {}).update(
                first_alert_at=old["sent_at"], message_id=old["message_id"], announced_ticker=a.ticker)
            monitor.store.save()


def ledger(path):
    return StateStore(path, checkpoint=GitCheckpoint(Path.cwd(), path))


def refresh(packet, seed, hook):
    rows, text, stamp, cards = venue(packet, seed, MarketClient(), now, allow_partial=True)
    store = ledger(daily.MARKET)
    held = radar.new_halts(rows, store.data) if stamp else []
    if not radar.LIST_PATH.exists() or radar.LIST_PATH.read_text() != text:
        checkpoint = GitCheckpoint(Path.cwd(), radar.LIST_PATH)
        radar.LIST_PATH.write_text(text)
        checkpoint()
    store.data["recent_finals"] = packet["other_finals"]
    store.data["listing_book"] = {k:r for k,r in packet["exchange_review"]["book"].items()
                                  if not r["historical"]}
    store.save()
    halt_sent = 0
    if stamp:
        payload = radar.digest([], packet["as_of"], stamp, held=held)
        if payload:
            payload["username"] = "Transhare • Halt review"
            payload["embeds"][0]["description"] = f"{len(held)} new halt notice(s). Verify current status at Nasdaq."
            payload["embeds"][0]["fields"][-1]["name"] = "Verify current halt status"
        keys = [k for row in held[:5] for k in row["halt_keys"]]
        outcome = radar.deliver_once(store, hook, packet["as_of"], payload, now, keys, namespace="halts")
        if outcome not in {"quiet", "sent", "already sent"}:
            raise ValueError("Halt delivery incomplete. Inspect the ledger before retrying.")
        halt_sent = int(outcome == "sent")
    delivered = 0
    for identity, row in cards:
        payload = listings.card(row, halt_unknown=not stamp)
        # Only the new evidence is a potential duplicate. A new certificate
        # must not silently replace an unrelated, months-old agent mention.
        evidence = [row[k] for k in ("event", "proof", "basis")]
        newest = max(f["filed"] for f in evidence)
        refs = list(dict.fromkeys(f["accession"] for f in evidence if f["filed"] == newest))
        if hook.upgrade(store, "listing:" + identity, payload, refs):
            store.save()
            continue
        outcome = radar.deliver_once(store, hook, identity, payload, now, namespace="listing")
        if outcome not in {"sent", "already sent"}:
            raise ValueError("Exchange alert unconfirmed. Inspect the saved listing receipt.")
        delivered += int(outcome == "sent")
    if not stamp:
        raise DataError("Nasdaq halt feed incomplete. Saved listing alerts will not repeat on recovery.")
    return len(text.strip().split(",")), halt_sent, stamp, delivered


def deliver(env):
    allowed = gate(env, now())
    if not allowed or allowed[1] == "preview":
        return
    day, source = allowed
    run_id = env["GITHUB_RUN_ID"]
    if not re.fullmatch(r"[0-9]+", run_id):
        raise ValueError("Invalid run ID.")
    seed = _read_json(SEED)
    packet = load(env, seed, day, source)
    today = day.isoformat()
    before = daily.confirmed(today, details=True)
    hook = WeekdayHook(day)
    checked = hook.client.check()
    if not checked.ready:
        raise ValueError(checked.error)
    monitor = Monitor(None, ledger(daily.IPO), as_of=day, max_alerts=max(0, 5-before[0]),
                      webhook=hook, webhook_check=checked)
    upgrade_ipos(monitor, packet, hook)
    result = monitor.run(deliver=True, packet=packet, out_dir=OUT)
    if not result["healthy"] or result["deferred"]:
        raise ValueError("IPO delivery incomplete. Inspect the saved outbox before retrying.")
    daily.report(f"IPO cards confirmed today · {daily.confirmed(today)[0]}. Checking the watchlist.")
    # A venue failure leaves the saved IPO receipts intact. The next run can
    # finish the list and halt notices without resending a single IPO.
    companies, notices, stamp, listings_sent = refresh(packet, seed, hook)
    counts = daily.confirmed(today, details=True)
    if counts != (before[0] + result["sent"], before[1] + notices, before[2] + listings_sent) or open_day(now()) != day:
        raise ValueError("Receipt count or date changed. Review history before retrying.")
    status = "confirmed" if sum(counts) else "quiet"
    if result["queued"] and not sum(counts):
        raise ValueError("Pending IPOs remain. Refusing to record a quiet day.")
    receipt = dict(as_of=today, status=status, triggered_by=source, run=daily.RUNS + run_id,
                   completed_at=now().isoformat(), collected_at=packet["collected_at"],
                   search_start=packet["start"], filings=packet["discovered"], issuers=packet["assessed"],
                   ipo_receipts=counts[0], halt_receipts=counts[1], listing_receipts=counts[2],
                   exchange_filings=packet["exchange_review"]["counts"], queued=result["queued"],
                   updated_in_place=filing_receipts.edited_today(today),
                   filings_by_form=packet["discovered_by_form"], listed_companies=companies, halt_snapshot=stamp)
    checkpoint = GitCheckpoint(Path.cwd(), daily.RECEIPT)
    daily.RECEIPT.write_text(json.dumps(receipt, indent=2) + "\n")
    checkpoint()
    daily.report(f"**{status.title()}** · {counts[0]} IPO cards · {counts[2]} listing cards · {counts[1]} halt digests · "
                 f"{companies} listed companies · {result['queued']} still queued.")


def integration(receive=False):
    """Read-only validation for CI. A weekend test has no path to delivery."""
    if os.getenv("DISCORD_WEBHOOK_URL"):
        raise ValueError("Read-only integration must have no webhook.")
    seed = _read_json(SEED)
    current = now()
    today = current.astimezone(radar.ET).date()
    if receive:
        data = load(os.environ, seed, today, "integration")
    else:
        data = build(SecClient(sec_identity(os.environ), check_finals=True), today, seed)
        snapshot.validate(data, seed, now())
        if os.getenv("GITHUB_OUTPUT"):
            stage(data, os.environ, "integration")
            return
    rows, text, stamp, cards = venue(data, seed, MarketClient(), now)
    daily.report(f"Live sources verified · {len(text.strip().split(','))} listed companies · Nasdaq {stamp}.")
    daily.report("Read-only integration. The webhook and ledgers were untouched.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "deliver", "integration", "receive-preview"])
    args = parser.parse_args()
    try:
        if args.action in {"integration", "receive-preview"}:
            integration(receive=args.action == "receive-preview")
        elif args.action == "prepare":
            prepare(os.environ)
        else:
            deliver(os.environ)
        return 0
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        detail = str(exc)[:180] if type(exc) in {ValueError, RuntimeError, SecError, DataError} else type(exc).__name__
        if any(k in detail.lower() for k in ("http", "token", "webhook", "@")) and "SEC HTTP 403" not in detail:
            detail = "Source or destination could not be verified. Check the failing step."
        daily.report(f"**Incomplete** · {detail} No completion recorded.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
