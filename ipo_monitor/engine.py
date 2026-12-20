"""Discovery -> evidence review -> durable outbox -> acknowledged delivery."""
from __future__ import annotations

import copy
import json
import logging
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import __version__
from .analysis import PERIODIC_FORMS, analyze_filing
from .models import Assessment, Filing
from .presentation import export_watchlist, render_alert, render_report
from .sec import FINALS, FORMS, SecError, correct_primary

log = logging.getLogger(__name__)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Monitor:
    def __init__(self, sec, store, *, webhook=None, as_of: date | None = None,
                 backfill_days=45, ongoing_days=7, alert_max_age_days=7,
                 recent_final_days=2, max_alerts=5, webhook_check=None):
        self.sec, self.store, self.webhook = sec, store, webhook
        self.as_of = as_of or datetime.now(timezone.utc).date()
        self.backfill_days, self.ongoing_days = backfill_days, ongoing_days
        self.alert_max_age_days, self.recent_final_days = alert_max_age_days, recent_final_days
        self.max_alerts = max_alerts
        self.webhook_check = webhook_check

    def search_start(self, state):
        last = state.get("last_complete_scan_utc")
        if not last:
            return self.as_of - timedelta(days=self.backfill_days)
        try:
            watermark = datetime.fromisoformat(last.replace("Z", "+00:00")).date()
        except (ValueError, TypeError) as exc:
            raise ValueError("Invalid coverage watermark; refusing to reset history.") from exc
        # Recover the entire gap after an outage, with a seven-day overlap.
        return min(self.as_of - timedelta(days=self.ongoing_days), watermark - timedelta(days=self.ongoing_days))

    def run(self, *, deliver=False, out_dir: Path | None = None, packet=None) -> dict:
        if deliver and self.webhook is None:
            raise ValueError("Delivery requires DISCORD_WEBHOOK_URL; no records have been marked sent.")
        if deliver and self.webhook_check is not None and not self.webhook_check.ready:
            raise ValueError(self.webhook_check.error)
        state = self.store.data if deliver else copy.deepcopy(self.store.data)
        started = utc_now()
        start = self.search_start(state)
        summary = {"deferred": 0, "version": __version__, "mode": "delivery" if deliver else "preview",
                   "started_at": started, "as_of": self.as_of.isoformat(), "search_start": start.isoformat(),
                   "search_end": self.as_of.isoformat(), "discovered": 0, "assessed": 0,
                   "sent": 0, "suppressed": 0, "queued": 0, "uncertain": 0,
                   "errors": [], "scan_complete": False}
        if self.webhook_check is not None:
            summary["webhook_ready"] = self.webhook_check.ready
        assessments: list[Assessment] = []
        if packet is not None:
            # The collector transfers facts only. Queue policy, current ledger,
            # message rendering, checkpoints and webhook access stay here.
            if (packet["as_of"] != self.as_of.isoformat() or packet["start"] > start.isoformat()):
                raise ValueError("Snapshot does not cover this filing window.")
            summary.update(discovered=packet["discovered"], collected_at=packet["collected_at"])
            if "discovered_by_form" in packet:
                summary["discovered_by_form"] = packet["discovered_by_form"]
                summary["inventory_ready"] = packet["inventory_ready"]
            assessments = [Assessment.from_dict(record) for record in packet["assessments"]]
            current_by_cik = {a.filing.cik: a for a in assessments}
            for cik, a in current_by_cik.items():
                state["filings"][a.filing.key] = a.to_dict()
                state["issuers"].setdefault(cik, {}).update(
                    last_snapshot_key=a.filing.key, last_checked_at=packet["collected_at"],
                    ticker=a.ticker, company=a.company)
                for key, failure in list(state["failures"].items()):
                    if failure["filing"]["cik"] == cik:
                        del state["failures"][key]
        else:
            try:
                discovered = self.sec.search(start, self.as_of)
            except (SecError, ValueError) as exc:
                summary["errors"].append(str(exc))
                summary.update(healthy=False, completed_at=utc_now(), sec_requests=getattr(self.sec, "requests", 0))
                state["last_run"] = summary
                if deliver:
                    self.store.save()
                self._reports(out_dir, assessments, summary, state)
                return summary
            summary["discovered"] = len(discovered)
            summary["discovered_by_form"] = dict(Counter(f.form for f in discovered))
            log.info("Discovery complete: %s unique filings, %s through %s", len(discovered), start, self.as_of)
            grouped = defaultdict(dict)
            for filing in discovered:
                grouped[filing.cik][filing.key] = filing
            # Retry unresolved accessions, and continue tracking previously qualified
            # issuers even when an EFFECT/RW/new amendment no longer mentions the agent.
            for failure in state.get("failures", {}).values():
                filing = Filing.from_dict(failure["filing"])
                grouped[filing.cik][filing.key] = filing
            for issuer in state.get("issuers", {}).values():
                previous = state["filings"].get(issuer.get("last_snapshot_key"))
                if previous and previous.get("disposition") == "eligible":
                    filing = Filing.from_dict(previous["filing"])
                    if (self.as_of - date.fromisoformat(filing.filed)).days <= 365:
                        grouped[filing.cik][filing.key] = filing
            current_by_cik = {}
            for cik, candidates in sorted(grouped.items()):
                candidate = max(candidates.values(), key=lambda f: (f.filed, f.accepted_at, f.accession))
                log.info("Reviewing CIK %s (%s)", cik, candidate.company or "issuer")
                try:
                    history = self.sec.history(cik)
                    candidate = self.sec.resolve(candidate, history)
                    # Inspect the issuer's newest supported primary filing, not an old
                    # agent mention left behind by an already completed IPO.
                    newer = [f for f in history.filings if f.form in FORMS and candidate.filed <= f.filed <= self.as_of.isoformat()]
                    if newer:
                        latest = max(newer, key=lambda f: (f.filed, f.accepted_at, f.accession))
                        if latest.accession != candidate.accession:
                            candidate = correct_primary(self.sec, latest)
                    reporting_issuer = any(f.form in PERIODIC_FORMS and f.filed <= self.as_of.isoformat() for f in history.filings)
                    document = "" if reporting_issuer and candidate.form not in FINALS else self.sec.document(candidate)
                    assessment = analyze_filing(candidate, document, history,
                                                as_of=self.as_of, recent_final_days=self.recent_final_days)
                    assessments.append(assessment)
                    current_by_cik[cik] = assessment
                    state["filings"][candidate.key] = assessment.to_dict()
                    issuer = state["issuers"].setdefault(cik, {})
                    issuer.update({"last_snapshot_key": candidate.key, "last_checked_at": started,
                                   "ticker": assessment.ticker, "company": assessment.company})
                    for key, failure in list(state["failures"].items()):
                        if failure["filing"]["cik"] == cik:
                            del state["failures"][key]
                except (SecError, ValueError) as exc:
                    error = f"CIK {cik}: {exc}"
                    summary["errors"].append(error)
                    state["failures"][candidate.key] = {"filing": candidate.to_dict(), "error": str(exc), "last_attempt_at": started}
        summary["assessed"] = len(assessments)
        summary["dispositions"] = dict(Counter(a.disposition for a in assessments))
        summary["scan_complete"] = not summary["errors"]
        if summary["scan_complete"]:
            state["last_complete_scan_utc"] = packet["collected_at"] if packet else started

        # A previous crash after durable intent may have posted. Never replay it.
        for event in state["outbox"].values():
            if event["status"] == "sending":
                event.update(status="uncertain", error="Runner stopped after delivery intent. Check Discord before resolving.")
        for assessment in sorted(assessments, key=lambda a: (a.filing.filed, a.filing.accession), reverse=True):
            cik, ticker = assessment.filing.cik, assessment.ticker
            if not assessment.eligible:
                continue
            age = (self.as_of - date.fromisoformat(assessment.filing.filed)).days
            if age < 0 or age > self.alert_max_age_days:
                summary["suppressed"] += 1
                continue
            if self._announced(state, cik, ticker):
                summary["suppressed"] += 1
                continue
            legacy_keys = state["legacy"]["filings"]
            if any(key == assessment.filing.accession or key == assessment.filing.key
                   or key.startswith(assessment.filing.key + ":") for key in legacy_keys):
                summary["suppressed"] += 1
                continue
            event_id = f"issuer:{cik}"
            event = state["outbox"].get(event_id)
            if event and event["status"] in {"sent", "uncertain", "sending"}:
                continue
            next_attempt = event.get("next_attempt_at") if event else None
            state["outbox"][event_id] = {
                "cik": cik, "filing_key": assessment.filing.key,
                "ticker": ticker, "status": "pending",
                "created_at": event.get("created_at", started) if event else started,
                "payload": render_alert(assessment, as_of=self.as_of),
            }
            if next_attempt:
                state["outbox"][event_id]["next_attempt_at"] = next_attempt
        # Revalidate pending messages against CURRENT evidence before every send.
        for event in state["outbox"].values():
            if event["status"] not in {"pending", "failed"}:
                continue
            current = current_by_cik.get(event["cik"])
            if current is None:
                continue  # unresolved; not deliverable in this run
            age = (self.as_of - date.fromisoformat(current.filing.filed)).days
            if (not current.eligible or not 0 <= age <= self.alert_max_age_days
                    or event["filing_key"] != current.filing.key
                    or self._announced(state, event["cik"], current.ticker)):
                event.update(status="cancelled", error="No longer a fresh, unannounced qualified IPO.")
        summary["queued"] = sum(e["status"] == "pending" for e in state["outbox"].values())
        state["last_run"] = summary
        if deliver:
            # Discovery completed above. Unresolved issuers stay quarantined;
            # independently verified issuers may proceed, with degraded health.
            self.store.save()
            if current_by_cik:
                for event_id, event in sorted(state["outbox"].items(), key=lambda item: item[1].get("created_at", "")):
                    if summary["sent"] >= self.max_alerts:
                        break
                    if event["status"] != "pending" or event["cik"] not in current_by_cik:
                        continue
                    if event.get("next_attempt_at") and datetime.fromisoformat(event["next_attempt_at"]) > datetime.now(timezone.utc):
                        summary["deferred"] += 1
                        continue
                    current = current_by_cik[event["cik"]]
                    # Another issuer may share a symbol; re-check after each send.
                    if self._announced(state, event["cik"], current.ticker):
                        event.update(status="cancelled", error="Issuer or symbol already announced.")
                        self.store.save()
                        continue
                    event.update(status="sending", attempted_at=utc_now())
                    self.store.save()  # durable intent BEFORE webhook POST
                    result = self.webhook.send(event["payload"])
                    event.update(status=result.status, message_id=result.message_id, error=result.error)
                    if result.retry_after is not None:
                        event["next_attempt_at"] = (datetime.now(timezone.utc) + timedelta(seconds=result.retry_after)).isoformat()
                    else:
                        event.pop("next_attempt_at", None)
                    if result.status == "sent":
                        receipt_time = utc_now()
                        event["sent_at"] = receipt_time
                        state["issuers"][event["cik"]].update(
                            first_alert_at=receipt_time, message_id=result.message_id,
                            announced_ticker=current.ticker)
                        summary["sent"] += 1
                    else:
                        summary["errors"].append(f"Discord {result.status}: {result.error}")
                    self.store.save()  # receipt before any subsequent message
                    if result.status != "sent":
                        break
        summary["uncertain"] = sum(e["status"] == "uncertain" for e in state["outbox"].values())
        summary["queued"] = sum(e["status"] == "pending" for e in state["outbox"].values())
        summary["completed_at"] = utc_now()
        if self.webhook_check is not None and not self.webhook_check.ready:
            summary["errors"].append(self.webhook_check.error)
        summary["healthy"] = bool(summary["scan_complete"] and not summary["errors"] and not summary["uncertain"] and not summary["deferred"])
        summary["sec_requests"] = getattr(self.sec, "requests", 0)
        state["last_run"] = summary
        if deliver:
            self.store.save()
        self._reports(out_dir, assessments, summary, state)
        return summary

    @staticmethod
    def _announced(state, cik, ticker):
        legacy = state["legacy"]
        if cik in legacy["ciks"] or (ticker and ticker in legacy["tickers"]):
            return True
        if state["issuers"].get(cik, {}).get("first_alert_at"):
            return True
        if any(event.get("status") in {"sending", "uncertain", "sent"}
               and (event.get("cik") == cik or (ticker and event.get("ticker") == ticker))
               for event in state["outbox"].values()):
            return True
        return bool(ticker and any(i.get("first_alert_at") and i.get("announced_ticker", i.get("ticker")) == ticker
                                   for i in state["issuers"].values()))

    @staticmethod
    def _reports(out_dir, assessments, summary, state):
        if out_dir is None:
            return
        out_dir.mkdir(parents=True, exist_ok=True)
        def dump(name, data):
            (out_dir / name).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        dump("health.json", summary)
        dump("candidates.json", [a.to_dict() for a in assessments])
        # Show the fresh, revalidated queue only. Research candidates can be stale.
        eligible = {a.filing.key for a in assessments if a.eligible}
        previews = [e["payload"] for e in state["outbox"].values()
                    if e["status"] == "pending" and e["filing_key"] in eligible]
        dump("discord-preview.json", previews)
        dump("delivery-status.json", [{k: v for k, v in event.items() if k != "payload"}
                                      for event in state["outbox"].values()])
        (out_dir / "tradingview-watchlist.txt").write_text(export_watchlist(assessments), encoding="utf-8")
        (out_dir / "report.md").write_text(render_report(assessments, summary), encoding="utf-8")
