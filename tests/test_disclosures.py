import json
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from http.client import IncompleteRead
from unittest.mock import Mock

from ipo_monitor.disclosures import search, validate_result
from ipo_monitor.models import Filing, IssuerHistory
from ipo_monitor.sec import SecClient, SecError
from test_ownership import ROW, document


CIK = "0001234567"
SESSION = "2026-11-27"
NOW = datetime.fromisoformat("2026-12-01T02:00:00+00:00")
FORM = Filing(CIK, "0007654321-26-000001", "4", "2026-11-30",
              "xslF345X05/ownership.xml", accepted_at="2026-12-01T01:30:00.000Z")
AMENDMENT = replace(FORM, accession="0007654321-26-000002", form="4/A",
                    accepted_at="2026-11-30T20:50:00-05:00")
DIRECTORY = "https://www.sec.gov/Archives/edgar/data/1234567/000765432126000001/"


def client(*filings, raw=None):
    sec = Mock()
    sec.history.return_value = IssuerHistory(CIK, "Example", list(filings), ["TEST", "TESTW"])
    sec.public_bytes.return_value = document() if raw is None else raw
    return sec


def lookup(sec, session=SESSION, cutoff=NOW):
    return search(sec, CIK, "TEST", session, cutoff)


class Disclosures(unittest.TestCase):
    def test_sec_client_reuses_full_history_including_archive_and_raw_primary_document(self):
        base = "https://data.sec.gov/submissions/CIK" + CIK
        name = f"CIK{CIK}-submissions-001.json"
        archive = {"accessionNumber": [FORM.accession], "form": ["4"], "filingDate": [FORM.filed],
                   "primaryDocument": [FORM.primary_document], "acceptanceDateTime": [FORM.accepted_at]}
        metadata = {"cik": int(CIK), "name": "Example", "tickers": ["TEST"],
                    "filings": {"recent": {k: [] for k in archive}, "files": [{"name": name}]}}
        replies = {base + ".json": json.dumps(metadata).encode(),
                   base + "-submissions-001.json": json.dumps(archive).encode(),
                   DIRECTORY + "ownership.xml": document()}

        def fetch(url, *_):
            return 200, {}, replies.pop(url)

        sec = SecClient("Monitor tests@example.com", fetch=fetch, sleep=lambda _: None)
        self.assertEqual("matched", lookup(sec)["status"])
        self.assertEqual("none", lookup(sec, session="2026-11-30")["status"])
        self.assertEqual({}, replies)
        self.assertEqual(3, sec.requests)

    def test_only_original_xml_and_one_exact_date_row_in_handoff(self):
        other = ROW.replace(SESSION, "2026-11-25")
        sec = client(FORM, raw=document(other + ROW + ROW))
        result = lookup(sec)
        sec.history.assert_called_once_with(CIK)
        sec.public_bytes.assert_called_once_with(DIRECTORY + "ownership.xml")
        self.assertEqual(result, {"status": "matched", "evidence": {
            "accession": FORM.accession, "accepted_at": FORM.accepted_at, "filed": FORM.filed,
            "url": DIRECTORY + FORM.accession + "-index.htm", "ticker": "TEST",
            "transaction_date": SESSION, "shares": 123.25, "price": 2.5, "row": 2}})
        validate_result(json.loads(json.dumps(result)), CIK, SESSION, NOW, "TEST")
        self.assertNotIn("PRIVATE", repr(vars(sec.history.return_value)))
        self.assertEqual("none", lookup(sec, session="2026-11-30")["status"])
        self.assertEqual(1, lookup(sec, session="2026-11-25")["evidence"]["row"])
        self.assertEqual(1, sec.public_bytes.call_count)

    def test_irrelevant_and_future_forms_are_never_read(self):
        sec = client(replace(FORM, form="5"), replace(FORM, form="3"),
                     replace(FORM, filed="2026-11-25", accepted_at=""),
                     replace(FORM, filed="2026-12-01", accepted_at=""), AMENDMENT, FORM)
        at = datetime.fromisoformat(FORM.accepted_at)
        self.assertEqual("none", lookup(sec, cutoff=at - timedelta(microseconds=1))["status"])
        sec.public_bytes.assert_not_called()
        self.assertEqual("matched", lookup(sec, cutoff=at)["status"])
        self.assertEqual({"status": "amendment", "evidence": None}, lookup(sec))
        self.assertEqual(1, sec.public_bytes.call_count)

    def test_amendment_withholds_prior_examples_without_fetching_them(self):
        for stamp in (FORM.accepted_at, AMENDMENT.accepted_at):
            sec = client(FORM, replace(AMENDMENT, accepted_at=stamp))
            self.assertEqual("amendment", lookup(sec)["status"])
            sec.public_bytes.assert_not_called()
        newer = replace(FORM, accession="0007654321-26-000003", primary_document="f4.xml",
                        accepted_at="2026-12-01T01:59:00Z")
        sec = client(newer, FORM, AMENDMENT)
        self.assertEqual(newer.accession, lookup(sec)["evidence"]["accession"])
        sec.public_bytes.assert_called_once_with(newer.directory_url + "/f4.xml")

    def test_earliest_accepted_match_is_stable_and_stops_document_reads(self):
        later = replace(FORM, accession="0007654321-26-000004", accepted_at=NOW.isoformat())
        for forms in ((later, FORM), (FORM, later)):
            sec = client(*forms)
            self.assertEqual(FORM.accession, lookup(sec)["evidence"]["accession"])
            sec.public_bytes.assert_called_once_with(DIRECTORY + "ownership.xml")

    def test_incomplete_or_mismatched_metadata_and_invalid_paths_fail_closed(self):
        for edits in ({"complete": False}, {"cik": "1234568"}, {"tickers": ["TESTW"]}):
            sec = client(FORM)
            sec.history.return_value = replace(sec.history.return_value, **edits)
            self.assertEqual("unavailable", lookup(sec)["status"])
            sec.public_bytes.assert_not_called()
        for edits in ({"cik": "456"}, {"accession": "../a"}, {"accepted_at": ""},
                      {"accepted_at": "2026-11-30T18:20:00"}, {"accepted_at": "2026-11-26T12:00:00Z"},
                      *({"primary_document": p} for p in (
                          "", "form.htm", "/f4.xml", "../f.xml", "xslF345X05/../a.xml",
                          "https://example.org/x.xml", "x.xml?x=1", "xslF345Xab/f4.xml"))):
            with self.subTest(edits=edits):
                sec = client(replace(FORM, **edits))
                self.assertEqual("unavailable", lookup(sec)["status"])
                sec.public_bytes.assert_not_called()

    def test_xml_identity_required_even_if_submissions_has_no_ticker(self):
        for raw, status in ((document(), "matched"), (document().replace(b"TEST", b"TESTW"), "unavailable"),
                            (document().replace(b"0001234567", b"7654321"), "unavailable"),
                            (document(ROW.replace(">P<", ">S<")), "none"), (b"bad XML", "unavailable")):
            sec = client(FORM, raw=raw)
            sec.history.return_value.tickers = []
            self.assertEqual(status, lookup(sec)["status"])

    def test_errors_are_unavailable_and_never_retried_in_same_history(self):
        for error in (SecError("PRIVATE"), OSError(), IncompleteRead(b"partial")):
            sec = client(FORM)
            sec.history.side_effect = error
            self.assertEqual({"status": "unavailable", "evidence": None}, lookup(sec))
            sec.history.side_effect = None
            sec.public_bytes.side_effect = error
            for _ in range(2):
                self.assertEqual({"status": "unavailable", "evidence": None}, lookup(sec))
            self.assertEqual(1, sec.public_bytes.call_count)

    def test_handoff_rejects_unknown_fields_bad_types_dates_and_cross_issuer_citations(self):
        valid = lookup(client(FORM))
        item = valid["evidence"]
        for invalid in (None, {}, dict(valid, extra="PRIVATE"), dict(valid, status="none"),
                        dict(valid, evidence=None), {"status": "unknown", "evidence": None}):
            with self.subTest(result=invalid), self.assertRaises(ValueError):
                validate_result(invalid, CIK, SESSION, NOW, "TEST")
        for edits in (dict(owner="PRIVATE"), dict(url=FORM.url), dict(row=0), dict(row=True),
                      dict(shares=float("inf")), dict(price=float("nan")), dict(price=-1), dict(shares=True),
                      dict(ticker="TESTW"), dict(accession="invalid"), dict(transaction_date="2026-11-25"),
                      dict(filed="2026-11-26"), dict(accepted_at="2026-11-30T21:01:00-05:00"),
                      dict(accepted_at="2026-11-30T19:00:00"), dict(accepted_at="0001-01-01T00:00:00Z"),
                      dict(filed=None)):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                validate_result(dict(valid, evidence=dict(item, **edits)), CIK, SESSION, NOW, "TEST")
        for cik, session, cutoff, ticker in (("7654321", SESSION, NOW, "TEST"),
                                             (CIK, SESSION, NOW, "TESTW"),
                                             (CIK, "2026-12-01", NOW, "TEST"),
                                             (CIK, SESSION, NOW.replace(tzinfo=None), "TEST")):
            with self.assertRaises(ValueError):
                validate_result(valid, cik, session, cutoff, ticker)
        for status in ("none", "amendment", "unavailable"):
            validate_result({"status": status, "evidence": None}, CIK, SESSION, NOW, "TEST")
