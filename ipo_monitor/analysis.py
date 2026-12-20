"""Conservative, evidence-backed IPO qualification.

This module makes no network calls and no price predictions.  A mention of an
exchange or transfer agent is not enough: the prospectus must describe the
issuer's own IPO and the relevant firm's actual role.  Missing evidence is a
review item, never a fabricated fact.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from html import unescape
from html.parser import HTMLParser

from .models import Assessment, Evidence, Filing, IssuerHistory
from .sec import FINALS, FORMS as SUPPORTED_FORMS

PERIODIC_FORMS = {"10-K", "10-K/A", "10-Q", "10-Q/A", "20-F", "20-F/A", "40-F", "40-F/A"}
_BLOCKS = {"p", "div", "tr", "h1", "h2", "h3", "h4", "h5", "li", "br", "hr", "table"}
_TRANSLATE = str.maketrans({"\u00a0": " ", "\u200b": "", "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-", "\u2212": "-"})
_FLAGS = re.I | re.S
_SECURITY = r"(?:(?:class\s+[a-z]\s+)?(?:ordinary|common|preferred)\s+(?:shares|stock)|(?:American\s+depositary\s+(?:shares|receipts)|ADSs?|units|shares|securities))"
_NAME = r"[A-Z][A-Za-z0-9&.'(),\- ]{1,110}?"


class _VisibleText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        style = re.sub(r"\s+", "", values.get("style") or "").lower()
        hide = tag in {"script", "style", "head", "ix:hidden"} or "display:none" in style or "visibility:hidden" in style or "hidden" in values
        if self.hidden or hide:
            if tag not in {"br", "hr", "img", "meta", "link", "input", "wbr"}:
                self.hidden.append(tag)
            return
        if tag in _BLOCKS:
            self.parts.append("\n")
        elif tag in {"td", "th"}:
            self.parts.append(" ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if self.hidden:
            if tag in self.hidden:
                index = len(self.hidden) - 1 - self.hidden[::-1].index(tag)
                del self.hidden[index:]
            return
        if tag in _BLOCKS:
            self.parts.append("\n")
        elif tag in {"td", "th"}:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(data)


def filing_text(document: str) -> str:
    """Return visible text with paragraphs, without scripts or hidden XBRL."""
    if re.search(r"<\s*(?:html|body|div|p|table|tr|span|ix:|DOCUMENT)\b", document, re.I):
        parser = _VisibleText()
        parser.feed(document)
        document = "".join(parser.parts)
    document = unescape(document).translate(_TRANSLATE)
    lines = [re.sub(r"[\t\r\f\v ]+", " ", line).strip() for line in document.split("\n")]
    return "\n".join(line for line in lines if line)


def _compact(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _snippet(text: str, start: int, end: int, *, margin: int = 70, limit: int = 550) -> str:
    left = max(0, start - margin)
    right = min(len(text), end + margin)
    if left:
        boundary = text.find(" ", left, start)
        if boundary >= 0:
            left = boundary + 1
    value = _compact(text[left:right])
    return value[:limit].rstrip()


def _fact(result: Assessment, key: str, value: str, text: str, match: re.Match[str], *, url: str = "") -> None:
    result.facts[key] = Evidence(value=_compact(value), excerpt=_snippet(text, match.start(), match.end()), url=url or result.filing.url)


def _date(value: str) -> date | None:
    try:
        return date.fromisoformat(value[:10])
    except (TypeError, ValueError):
        return None


def _same_registration(left: Filing, right: Filing) -> bool:
    return bool(left.file_number and right.file_number and left.file_number.strip() == right.file_number.strip())


def _later(candidate: Filing, selected: Filing) -> bool:
    if candidate.accession == selected.accession:
        return False
    if candidate.filed != selected.filed:
        return candidate.filed > selected.filed
    if candidate.accepted_at and selected.accepted_at:
        return candidate.accepted_at > selected.accepted_at
    # A final prospectus or withdrawal on the same date supersedes a preliminary
    # filing when exact acceptance timestamps are unavailable.
    return candidate.form.upper() in (FINALS | {"RW"}) and selected.form.upper() != candidate.form.upper()


def _ipo_statement(cover: str, company: str = "") -> re.Match[str] | None:
    introduction = r"\bThis\s+is\s+(?:the|an|a|our)\s+(?:(?:firm[ -]commitment\s+)?underwritten\s+|firm[ -]commitment\s+)?initial\s+public\s+offering"
    qualification = r"(?:\s*\([^)]{1,100}\)|,\s+or\s+the\s+\"offering,?\")?(?:\s+on\s+a\s+(?:self[ -]underwritten,?\s+)?(?:firm[ -]commitment|best[ -]efforts)\s+basis)?"
    patterns = [
        introduction + qualification + r"\s+of\s+our\s+(?:[\d,]+\s+)?" + _SECURITY,
        r"\bThis\s+is\s+our\s+initial\s+public\s+offering\b",
        r"\bWe\s+are\s+offering\b[^.;]{0,240}\bin\s+(?:our|an|the)\s+initial\s+public\s+offering\b",
        r"\bThis\s+prospectus\s+relates\s+to\s+(?:the|our|an)\s+initial\s+public\s+offering\s+of\s+our\s+" + _SECURITY,
        r"\bWe\s+are\s+making\s+(?:our|an)\s+initial\s+public\s+offering\s+of\s+our\s+" + _SECURITY,
    ]
    if re.search(r"[a-z0-9]", company, re.I):
        # SEC's issuer name sometimes abbreviates a suffix that is spelled out on
        # the cover. Match only that harmless legal-suffix variation, not fuzzy
        # company-name similarity.
        suffixes = {"co": r"(?:Co\.?|Company)", "and": r"(?:and|&)", "&": r"(?:and|&)", "ltd": r"(?:Ltd\.?|Limited)", "limited": r"(?:Ltd\.?|Limited)",
                    "inc": r"(?:Inc\.?|Incorporated)", "incorporated": r"(?:Inc\.?|Incorporated)",
                    "corp": r"(?:Corp\.?|Corporation)", "corporation": r"(?:Corp\.?|Corporation)"}
        tokens = re.sub(r"[,.]", " ", re.sub(r"/[A-Z]{2}$", "", company)).split()
        name = r"\s*,?\s+".join(suffixes.get(token.lower(), re.escape(token)) for token in tokens)
        patterns.append(r"\bThis\s+prospectus\s+relates\s+to\s+(?:\(i\)\s+)?(?:an|the)\s+initial\s+public\s+offering" + qualification + r"\s+of\b[^;]{1,250}?\b" + name + r"\b")
        patterns.append(introduction + qualification + r"\s+(?:of|by)\b[^;]{0,350}?\b" + name + r"\b")
    for pattern in patterns:
        match = re.search(pattern, cover, _FLAGS)
        if match:
            return match
    return None


def _non_ipo_reason(cover: str) -> tuple[str, re.Match[str]] | None:
    patterns = [
        ("Resale prospectus for selling securityholders.", r"\bThis\s+prospectus\s+(?:relates\s+to|covers)\s+(?:the\s+)?(?:offer\s+and\s+)?(?:resale|resales)\b"),
        ("Resale registration for selling securityholders.", r"\bWe\s+are\s+registering\b[^.;]{0,180}\b(?:for\s+resale|resale\s+by|on\s+behalf\s+of\s+(?:the\s+)?selling)\b"),
        ("Secondary offering by selling securityholders.", r"\bThis\s+(?:offering|prospectus)\s+(?:is|relates\s+to)\s+(?:a\s+|the\s+)?secondary\s+offering\b"),
        ("Shelf prospectus; a fresh IPO is not established.", r"\bThis\s+prospectus\s+is\s+part\s+of\s+(?:a\s+)?(?:shelf\s+registration|registration\s+statement\b[^.;]{0,120}\bshelf)") ,
        ("Direct listing/resale is outside the fresh underwritten IPO scope.", r"\b(?:our\s+direct\s+listing|Unlike\s+an\s+initial\s+public\s+offering,\s+the\s+resale)\b"),
        ("Issuer's securities are already trading or quoted.", r"\bOur\s+(?:[A-Za-z-]+\s+){0,5}(?:shares|stock|units|ADSs?|securities)\s+(?:(?:are|is)\s+(?:(?:currently|presently|already)\s+)?(?:listed\s+(?:and\s+traded\s+)?on|quoted\s+on|traded\s+on|trading\s+on)|(?:(?:currently|presently|already)\s+)?trade(?:s)?\s+on)\b"),
        ("Issuer's securities have already begun trading.", r"\bOur\s+(?:[A-Za-z-]+\s+){0,5}(?:shares|stock|units|ADSs?|securities)\s+(?:began|commenced|have\s+begun)\s+trading\b"),
        ("Issuer has already completed its IPO.", r"\bWe\s+(?:have\s+)?completed\s+our\s+initial\s+public\s+offering\b"),
    ]
    for reason, pattern in patterns:
        for match in re.finditer(pattern, cover, _FLAGS):
            if "already" in reason:
                # A present-tense predicate inside 'if/assuming/once ...' is a
                # future risk scenario, not evidence that trading has started.
                prefix = cover[max(0, match.start() - 250):match.start()]
                clause = re.split(r"[.;!?]", prefix)[-1]
                if re.search(r"\b(?:if|assuming|when|once|until|unless|whether|provided|upon|after|before|should|expect|anticipate|intend|plan|subject\s+to|in\s+the\s+event|commencing\s+on\s+the\s+(?:first\s+)?date\s+on\s+which)\b", clause, re.I):
                    continue
            return reason, match
    return None


def _agent(result: Assessment, text: str) -> None:
    agent_pattern = r"(?:Transhare(?:\s+Corporation)?|V[\s-]*Stock\s+Transfer(?:,?\s*(?:LLC|L\.L\.C\.))?)"
    role = r"transfer\s+agent(?:\s+and\s+(?:(?:branch\s+)?registrar|warrant\s+agent))?,?"
    patterns = [
        rf"\b(?:Our\s+)?{role}\s+in\s+(?:the\s+)?(?:United States|U\.?S\.?)\s+(?:is|will be)\s+(?P<agent>{agent_pattern})\b",
        rf"\b(?:Our\s+)?{role}\s*(?:(?:for|of)\s+[^.;]{{1,120}}?\s+)?(?:is|will\s+be|shall\s+be|:)\s*(?P<agent>{agent_pattern})\b",
        rf"\b(?P<agent>{agent_pattern})\s*(?:,\s*[^.;]{{0,180}}?\s*)?(?:is|will\s+(?:act|serve)\s+as|serves\s+as|acts\s+as)\s+(?:our|the)\s+{role}\b",
        rf"\bWe\s+have\s+(?:appointed|engaged|retained)\s+(?P<agent>{agent_pattern})(?:,\s+(?:telephone|located|with\s+offices)[^.;]{{2,160}}?,)?(?:\s+to\s+(?:act|serve)|\s+as)?\s+(?:as\s+)?(?:our|the)\s+{role}\b",
        rf"\bTransfer\s+Agent\s*:\s*(?P<agent>{agent_pattern})\b",
        rf"(?:^|\n)\s*Transfer\s+Agent(?:\s+and\s+Registrar)?\s*:?\s*(?P<agent>{agent_pattern})\b",
        rf"\bTransfer\s+Agent(?P<agent>{agent_pattern})\b(?=\s+Use\s+of\s+proceeds)",
    ]
    candidates: list[tuple[int, re.Match[str]]] = []
    for pattern in patterns:
        for match in re.finditer(pattern, text, _FLAGS):
            prefix = text[max(0, match.start() - 80):match.start()]
            clause = text[match.start():match.end()]
            if re.search(r"\b(?:former|previous|prior|terminated|replaced)\s+(?:[A-Za-z]+\s+){0,3}$", prefix, re.I):
                continue
            if re.search(r"\b(?:not|no\s+longer|formerly|previously)\b", clause, re.I):
                continue
            # A subsequent explicit termination overrides an earlier boilerplate
            # description of the same firm's role.
            agent_name = re.escape(match.group("agent"))
            termination = re.search(rf"(?:\b{agent_name}\b[^.;]{{0,65}}\b(?:no\s+longer|ceased)|\b(?:terminated|replaced)\s+{agent_name}\b)", text, _FLAGS)
            if termination:
                continue
            candidates.append((match.start(), match))
    if not candidates:
        return
    if len({m.group("agent").lower().startswith("transhare") for _, m in candidates}) > 1:
        result.warnings.append("Conflicting agent roles in this prospectus. Confirm the share class.")
        return
    _, match = min(candidates, key=lambda item: item[0])
    result.transfer_agent = "Transhare Corporation" if match.group("agent").lower().startswith("transhare") else "VStock Transfer"
    _fact(result, "transfer_agent", result.transfer_agent, text, match)


def _listing(result: Assessment, cover: str) -> None:
    exchange = r"(?P<exchange>(?:the\s+){0,2}(?:Nasdaq(?:\s+(?:Capital|Global(?:\s+Select)?|Stock)\s+Market)?|NYSE\s+American|New\s+York\s+Stock\s+Exchange(?:\s+American)?|NYSE))"
    patterns = [
        rf"\bWe\s+(?:have\s+applied|applied|will\s+apply|intend(?:\s+to\s+apply)?|plan(?:\s+to\s+apply)?|expect|have\s+been\s+approved|have\s+submitted\s+an\s+application)\s+(?:to|for)\s+(?:list|listing(?:\s+of)?)\b[^.;]{{0,220}}?\bon\s+{exchange}\b",
        rf"\bWe\s+(?:have\s+applied|have\s+been\s+approved|will\s+apply|intend\s+to\s+apply)\s+to\s+have\s+our\b[^.;]{{0,170}}?\blisted\s+on\s+{exchange}\b",
        rf"\bWe\s+have\s+reserved\s+(?:the\s+)?symbol\s+[\"']?(?P<reserved_ticker>(?-i:[A-Z][A-Z0-9.\-/]{{0,9}}))[\"']?\s+for\s+(?:purposes\s+of\s+|the\s+)?listing\s+(?:of\s+)?our\b[^.;]{{0,160}}?\bon\s+{exchange}\b",
        rf"\bWe\s+(?:have\s+applied|intend\s+to\s+apply|plan\s+to\s+apply)\s+(?:for\s+)?(?:the\s+)?listing\s+of\b[^.;]{{0,220}}?\bon\s+{exchange}\b",
        rf"\bOur\s+(?:[A-Za-z-]+\s+){{0,5}}(?:shares|stock|units|ADSs?|securities)\s+(?:have\s+been|are)\s+approved\s+for\s+listing\s+on\s+{exchange}\b",
        rf"\bOur\s+(?:[A-Za-z-]+\s+){{0,5}}(?:shares|stock|units|ADSs?|securities)\s+(?:will|are\s+expected\s+to)\s+(?:be\s+listed|begin\s+trading|trade)\s+on\s+{exchange}\b",
        rf"\b(?:The\s+)?{_SECURITY}\s+(?:offered\s+(?:hereby|in\s+this\s+offering)\s+)?(?:have\s+been|are)\s+approved\s+for\s+listing\s+on\s+{exchange}\b",
    ]
    patterns += [
        rf"\bWe\s+(?:have\s+)?received\s+(?:the\s+)?approval\s+to\s+list\s+our\s+{_SECURITY}\s+(?:on|from)\s+{exchange}\b",
        rf"""\bOur\s+(?:[A-Za-z-]+\s+){{0,5}}(?:stock|shares?|units|ADSs?)\s+(?:has\s+been|have\s+been|is|are)\s+approved\s+for\s+listing\s+under\s+the\s+(?:trading\s+)?symbol\s+["'](?P<reserved_ticker>(?-i:[A-Z][A-Z0-9.]{{0,9}}))["']\s+on\s+{exchange}\b""",
        rf"\bWe\s+have\s+received\s+the\s+approval\s+letter\s+to\s+have\s+our\s+[^.;]{{1,100}}?\s+listed\s+on\s+{exchange}\b",
        rf"\bWe\s+have\s+received\s+the\s+approval\s+letter\s+from\s+{exchange}(?:\s*\([^)]{{1,30}}\))?(?=\s+under\s+the\s+symbol)",
        rf"\b(?:The\s+)?(?:Nasdaq(?:\s+Stock\s+Market)?|NYSE)(?:\s*\([^)]{{1,30}}\))?\s+has\s+approved\s+the\s+listing\s+of\s+our\b[^.;]{{1,100}}?\bon\s+{exchange}\b",
        rf"\bWe\s+(?:have\s+)?received\s+(?:the\s+)?approval(?:\s+letter)?\s+from\s+{exchange}(?:\s+LLC)?(?:\s*\([^)]{{1,40}}\))?\s+to\s+list\s+our\s+[^.;]{{1,80}}?(?=\s+under\s+the\s+(?:trading\s+)?symbol)",
        rf"\bWe\s+have\s+(?:obtained|received)\s+(?:the\s+)?approval(?:\s+letter)?(?:\s+from\s+[^.;]{{1,100}}?)?\s+(?:to\s+list|for\s+(?:the\s+)?listing\s+of)\s+[^.;]{{1,110}}?\bon\s+{exchange}\b",
        rf"\bOur\s+(?:[A-Za-z-]+\s+){{0,5}}(?:stock|shares?|units|ADSs?|securities)\s+(?:has\s+been|have\s+been|is|are)\s+approved\s+(?:to\s+trade|to\s+list|to\s+be\s+listed|for\s+trading|for\s+listing)\s+on\s+{exchange}\b",
    ]
    candidates = [match for pattern in patterns for match in re.finditer(pattern, cover, _FLAGS)]
    if not candidates:
        return
    match = min(candidates, key=lambda item: item.start())
    raw = match.group("exchange").lower()
    result.exchange = "NASDAQ" if "nasdaq" in raw else "NYSE AMERICAN" if "american" in raw else "NYSE"
    after_listing = cover[match.end():match.end() + 100]
    if result.exchange == "NASDAQ" and re.search(r"\s*/\s*(?:the\s+)?New\s+York\s+Stock\s+Exchange|\s*/\s*NYSE", after_listing, re.I):
        result.exchange = "NASDAQ / NYSE (not selected)"
        result.warnings.append("Prospectus names NASDAQ/NYSE alternatives; final exchange is not selected.")
    _fact(result, "exchange", result.exchange, cover, match)
    for listing in sorted(candidates, key=lambda item: item.start()):
        reserved = listing.groupdict().get("reserved_ticker", "")
        if reserved and reserved.rstrip(".") not in {"NASDAQ", "NYSE", "TBD", "PENDING", "NONE"}:
            result.ticker = reserved.rstrip(".")
            _fact(result, "ticker", result.ticker, cover, listing)
            break
        after = cover[listing.end():listing.end() + 160]
        # Normalize the printed NYSE unit suffix, never substitute the common.
        unit = re.search(r"""(?i:under\s+(?:the\s+)?(?:trading\s+)?symbol)\s+["']([A-Z]{1,5})\s+U\.?["']""", after)
        if unit and result.exchange == "NYSE" and re.search(r"\bunits\b", listing.group(), re.I):
            result.ticker = unit.group(1) + ".U"
            excerpt = _snippet(cover, listing.start(), listing.end() + unit.end(), margin=20)
            result.facts["ticker"] = Evidence(result.ticker, excerpt, result.filing.url)
            result.warnings.append("Unit symbol normalized to .U. Confirm broker notation before use.")
            break
        ticker = re.search(r"\b(?i:under\s+(?:the\s+)?(?:proposed\s+)?(?:trading\s+|ticker\s+)?symbol)\s+[\"'](?P<ticker>[A-Z][A-Z0-9.\-/]{0,9})[.,]?[\"']", after)
        if ticker and ticker.group("ticker").rstrip(".") not in {"NASDAQ", "NYSE", "TBD", "PENDING", "NONE"}:
            result.ticker = ticker.group("ticker").rstrip(".")
            excerpt = _snippet(cover, listing.start(), listing.end() + ticker.end(), margin=20)
            result.facts["ticker"] = Evidence(result.ticker, excerpt, result.filing.url)
            break


