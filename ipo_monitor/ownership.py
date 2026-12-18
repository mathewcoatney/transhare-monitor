"""Conservative screen of public EDGAR Form 4 XML, using Table I only.

SEC code P covers open-market and private purchases. The code alone also
covers derivatives. See https://www.sec.gov/edgar/searchedgar/ownershipformcodes.html
and https://www.sec.gov/files/form4.pdf (Table I and instruction 8).
"""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from xml.etree import ElementTree as ET


class _OwnershipTree(ET.TreeBuilder):
    """Reject DTDs before entity expansion, including in multibyte XML."""

    def __init__(self):
        super().__init__()
        self.depth = self.nodes = 0

    def doctype(self, name, pubid, system):
        raise ValueError("Ownership XML must not contain a DTD.")

    def start(self, tag, attrs):
        self.depth += 1
        self.nodes += 1
        if self.depth > 32 or self.nodes > 50_000:
            raise ValueError("Ownership XML exceeds structural limits.")
        return super().start(tag, attrs)

    def end(self, tag):
        self.depth -= 1
        return super().end(tag)


def _field(node: ET.Element, path: str) -> str:
    """Require a single unambiguous child at every step of a scalar path."""
    for tag in path.split("/"):
        children = node.findall(tag)
        if len(children) != 1:
            return ""
        node = children[0]
    return (node.text or "").strip() if len(node) == 0 else ""


def _cik(text: str) -> str:
    if not re.fullmatch(r"[0-9]{1,10}", text) or not int(text):
        raise ValueError("Missing or invalid ownership CIK.")
    return text.zfill(10)


def _positive(text: str) -> float | None:
    # Bounded decimal syntax rules out nonfinite values, exponents and separators.
    if len(text) > 32 or not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)", text):
        return None
    value = float(text)
    if value > 0 and Decimal(str(value)) == Decimal(text):
        return value
    return None


# Only recognizable stock titles and par-value suffixes. A substring match
# would also admit options on common stock, convertible notes and bundled units.
_PAR = r"(?:US)?\$\s*(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"
_SECURITY = re.compile(
    r"(?P<title>(?:Class [A-Z0-9](?:-[0-9])? )?(?:Common Stock|Common Shares?|Ordinary Shares?))"
    rf"(?:,? (?:no par value|(?:par value (?:of )?{_PAR}|{_PAR} par value)(?: per share)?))?",
    re.IGNORECASE | re.ASCII,
)


def parse_purchases(raw: bytes, issuer_cik: str, ticker: str) -> list[dict]:
    """Return one record per qualifying transaction in original filing order.

    A joint filing reports each transaction once. owner_count describes the
    filing and does not identify which owner bought. row counts Table I
    transactions from 1. The caller checks dates against the filing and window.
    Unverifiable documents raise ValueError. An empty result establishes only
    that no row met this screen, never the absence of purchases or insider activity.
    """
    if not isinstance(raw, bytes) or not 0 < len(raw) <= 2 * 1024 * 1024:
        raise ValueError("Empty or oversized ownership XML.")
    try:
        root = ET.fromstring(raw, parser=ET.XMLParser(target=_OwnershipTree()))
    except (ET.ParseError, LookupError, UnicodeError) as exc:
        raise ValueError("Invalid ownership XML.") from exc
    form = _field(root, "documentType")
    if root.tag != "ownershipDocument" or not form:
        raise ValueError("Expected an SEC ownership document.")
    if form != "4" or root.find("dateOfOriginalSubmission") is not None:
        return []
    symbol = _field(root, "issuer/issuerTradingSymbol")
    if (_cik(_field(root, "issuer/issuerCik")) != _cik(str(issuer_cik))
            or not re.fullmatch(r"[A-Za-z][A-Za-z0-9./-]{0,9}", symbol)
            or not isinstance(ticker, str) or not ticker.isascii()
            or symbol.upper() != ticker.upper()):
        raise ValueError("Form 4 issuer or ticker could not be matched.")
    owners = [_cik(_field(owner, "reportingOwnerId/rptOwnerCik"))
              for owner in root.findall("reportingOwner")]
    if not owners or len(owners) != len(set(owners)):
        raise ValueError("Missing or duplicate Form 4 reporting owner.")
    if len(root.findall("nonDerivativeTable")) > 1:
        raise ValueError("Ambiguous Form 4 Table I.")

    purchases = []
    rows = root.findall("nonDerivativeTable/nonDerivativeTransaction")
    for number, row in enumerate(rows, 1):
        if (_field(row, "transactionCoding/transactionFormType") != "4"
                or _field(row, "transactionCoding/transactionCode") != "P"
                or _field(row, "transactionCoding/equitySwapInvolved") not in {"0", "false"}
                or _field(row, "transactionAmounts/transactionAcquiredDisposedCode/value") != "A"
                or _field(row, "ownershipNature/directOrIndirectOwnership/value") != "D"):
            continue
        title = " ".join(_field(row, "securityTitle/value").split())
        security = _SECURITY.fullmatch(title) if len(title) <= 150 else None
        shares = _positive(_field(row, "transactionAmounts/transactionShares/value"))
        price = _positive(_field(row, "transactionAmounts/transactionPricePerShare/value"))
        if not security or shares is None or price is None:
            continue
        when = _field(row, "transactionDate/value")
        try:
            if date.fromisoformat(when).isoformat() != when:
                continue
        except ValueError:
            continue
        purchases.append({"transaction_date": when, "shares": shares, "price": price,
                          "security": security["title"].title(), "owner_count": len(owners),
                          "row": number})
    return purchases
