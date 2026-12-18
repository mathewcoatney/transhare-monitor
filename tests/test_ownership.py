"""Synthetic SEC-style ownership documents. No live filings or identifying data."""
import json
import unittest

from ipo_monitor.ownership import parse_purchases


OWNER = """<reportingOwner>
  <reportingOwnerId><rptOwnerCik>7654321</rptOwnerCik><rptOwnerName>PRIVATE</rptOwnerName></reportingOwnerId>
  <reportingOwnerAddress><rptOwnerStreet1>PRIVATE</rptOwnerStreet1></reportingOwnerAddress>
</reportingOwner>"""

ROW = """<nonDerivativeTransaction>
  <securityTitle><value>Common Stock</value></securityTitle>
  <transactionDate><value>2026-11-27</value></transactionDate>
  <transactionCoding>
    <transactionFormType>4</transactionFormType>
    <transactionCode>P</transactionCode>
    <equitySwapInvolved>false</equitySwapInvolved>
  </transactionCoding>
  <transactionAmounts>
    <transactionShares><value>123.25</value></transactionShares>
    <transactionPricePerShare><value>2.5000</value><footnoteId id="F1"/></transactionPricePerShare>
    <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>
  </transactionAmounts>
  <postTransactionAmounts><sharesOwnedFollowingTransaction><value>500</value></sharesOwnedFollowingTransaction></postTransactionAmounts>
  <ownershipNature><directOrIndirectOwnership><value>D</value></directOrIndirectOwnership></ownershipNature>
</nonDerivativeTransaction>"""


def document(rows=ROW, *, owners=OWNER, form="4", extra=""):
    return f"""<ownershipDocument>
      <documentType>{form}</documentType><periodOfReport>2026-11-26</periodOfReport>
      <issuer><issuerCik>0001234567</issuerCik><issuerTradingSymbol>TEST</issuerTradingSymbol></issuer>
      {owners}<nonDerivativeTable>{rows}</nonDerivativeTable>{extra}
      <footnotes><footnote id="F1">PRIVATE</footnote></footnotes>
    </ownershipDocument>""".encode()


def parse(raw):
    return parse_purchases(raw, "1234567", "test")