def _terms(result: Assessment, text: str, ipo: re.Match[str]) -> None:
    # The cover's offering statement is more reliable than hypothetical dilution
    # calculations or amounts in financial statements later in the prospectus.
    cover = text[max(0, ipo.start() - 1800): min(len(text), ipo.end() + 5000)]
    offered = re.search(rf"\bWe\s+are\s+offering\s+(?:up\s+to\s+)?(?P<count>\d[\d,]*(?:\.\d+)?(?:\s+million)?)\s+(?P<security>{_SECURITY})\b", cover, _FLAGS)
    if not offered:
        offered = re.search(rf"\bThis\s+is\s+(?:the|an|our)\s+(?:firm\s+commitment\s+)?initial\s+public\s+offering(?:\s*\([^)]{{1,100}}\))?\s+of\s+(?:our\s+)?(?P<count>\d[\d,]+)\s+(?P<security>{_SECURITY})\b", cover, _FLAGS)
    if offered:
        _fact(result, "offered_shares", f"{offered.group('count')} {offered.group('security')} offered (not public float)", cover, offered)
    money = r"(?:US\s*\$|U\.S\.\s*\$|\$)\s*(\d+(?:,\d{3})*(?:\.\d{1,4})?)"
    price_context = r"(?:initial\s+public\s+offering|public\s+offering|offering)\s+price(?:\s+(?:per\s+(?:ordinary\s+share|share|unit|ADS)|of\s+(?:(?:the|our)\s+)?(?:(?:class\s+[a-z]\s+)?(?:ordinary\s+shares|common\s+(?:shares|stock))|shares|units|ADSs)))?"
    range_patterns = [
        rf"\b{price_context}[^.;]{{0,100}}?\bbetween\s+{money}\s+(?:and|to)\s+{money}",
        rf"\b{price_context}[^.;]{{0,100}}?\b(?:range\s+of|from)\s+{money}\s*(?:to|-)\s*{money}",
    ]
    for pattern in range_patterns:
        match = re.search(pattern, cover, _FLAGS)
        if match:
            low, high = match.group(1), match.group(2)
            if float(low.replace(",", "")) > 0 and float(high.replace(",", "")) >= float(low.replace(",", "")):
                _fact(result, "price_range", f"${low}-${high} proposed", cover, match)
                break
    exact = re.search(rf"\b{price_context}\s+(?:is|will\s+be|has\s+been\s+set\s+at|of)\s+{money}\s+(?:per|for\s+each)\s+(?:(?:class\s+[a-z]\s+)?(?:ordinary|common)\s+share|share|unit|ADS)\b", cover, _FLAGS)
    if not exact:
        exact = re.search(rf"\bEach\s+unit\s+has\s+an\s+offering\s+price\s+of\s+{money}\s+and\s+consists\s+of\b", cover, _FLAGS)
    if exact:
        prefix = cover[max(0, exact.start() - 70):exact.start()]
        if not re.search(r"\b(?:assum(?:e|ed|ing)|midpoint|illustrat(?:ive|ion)|hypothetical)\b", prefix, re.I):
            amount = exact.group(1)
            suffix = "stated IPO price" if result.filing.form.upper() in FINALS else "proposed"
            if exact.group().lower().startswith("each unit"):
                suffix += " per unit"
            _fact(result, "offer_price", f"${amount} {suffix}", cover, exact)


