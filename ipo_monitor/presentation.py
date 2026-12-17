"""Discord cards and research exports, rendered only from attributed filing facts.

This module does no network access. All externally sourced text is escaped;
unknown facts stay unknown, and an offer's share count is never called its float.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from typing import Iterable
from urllib.parse import quote, urlsplit

from .models import Assessment, Evidence


STAGE_COLORS = {
    "PIPELINE": 0x7B91B2,
    "TERMS FILED": 0x57C7D4,
    "EFFECTIVE": 0xCBA76A,
    "FINAL PROSPECTUS": 0x8DBFA7,
}
_SYMBOL = re.compile(r"[A-Z][A-Z0-9]{0,5}(?:[.\-/][A-Z0-9]{1,3})?\Z")
_NON_SYMBOLS = {"IS", "THE", "AND", "NONE", "TBD", "NA", "NASDAQ", "NYSE", "OTC", "UNKNOWN", "PENDING"}
_MARKDOWN = re.compile(r"([\\`*_{}\[\]()<>|~])")


def plain(value: object) -> str:
    """Normalize whitespace and discard control/bidi characters from source text."""
    text = str(value or "")
    text = "".join(c for c in text if c in "\n\t" or (ord(c) >= 32 and not 0x7F <= ord(c) <= 0x9F and not 0x200B <= ord(c) <= 0x200F and not 0x202A <= ord(c) <= 0x202E and not 0x2066 <= ord(c) <= 0x2069))
    return " ".join(text.split())


def clipped(value: object, limit: int) -> str:
    text = plain(value)
    return text if len(text) <= limit else text[:max(0, limit - 1)].rstrip() + "…"


def md(value: object, limit: int = 900) -> str:
    """Escape formatting and neutralize visible mention syntax in filing text."""
    text = _MARKDOWN.sub(r"\\\1", plain(value)).replace("@", "@\u200b")
    if len(text) > limit:
        text = text[:limit - 1].rstrip("\\") + "…"
    return text


def clean_symbol(value: object) -> str:
    symbol = plain(value).upper()
    return symbol if _SYMBOL.fullmatch(symbol) and symbol not in _NON_SYMBOLS else ""


def exchange_prefix(exchange: str) -> str:
    text = plain(exchange).upper()
    if text in {"NASDAQ", "NASDAQ CAPITAL MARKET", "NASDAQ GLOBAL MARKET", "NASDAQ GLOBAL SELECT MARKET"}:
        return "NASDAQ"
    if text in {"NYSE AMERICAN", "AMEX", "NYSE MKT"}:
        return "AMEX"
    if text in {"NYSE", "NEW YORK STOCK EXCHANGE"}:
        return "NYSE"
    return ""


def tradingview_symbol(assessment: Assessment) -> str:
    symbol, prefix = clean_symbol(assessment.ticker), exchange_prefix(assessment.exchange)
    return f"{prefix}:{symbol}" if symbol and prefix else ""


def _sec_url(value: str) -> str:
    """Only use ordinary SEC HTTPS sources in links populated from filings."""
    try:
        parsed = urlsplit(value)
        if parsed.scheme != "https" or parsed.hostname not in {"www.sec.gov", "sec.gov", "data.sec.gov"}:
            return ""
        if parsed.username or parsed.password or parsed.port not in {None, 443}:
            return ""
        if len(value) > 450 or any(c in value for c in "\r\n<>\\"):
            return ""
        # Parentheses and brackets must not terminate Markdown links.
        return value.replace("(", "%28").replace(")", "%29").replace("[", "%5B").replace("]", "%5D").replace(" ", "%20")
    except (TypeError, ValueError):
        return ""


def _filing_url(a: Assessment) -> str:
    try:
        return _sec_url(a.filing.url) or _sec_url(a.filing.index_url)
    except (TypeError, ValueError):
        return ""


def _issuer_url(a: Assessment) -> str:
    cik = str(a.filing.cik)
    return f"https://www.sec.gov/edgar/browse/?CIK={int(cik)}&owner=exclude" if cik.isdigit() else ""


def _as_date(value: date | datetime | str | None) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _filing_date(a: Assessment, as_of: date | None) -> str:
    filed = _as_date(a.filing.filed)
    if not filed:
        return "Date unconfirmed"
    label = f"{filed.strftime('%b')} {filed.day}, {filed.year}"
    if as_of is not None:
        age = (_as_date(as_of) - filed).days if _as_date(as_of) else None
        if age == 0:
            label += " · filed today"
        elif age == 1:
            label += " · 1 day old"
        elif age is not None and age > 1:
            label += f" · {age} days old"
        elif age is not None and age < 0:
            label += " · future date; verify"
    return label


def _fact(a: Assessment, name: str, limit: int = 230) -> str:
    fact = a.facts.get(name)
    return md(fact.value, limit) if fact and plain(fact.value) else ""


def render_alert(assessment: Assessment, *, as_of: date | None = None) -> dict:
    """Build one bounded webhook embed. A filing is evidence, never a price forecast.

    The delivery layer decides eligibility and deduplication. Rendering an
    assessment does not imply it has been delivered or independently verified.
    """
    a = assessment
    ticker = clean_symbol(a.ticker)
    company = md(a.company or a.filing.company or "Issuer not identified", 195)
    title = f"{ticker or 'SYMBOL PENDING'}  ·  {company}"
    stage = a.stage if a.stage in STAGE_COLORS else "PIPELINE"
    source = _filing_url(a)
    fields: list[dict] = []

    def field(name: str, value: str, inline: bool = False) -> None:
        if value:
            fields.append({"name": name[:256], "value": value[:1024].rstrip("\\"), "inline": inline})

    listing = md(a.exchange or "Listing unconfirmed", 90)
    if a.is_spac:
        listing += "\nSPAC · security type in filing"
    field("Listing disclosed", listing, True)
    field("Transfer agent", md(a.transfer_agent or "Unconfirmed", 120), True)
    filing_line = f"{md(a.filing.form, 24)} · {_filing_date(a, as_of)}"
    if a.filing.accepted_at:
        try:
            from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
            accepted = datetime.fromisoformat(a.filing.accepted_at.replace("Z", "+00:00"))
            if accepted.tzinfo:
                filing_line += accepted.astimezone(ZoneInfo("America/Chicago")).strftime("\nAccepted %b %d · %I:%M %p CT")
        except (ValueError, ZoneInfoNotFoundError):
            pass
    if a.amendment_count:
        count = max(0, int(a.amendment_count))
        filing_line += f"\n{count} amendment{'s' if count != 1 else ''} in this registration"
    field("Filing", filing_line, False)

    terms: list[str] = []
    for name, label in (("offer_price", "Offer price"), ("price_range", "Proposed range"), ("offered_shares", "Offered shares"), ("gross_proceeds", "Gross proceeds")):
        value = _fact(a, name, 170)
        if value:
            if name == "offered_shares":
                value = value.removesuffix(r" offered \(not public float\)")
                if "unit" in value.lower():
                    label = "Offered units"
            terms.append(f"**{label}**  {value}")
    if terms:
        if "offered_shares" in a.facts:
            terms.append("*Offered shares are not a verified tradable float.*")
        field("Offering terms", "\n".join(terms))

    providers: list[str] = []
    for name, label in (("underwriter", "Underwriter"), ("auditor", "Auditor"), ("counsel", "Counsel")):
        value = _fact(a, name, 180)
        if value:
            providers.append(f"**{label}**  {value}")
    if providers:
        field("Offering participants", "\n".join(providers))

    structure: list[str] = []
    for name, label in (("domicile", "Legal domicile"), ("operations", "Operations")):
        value = _fact(a, name, 180)
        if value:
            structure.append(f"**{label}**  {value}")
    structure.extend(f"• {md(v, 150)}" for v in a.flags[:4] if plain(v))
    if structure:
        field("Structure & terms", "\n".join(structure))

    # One short literal support excerpt is enough on a card; all facts and
    # excerpts remain in the research report. It is never generated prose.
    evidence: Evidence | None = a.facts.get("ipo") or a.facts.get("transfer_agent")
    if evidence and plain(evidence.excerpt):
        evidence_url = _sec_url(evidence.url) or source
        excerpt = md(evidence.excerpt, 310)
        field("Filing evidence", f"“{excerpt}”" + (f"\n[Read source]({evidence_url})" if evidence_url else ""))

    timing = "IPO date unconfirmed."
    if stage == "FINAL PROSPECTUS":
        timing = "Final prospectus filed. Trading status is not independently verified."
    elif stage == "EFFECTIVE":
        timing = "Registration effective. IPO date unconfirmed."
    warnings = [timing]
    warnings.extend(md(w, 170) for w in a.warnings[:2] if plain(w) and plain(w) != timing)
    field("What still needs confirmation", "\n".join(warnings))

    links: list[str] = []
    if source:
        links.append(f"[Primary filing]({source})")
    issuer = _issuer_url(a)
    if issuer:
        links.append(f"[Issuer filings]({issuer})")
    tv_symbol = tradingview_symbol(a)
    if tv_symbol:
        links.append(f"[TradingView](https://www.tradingview.com/chart/?symbol={quote(tv_symbol, safe='')})")
    links.append("[Check halts](https://www.nasdaqtrader.com/Trader.aspx?id=TradingHaltSearch)")
    if links:
        field("Research links", "  ·  ".join(links))

    embed: dict = {
        "title": title[:256].rstrip("\\"),
        "description": f"**{stage}**\n{md(a.stage_detail, 360)}",
        "color": STAGE_COLORS[stage],
        "fields": fields,
        "footer": {"text": "TRANSHARE / VSTOCK  •  SEC filing intelligence  •  Verify trading status"},
    }
    if source:
        embed["url"] = source

    # Enforce Discord's total embed budget even under adversarial input. Links
    # and filing identity are retained; long optional fields shrink first.
    def length() -> int:
        return len(embed["title"]) + len(embed["description"]) + len(embed["footer"]["text"]) + sum(len(f["name"]) + len(f["value"]) for f in fields)

    while length() > 5800:
        candidates = [f for f in fields if f["name"] not in {"Filing", "Research links"} and len(f["value"]) > 100]
        if not candidates:
            break
        longest = max(candidates, key=lambda f: len(f["value"]))
        target = max(100, len(longest["value"]) - (length() - 5800))
        longest["value"] = longest["value"][:target - 1].rstrip("\\") + "…"

    return {"username": "Transhare • IPO Intelligence", "allowed_mentions": {"parse": []}, "embeds": [embed]}


def export_watchlist(assessments: Iterable[Assessment]) -> str:
    """TradingView expects comma-separated exchange-prefixed symbols."""
    symbols = {tradingview_symbol(a) for a in assessments if a.eligible}
    symbols.discard("")
    return ",".join(sorted(symbols)) + ("\n" if symbols else "")


def _report_md(value: object) -> str:
    return md(value, max(1024, 2 * len(str(value or "")) + 10))


def render_report(assessments: Iterable[Assessment], summary: dict) -> str:
    """A complete, source-linked audit; no hidden rejects or guessed values."""
    entries = sorted(list(assessments), key=lambda a: (a.filing.filed, a.company, a.filing.accession), reverse=True)
    eligible = [a for a in entries if a.eligible]
    review = [a for a in entries if a.disposition == "review"]
    rejected = [a for a in entries if a.disposition == "rejected"]
    lines = ["# Transhare / VStock — IPO Intelligence", "", "Evidence-led filing review. A filing stage does not predict an IPO date, price move, or trading availability.", "", "## Scan record", "", "| Measure | Result |", "| --- | --- |"]
    for key, value in summary.items():
        if any(word in key.lower() for word in ("secret", "token", "webhook", "password", "credential")):
            continue
        if isinstance(value, (list, dict)):
            value = json.dumps(value, ensure_ascii=False, sort_keys=True)
        lines.append(f"| {_report_md(key.replace('_', ' ').capitalize())} | {_report_md(value)} |")
    lines.extend([f"| Qualified filings | {len(eligible)} |", f"| Held for review | {len(review)} |", f"| Rejected filings | {len(rejected)} |", "", "## Qualified filings", ""])
    if not eligible:
        lines.extend(["No filing met all qualification rules in this scan.", ""])
    for a in eligible:
        lines.extend(_assessment_report(a))

    lines.extend(["## Held for review", "", "Incomplete or ambiguous evidence does not produce an IPO alert.", ""])
    if not review:
        lines.extend(["None.", ""])
    for a in review:
        lines.extend(_assessment_report(a))

    lines.extend(["## Rejected filings", "", "| Issuer / symbol | Filing | Reason | Source |", "| --- | --- | --- | --- |"])
    for a in rejected:
        url = _filing_url(a)
        reason = "; ".join(a.reasons) or "Not qualified"
        lines.append(f"| {_report_md(a.company)} / {_report_md(a.ticker or 'pending')} | {_report_md(a.filing.form)} · {_report_md(a.filing.filed)} | {_report_md(reason)} | " + (f"[SEC filing]({url})" if url else "Unavailable") + " |")
    if not rejected:
        lines.append("| None | — | — | — |")

    # Preserve unexpected dispositions for diagnosis rather than disappearing.
    others = [a for a in entries if a.disposition not in {"eligible", "review", "rejected"}]
    if others:
        lines.extend(["", "## Other assessment outcomes", ""])
        for a in others:
            lines.extend(_assessment_report(a))

    lines.extend(["", "## TradingView watchlist", "", "Only qualified, disclosed symbols on supported exchanges are included. A proposed symbol may not yet resolve on TradingView.", "", "```text", export_watchlist(eligible).rstrip() or "No qualified symbols", "```", "", "## Interpretation", "", "- PIPELINE: registration filed; timing unconfirmed.", "- TERMS FILED: proposed offering terms disclosed; timing unconfirmed.", "- EFFECTIVE: matching registration declared effective; this does not establish a trading date.", "- FINAL PROSPECTUS: a recent IPO final prospectus; trading status is not independently verified.", "- Offered shares are the offering size disclosed in a prospectus, not a verified tradable float.", "- Unknown fields are omitted. The complete SEC prospectus governs.", ""])
    return "\n".join(lines)


def _assessment_report(a: Assessment) -> list[str]:
    source = _filing_url(a)
    lines = [f"### {_report_md(a.ticker or 'Symbol pending')} · {_report_md(a.company)}", "", f"**{_report_md(a.stage)}** — {_report_md(a.stage_detail)}", "", f"Disposition: **{_report_md(a.disposition)}**  ", f"Filing: {_report_md(a.filing.form)} · {_report_md(a.filing.filed)} · `{_report_md(a.filing.accession)}`  ", f"Registration: {_report_md(a.filing.file_number or 'not disclosed')} · amendments: {a.amendment_count}  ", f"Transfer agent: {_report_md(a.transfer_agent or 'unconfirmed')} · Exchange: {_report_md(a.exchange or 'unconfirmed')}", ""]
    if source:
        lines.extend([f"[Primary SEC filing]({source})", ""])
    if a.reasons:
        lines.extend(["**Qualification notes**", ""] + [f"- {_report_md(r)}" for r in a.reasons] + [""])
    if a.facts:
        lines.extend(["| Disclosed fact | Value | Filing evidence |", "| --- | --- | --- |"])
        for key, evidence in a.facts.items():
            url = _sec_url(evidence.url) or source
            support = _report_md(evidence.excerpt)
            if url:
                support += f" [Source]({url})"
            lines.append(f"| {_report_md(key.replace('_', ' ').capitalize())} | {_report_md(evidence.value)} | {support} |")
        lines.append("")
    notes = list(a.flags) + list(a.warnings)
    if notes:
        lines.extend(["**Structure / open questions**", ""] + [f"- {_report_md(n)}" for n in notes] + [""])
    return lines