class OwnershipTests(unittest.TestCase):
    def test_joint_filing_counts_each_table_i_transaction_once_and_no_personal_details(self):
        owners = OWNER + OWNER.replace("7654321", "7654322")
        rows = ROW.replace(">P<", ">S<") + ROW + ROW.replace("123.25", "100").replace("false", "0")
        purchases = parse(document(rows, owners=owners))
        first = {"transaction_date": "2026-11-27", "shares": 123.25, "price": 2.5,
                 "security": "Common Stock", "owner_count": 2, "row": 2}
        self.assertEqual([first, dict(first, shares=100.0, row=3)], purchases)
        self.assertNotIn("PRIVATE", json.dumps(purchases, allow_nan=False))

    def test_title_whitelist_and_decimal_share_price(self):
        for title, expected in [
            ("CLASS A  COMMON STOCK, par value $0.001 per share", "Class A Common Stock"),
            ("Class B Ordinary Shares, US$.01 par value", "Class B Ordinary Shares"),
            ("Common Shares, no par value", "Common Shares"),
        ]:
            with self.subTest(title=title):
                row = ROW.replace("Common Stock", title).replace("2.5000", ".03125")
                result, = parse(document(row))
                self.assertEqual(expected, result["security"])
                self.assertEqual(0.03125, result["price"])

    def test_options_units_preferred_and_ambiguous_titles_are_excluded(self):
        for title in ("Option to purchase common stock", "Common Stock Units", "Common Stock Warrant",
                      "Common Stock (restricted stock units)", "Preferred Stock", "Convertible note",
                      "ADS representing Ordinary Shares", "Common Stock and Warrants", ""):
            with self.subTest(title=title):
                self.assertEqual([], parse(document(ROW.replace("Common Stock", title))))

    def test_holdings_derivatives_and_nested_decoys_never_supply_a_purchase(self):
        derivative = ROW.replace("nonDerivativeTransaction", "derivativeTransaction")
        holding = ROW.replace("nonDerivativeTransaction", "nonDerivativeHolding")
        extra = f"<derivativeTable>{derivative}</derivativeTable><remarks>{ROW}</remarks>"
        self.assertEqual([], parse(document(holding, extra=extra)))

    def test_requires_matching_transaction_fields_on_the_same_row(self):
        for old, new in [
            (">P<", ">A<"), (">P<", ">M<"), (">P<", ">P/K<"), (">A<", ">D<"),
            (">D<", ">I<"), (">4<", ">5<"), ("false", "true"), ("false", "1"),
            ("<equitySwapInvolved>false</equitySwapInvolved>", ""),
            ("<transactionCode>P</transactionCode>", "<transactionCode>P</transactionCode><transactionCode>S</transactionCode>"),
            ("<value>123.25</value>", "<value>123.25</value><value>120</value>"),
            ("<value>2.5000</value>", ""), ("<value>D</value>", "<value>D<bad/></value>"),
        ]:
            with self.subTest(old=old, new=new):
                self.assertEqual([], parse(document(ROW.replace(old, new) + ROW.replace(">P<", ">G<"))))

    def test_positive_finite_decimals_only(self):
        for invalid in ("0", "0.000", "-1", "+1.5", "NaN", "inf", "-Infinity", "1e999",
                        "1,000", "1_000", "0x2", "", "9" * 400, "9007199254740993"):
            for old in ("2.5000", "123.25"):
                with self.subTest(old=old, invalid=invalid):
                    self.assertEqual([], parse(document(ROW.replace(old, invalid))))

    def test_real_iso_calendar_date_is_required(self):
        for invalid in ("", "2026-02-29", "20261127", "2026-W48-5", "2026-11-27T12:00:00"):
            with self.subTest(invalid=invalid):
                self.assertEqual([], parse(document(ROW.replace("2026-11-27", invalid))))

    def test_no_amendments_or_other_forms(self):
        for form in ("4/A", "3", "5", "5/A"):
            self.assertEqual([], parse(document(form=form)))
        self.assertEqual([], parse(document(extra="<dateOfOriginalSubmission>2026-11-29</dateOfOriginalSubmission>")))

    def test_issuer_symbol_and_unique_owner_identity_required(self):
        for cik, ticker in (("7654321", "TEST"), ("0", "TEST"), ("", "TEST"),
                            ("1234567", ""), ("1234567", "TESTW"), ("1234567", "TE")):
            with self.subTest(cik=cik, ticker=ticker), self.assertRaises(ValueError):
                parse_purchases(document(), cik, ticker)
        for raw in (document(owners=""), document(owners=OWNER.replace("7654321", "0")),
                    document(owners=OWNER + OWNER.replace("7654321", "0007654321")),
                    document(extra="<nonDerivativeTable/>"), document(extra="<issuer/>"),
                    document(extra="<documentType>4/A</documentType>")):
            with self.assertRaises(ValueError):
                parse(raw)

    def test_rejects_malformed_html_dtd_entities_and_excessive_xml(self):
        dtd = '<!DOCTYPE ownershipDocument [<!ENTITY t "TEST">]>'
        expanded = dtd + document().decode().replace("TEST", "&t;")
        for raw in (b"", b"<html>access denied</html>", document()[:-10],
                    expanded.encode(), expanded.encode("utf-16"),
                    b'<!DOCTYPE ownershipDocument SYSTEM "https://example.invalid/x">' + document(),
                    document(extra="<n>" * 40 + "</n>" * 40),
                    document(extra="<n/>" * 50_001), document(extra=" " * (2 * 1024 * 1024))):
            with self.assertRaises(ValueError):
                parse(raw)


if __name__ == "__main__":
    unittest.main()