def _entity_name(value: str) -> str:
    return _compact(value).strip(" ,;:")


def _research(result: Assessment, text: str, cover: str) -> None:
    # Role-anchored names only. A frequently recurring provider somewhere in a
    # document is not sufficient evidence that it works on this offering.
    patterns = {
        "underwriter": [
            rf"\bunderwriting\s+agreement\s+with\s+(?P<name>{_NAME})(?=,\s+as\s+(?:the\s+)?representative|\s+as\s+(?:the\s+)?representative|,?\s+(?:who|which)\s+(?:is|will)|\s*\(\s*\"(?:the\s+)?(?:Representative|Underwriter)\")",
            rf"\b(?P<name>{_NAME})\s+(?:is\s+acting|will\s+act|acts|is\s+serving|will\s+serve)\s+as\s+(?:the\s+)?(?:sole\s+)?(?:representative\s+of\s+(?:the\s+)?underwriters|underwriter|book(?:-|\s)?running\s+manager)\b",
            rf"\b(?:Our\s+)?(?:sole\s+)?underwriter\s+is\s+(?P<name>{_NAME})(?=[.;]|,\s+(?:a|which)\b)",
        ],
        "auditor": [
            rf"\bOur\s+(?:current\s+)?(?:independent\s+(?:registered\s+)?public\s+accounting\s+firm|auditor)\s*(?:is\s+|,\s*)(?P<name>{_NAME})(?=,\s+(?:is|which|a|an|located)\b|\s+is\s+(?:not\s+)?headquartered|\.(?:\s|$)|[;\n])",
            rf"\b(?:have\s+been|were)\s+audited\s+by\s+(?P<name>{_NAME})(?=,\s+(?:our|an|independent|located|a\s+registered)\b|\s+as\s+(?:set\s+forth|stated)\b)",
        ],
        "counsel": [
            rf"\bWe\s+(?:are(?:\s+being)?|will\s+be)\s+represented\s+by\s+(?P<name>{_NAME})\s+with\s+respect\s+to\s+(?:certain\s+)?legal\s+matters\s+(?:as\s+to|of)\s+(?:United\s+States|U\.S\.)(?=\s|$)",
            rf"\blegal\s+matters\s+as\s+to\s+(?:United\s+States|U\.S\.)[^.;]{{0,180}}?\b(?:passed\s+upon|advised)\s+for\s+us\s+by\s+(?P<name>{_NAME})(?=\.(?:\s|$)|,\s+(?:our|as)\b)",
            rf"\b(?:Our\s+)?(?:U\.S\.|United\s+States)\s+(?:legal\s+)?counsel\s+is\s+(?P<name>{_NAME})(?=\.(?:\s|$)|,\s+(?:a|which)\b)",
        ],
    }
    for key, options in patterns.items():
        for pattern in options:
            for match in re.finditer(pattern, text, _FLAGS):
                name = _entity_name(match.group("name"))
                # Matching a sentence after "auditor is" is not a firm name.
                if (2 <= len(name) <= 100 and name[0].isupper()
                        and not re.search(r"\b(?:underwriting\s+agreement|we|our|the\s+company|have\s+been|not|offering|this|that|will|has|had|have|may|was|is|were|are|as\s+of|incurred|agreed|acting|to\s+be)\b", name, re.I)
                        and not re.search(r"[a-z]{4,}\.\s+[A-Z]", name)):
                    _fact(result, key, name, text, match)
                    break
            if key in result.facts:
                break
    locations = r"(?:Cayman\s+Islands|British\s+Virgin\s+Islands|Bermuda|Delaware|Nevada|Hong\s+Kong|Singapore|China|PRC|United\s+States|Japan|Malaysia|Taiwan|Australia|Canada)"
    domicile_patterns = [
        rf"\b(?:We\s+are|Our\s+(?:Company|company)\s+is)\s+(?:a[n]?\s+)?(?P<place>{locations})\s+(?:holding\s+company|corporation|company)\b",
        rf"\bWe\s+(?:are|were)\s+(?:incorporated|organized)\s+(?:in|under\s+the\s+laws\s+of)\s+(?:the\s+)?(?P<place>{locations})\b",
    ]
    for pattern in domicile_patterns:
        match = re.search(pattern, cover, _FLAGS)
        if match:
            _fact(result, "domicile", match.group("place"), cover, match)
            break
    operations_patterns = [
        rf"\bWe\s+(?:primarily\s+)?conduct\s+(?:all\s+|substantially\s+all\s+of\s+)?our\s+(?:business\s+)?operations\s+in\s+(?P<place>{locations})\b",
        rf"\b(?:all|substantially\s+all)\s+(?:of\s+)?our\s+operations\s+(?:are\s+(?:conducted|located)\s+)?in\s+(?P<place>{locations})\b",
        rf"\bOur\s+(?:Operating\s+)?(?:Subsidiary's\s+)?operations\s+are\s+conducted\s+in\s+(?P<place>{locations})\b",
    ]
    for pattern in operations_patterns:
        match = re.search(pattern, cover, _FLAGS)
        if match:
            _fact(result, "operations", match.group("place"), cover, match)
            break


def _flags(result: Assessment, cover: str) -> None:
    spac = re.search(r"\bWe\s+are\s+(?:a[n]?\s+)?(?:(?:newly\s+(?:organized|incorporated)|blank)[ -])?(?:blank[ -]check\s+company|special\s+purpose\s+acquisition\s+company)\b", cover, re.I)
    if not spac and re.search(r"\bour\s+initial\s+business\s+combination\b", cover, re.I):
        spac = re.search(r"\b(?:blank[ -]check\s+company|special\s+purpose\s+acquisition\s+company)\b", cover[:2400], re.I)
    if not spac and re.search(r"\b(?:our|the)\s+initial\s+business\s+combination\b", cover[:12000], re.I):
        spac = re.search(r"\b(?:is|we\s+are)\s+a\s+(?:newly\s+(?:incorporated|organized)\s+)?(?:blank[ -]check\s+company|special\s+purpose\s+acquisition\s+company)\b", cover[:3500], re.I)
    if not spac:
        spac = re.search(r"\b(?:is|we\s+are)\s+a\s+(?:newly\s+(?:incorporated|organized)\s+)?blank[ -]check\s+company\b[^.]{0,170}\b(?:initial\s+business\s+combination|formed\s+for\s+the\s+purpose\s+of\s+effecting)\b", cover[:3500], re.I)
    if spac:
        result.is_spac = True
        result.flags.append("SPAC / blank-check company")
        _fact(result, "spac", "SPAC / blank-check company", cover, spac)
    # These flags require positive first-person statements; generic risk
    # discussions, definitions, negations and a word such as 'review' do not count.
    vie = re.search(r"\bWe\s+(?:conduct|operate|control|consolidate)\b[^.;]{0,100}\b(?:through|using|via)\s+(?:(?:a|our|the)\s+)?variable\s+interest\s+entit(?:y|ies)\b", cover, _FLAGS)
    if vie and not re.search(r"\b(?:not|no|never)\b", vie.group(), re.I):
        result.flags.append("VIE structure explicitly disclosed")
        _fact(result, "vie", "VIE structure explicitly disclosed", cover, vie)
    warrant = re.search(r"\bWe\s+are\s+offering\b[^.;]{0,220}\b(?:(?:pre[ -]?funded\s+)?warrants)\b", cover, _FLAGS)
    if warrant and not re.search(r"\b(?:not|no)\b", warrant.group(), re.I):
        value = "Pre-funded warrants in offering" if re.search(r"pre[ -]?funded", warrant.group(), re.I) else "Warrants in offering"
        result.flags.append(value)
        _fact(result, "warrants", value, cover, warrant)
    for pattern, label in [
        (r"\bThis\s+offering\s+is\s+(?:being\s+)?conducted\s+on\s+a\s+firm\s+commitment\s+basis\b", "Firm-commitment offering"),
        (r"\bThis\s+offering\s+is\s+(?:being\s+)?conducted\s+on\s+a\s+best[ -]efforts\s+basis\b", "Best-efforts offering"),
    ]:
        match = re.search(pattern, cover, re.I)
        if match:
            result.flags.append(label)
            _fact(result, "offering_basis", label, cover, match)
            break


def final_age(filed: date, today: date) -> int:
    """Weekends consume no filing review days. Bound work even for an old final."""
    weeks, extra = divmod((today - filed).days, 7)
    return weeks * 5 + sum((today - timedelta(days=i)).weekday() < 5 for i in range(extra))


def analyze_filing(filing: Filing, document: str, history: IssuerHistory, *, as_of: date, recent_final_days: int = 2) -> Assessment:
    """Qualify a primary prospectus using facts available on ``as_of``.

    Eligible does not mean attractive, imminent, or trading.  It means a fresh
    IPO prospectus has the positive evidence required by this monitor's scope.
    """
    result = Assessment(filing=filing, company=filing.company or history.name)
    form = filing.form.upper()
    filed = _date(filing.filed)
    if form not in SUPPORTED_FORMS:
        result.disposition = "rejected"
        result.reasons.append("Form is outside the IPO prospectus scope.")
        return result
    if not filed or filed > as_of:
        result.reasons.append("Filing date is missing, invalid, or after the evaluation date.")
        return result
    if not history.complete or history.cik.zfill(10) != filing.cik.zfill(10):
        result.reasons.append("Complete matching issuer history is required before alerting.")
        return result
    available = [item for item in history.filings if _date(item.filed) and _date(item.filed) <= as_of]
    periodic = [item for item in available if item.form.upper() in PERIODIC_FORMS]
    # A reporting history can predate an exchange debut. Require affirmative
    # first-market language and a primary offering, not just a Nasdaq reference.
    visible = filing_text(document)
    text = _compact(visible)
    front = text[:24000]
    first_listed = re.search(r"\bthis is our first listed public offering\b", front, re.I)
    no_market = re.search(
        r"\b(?:there (?:is|has been|had been|was) (?:(?:currently|presently) )?no (?:established )?public (?:trading )?market"
        r"|there has never been,? any (?:established )?public (?:trading )?market) for our\b", front, re.I)
    debut = no_market and (first_listed or _ipo_statement(front, result.company))
    prior_trade = re.search(r"\b(?:previously|formerly|currently) (?:listed|quoted|traded)\b", front, re.I)
    if periodic and not (form in FINALS and debut and not prior_trade):
        result.disposition = "rejected"
        earliest = min(periodic, key=lambda item: item.filed)
        result.reasons.append(f"Issuer has periodic-report history ({earliest.form}, {earliest.filed}); excluded from the fresh-IPO feed.")
        return result
    if not text:
        result.reasons.append("Primary prospectus text is unavailable.")
        return result
    cover = text[:60000]
    same_deal = [item for item in available if _same_registration(item, filing)]
    result.amendment_count = len({item.accession for item in same_deal if item.form.upper() in {"S-1/A", "F-1/A"} and item.filed <= filing.filed})
    if filing.file_number and form in {"S-1/A", "F-1/A"} and filing.accession not in {item.accession for item in same_deal}:
        result.amendment_count += 1
    if not filing.file_number:
        result.warnings.append("Registration file number unavailable; amendment/effectiveness linkage is unverified.")
    closed = [item for item in same_deal if item.form.upper() in (FINALS | {"RW"}) and _later(item, filing)]
    if closed:
        latest = max(closed, key=lambda item: (item.filed, item.accepted_at))
        result.disposition = "rejected"
        result.reasons.append(f"Superseded by later {latest.form} on {latest.filed}; stale pipeline filing suppressed.")
        return result
    if form in FINALS and final_age(filed, as_of) > max(0, recent_final_days):
        result.disposition = "rejected"
        result.reasons.append(f"Final prospectus is more than {max(0, recent_final_days)} weekdays old. Stale final alert suppressed.")
        return result
    non_ipo = _non_ipo_reason(cover)
    if non_ipo:
        result.disposition = "rejected"
        result.reasons.append(non_ipo[0])
        _fact(result, "exclusion", non_ipo[0], cover, non_ipo[1])
        return result
    ipo = first_listed if first_listed and no_market and not prior_trade else _ipo_statement(cover, result.company)
    if not ipo:
        if re.search(r"\b(?:filed\s+solely\b[^.]{0,160}\bexhibits?|does\s+not\s+contain\s+copies\s+of\s+the\s+prospectus)\b", cover, re.I):
            result.reasons.append("Exhibit-only amendment does not reproduce the prospectus; prior terms are not silently inherited.")
            return result
        result.reasons.append("Issuer's own explicit initial-public-offering statement was not found on the prospectus cover.")
        return result
    if ipo is first_listed:
        _fact(result, "ipo", "First listed public offering", cover, ipo)
        result.warnings.append("Issuer describes its first listed public offering. Review earlier reporting history.")
    else:
        _fact(result, "ipo", "Issuer explicitly describes its own initial public offering", cover, ipo)
    mixed = re.search(r"\b(?:contains\s+disclosure\b[^.]{0,120}\btwo\s+separate\s+final\s+prospectuses|Resale\s+Shares\b[^.]{0,180}\bconcurrently\s+with\s+our\s+initial\s+public\s+offering)\b", cover, re.I)
    if not mixed:
        mixed = re.search(r"\b(?:shares\s+offered\s+by\s+(?:the\s+)?selling\s+(?:share|stock)holders|(?:resale|selling\s+shareholder)\s+prospectus\s+(?:is|covers|relates)|(?:shares|securities)\s+to\s+be\s+sold\s+by\s+(?:the\s+)?selling\s+(?:share|stock)holders)\b", cover[:10000], re.I)
    if mixed:
        result.reasons.append("Combined IPO and concurrent resale registration requires review; resale supply is not treated as a standalone fresh IPO.")
        _fact(result, "concurrent_resale", "Separate IPO and resale prospectuses in the same registration", cover, mixed)
        return result
    earlier_finals = [item for item in same_deal if item.form.upper() in FINALS and item.accession != filing.accession and item.filed < filing.filed]
    if earlier_finals:
        result.reasons.append("Earlier final prospectus exists; fresh IPO status requires review.")
        return result
    _agent(result, visible)
    _listing(result, cover)
    _terms(result, cover, ipo)
    _research(result, text, cover)
    _flags(result, cover)
    if form in FINALS:
        result.stage = "FINAL PROSPECTUS"
        result.stage_detail = ("First listed public offering filed; trading start is unconfirmed."
                               if ipo is first_listed else "Final IPO prospectus filed; trading start is unconfirmed.")
    elif "price_range" in result.facts or "offer_price" in result.facts:
        result.stage = "TERMS FILED"
        result.stage_detail = "Proposed offering terms disclosed; pricing and launch date are unconfirmed."
    effectiveness = [item for item in same_deal if item.form.upper() == "EFFECT"]
    if effectiveness:
        effect = max(effectiveness, key=lambda item: (item.filed, item.accepted_at))
        result.facts["effectiveness"] = Evidence(f"SEC effectiveness notice filed {effect.filed}", f"SEC submissions records list Form EFFECT for registration {filing.file_number}, accession {effect.accession}, filed {effect.filed}. This is not a trading-start confirmation.", effect.url)
        if form not in FINALS:
            result.stage = "EFFECTIVE"
            result.stage_detail = "SEC effectiveness notice found for this registration; pricing and trading start are unconfirmed."
    if not result.transfer_agent:
        result.reasons.append("A current or appointed Transhare/VStock transfer-agent role was not confirmed.")
    if not result.exchange:
        otc = re.search(r"\bWe\s+(?:intend|plan|will)\b[^.;]{0,350}\b(?:OTCQB|OTCQX|OTC\s+Markets|OTC\s+Pink)\b", cover, re.I)
        if otc:
            result.disposition = "rejected"
            result.reasons.append("Proposed OTC trading is outside the NASDAQ/NYSE IPO scope.")
            _fact(result, "exclusion", "Proposed OTC trading", cover, otc)
            return result
        result.reasons.append("Issuer's own proposed or approved NASDAQ/NYSE listing was not confirmed.")
    if not result.ticker:
        result.warnings.append("Proposed ticker is not explicitly quoted in the listing statement; no symbol is inferred.")
    if result.transfer_agent and result.exchange:
        result.disposition = "eligible"
        result.reasons.append("Explicit fresh IPO, target transfer agent, and major-exchange listing evidence confirmed.")
    return result
