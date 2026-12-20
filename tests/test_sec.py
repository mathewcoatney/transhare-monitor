import json
import unittest
from datetime import date
from urllib.parse import parse_qs, urlparse

from ipo_monitor.models import Filing, IssuerHistory
from ipo_monitor.sec import SecClient, SecError, _SecRedirect, valid_document


def hit(i=1):
    accession = f"0001234567-26-{i:06d}"
    return {"_id": accession + ":ex4.htm", "_source": {
        "ciks": ["0001234567"], "adsh": accession, "file_date": "2026-11-30",
        "form": "F-1/A", "file_type": "EX-4", "file_num": ["333-123456"],
        "display_names": ["Example Holdings (CIK 0001234567)"],
    }}


def page(hits, total=None, **extra):
    return {"hits": {"total": {"value": len(hits) if total is None else total, "relation": "eq"}, "hits": hits}, **extra}


def response(data, status=200, headers=None):
    return status, headers or {}, json.dumps(data).encode()


def client(fetch):
    return SecClient("TestMonitor tests@example.com", fetch=fetch, sleep=lambda _: None, clock=lambda: 1000)


def columns(form="F-1/A", document="prospectus.htm", accession="0001234567-26-000001"):
    return {"accessionNumber": [accession], "form": [form], "filingDate": ["2026-11-30"],
            "primaryDocument": [document], "fileNumber": ["333-123456"]}


class SecTests(unittest.TestCase):
    def test_paginates_by_actual_returned_document_count(self):
        calls = []
        def fetch(url, *_):
            params = parse_qs(urlparse(url).query)
            offset = int(params["from"][0])
            calls.append((params["q"][0], offset))
            if params["q"] in (['"VStock"'], ['"V Stock"']):
                return response(page([]))
            return response(page([hit(i) for i in range(offset + 1, min(offset + 100, 134) + 1)], 134))
        found = client(fetch).search(date(2026, 11, 23), date(2026, 11, 30), forms={"F-1/A"})
        self.assertEqual(134, len(found))
        self.assertEqual([('"Transhare"', 0), ('"Transhare"', 100), ('"VStock"', 0), ('"V Stock"', 0)], calls)
        self.assertEqual("", found[0].primary_document, "Search exhibits must not become primary documents")

    def test_same_accession_from_multiple_agents_is_deduplicated(self):
        found = client(lambda *_: response(page([hit()]))).search(date(2026, 11, 30), date(2026, 11, 30), forms={"F-1/A"})
        self.assertEqual(1, len(found))

    def test_repeated_or_missing_page_does_not_claim_complete(self):
        for second in (page([hit()], 2), page([], 2)):
            replies = iter([response(page([hit()], 2)), response(second)])
            with self.assertRaises(SecError):
                client(lambda *_: next(replies)).search(date(2026, 11, 30), date(2026, 11, 30))

    def test_http_and_schema_failures_are_not_empty_successes(self):
        for result in (response({}, 403), response({}), response(page([], timed_out=True)),
                       response(page([], _shards={"failed": 1})), response(page([None]))):
            with self.assertRaises(SecError):
                client(lambda *_, r=result: r).search(date(2026, 11, 30), date(2026, 11, 30))

    def test_invalid_http_200_retries_same_offset_before_advancing(self):
        calls = []
        results = iter([page([hit(1)], 2), {"error":"temporarily unavailable"},
                        page([], timed_out=True), page([hit(2)], 2)])
        def get(url, *_):
            calls.append(parse_qs(urlparse(url).query)["from"][0])
            return response(next(results))
        s = client(get)
        matches = s._search_window("VStock", date(2024,12,21), date(2026,12,20))
        self.assertEqual([hit(1),hit(2)], matches)
        self.assertEqual(["0","1","1","1"], calls)

    def test_transient_non_json_success_does_not_lose_the_page(self):
        replies = iter([(200, {}, b"<html>temporary failure</html>"), response(page([hit(1)]))])
        s = client(lambda *_: next(replies))
        self.assertEqual([hit(1)], s._search_window("VStock", date(2026,11,30), date(2026,11,30)))
        self.assertEqual(2,s.requests)

    def test_split_recovery_must_cover_every_issuer_and_both_dates(self):
        ciks = ["0001234567","0007654321"]
        other = hit(2)
        other["_source"]["ciks"] = ciks[1:]
        for args, second in [({"ciks":ciks}, other), ({}, hit(2))]:
            first = hit(1)
            first["_source"]["file_date"] = "2026-11-29"
            responses = iter([{}, {}, {}, page([first]), page([second])])
            calls = []
            def get(url, *_):
                calls.append(parse_qs(urlparse(url).query))
                return response(next(responses))
            result = client(get).listing_hits(date(2026,11,29), date(2026,11,30), name="VStock", **args)
            self.assertEqual(2, len(result))
            if args:
                self.assertEqual([[x] for x in ciks], [c["ciks"] for c in calls[-2:]])
            else:
                self.assertEqual(["2026-11-29","2026-11-30"], [c["enddt"][0] for c in calls[-2:]])
        responses = iter([{}, {}, {}, page([first]), {}, {}, {}])
        s = client(lambda *_: response(next(responses)))
        with self.assertRaises(SecError):
            s.listing_hits(date(2026,11,29),date(2026,11,30),name="VStock",ciks=ciks)
        self.assertEqual([],s.coverage)

    def test_recovery_does_not_split_on_an_access_notice(self):
        s = client(lambda *_: response({"message":"Too many requests"}))
        with self.assertRaisesRegex(SecError, "access limit"):
            s.listing_hits(date(2026,12,1),date(2026,12,20),name="VStock")
        self.assertEqual(1, s.requests)

    def test_persistent_bad_search_must_not_record_coverage(self):
        s = client(lambda *_: response({"error":"unavailable", **page([])}))
        with self.assertRaisesRegex(SecError, "No coverage recorded"):
            s.listing_hits(date(2026,12,20), date(2026,12,20), name="Transhare")
        self.assertEqual(3, s.requests)
        self.assertEqual([], s.coverage)
        denied = client(lambda *_: response({}, 403))
        with self.assertRaisesRegex(SecError, "403"):
            denied.listing_hits(date(2026,12,1), date(2026,12,20), name="VStock")
        self.assertEqual(1, denied.requests)

    def test_retry_after_is_respected(self):
        waits = []
        results = iter([response({}, 429, {"Retry-After": "4.5"}), response({"ok": True})])
        sec = SecClient("Test x@example.com", fetch=lambda *_: next(results), sleep=waits.append, clock=lambda: 1000)
        self.assertTrue(sec.json("https://data.sec.gov/a.json")["ok"])
        self.assertIn(4.5, waits)

    def test_long_retry_after_stops_instead_of_hammering(self):
        with self.assertRaises(SecError):
            client(lambda *_: response({}, 429, {"Retry-After": "120"})).json("https://data.sec.gov/a.json")

    def test_archived_history_is_loaded_and_cached(self):
        calls = []
        recent = {"cik": 1234567, "name": "Example", "tickers": ["EXAM"], "exchanges": [None],
                  "filings": {"recent": columns(), "files": [{"name": "CIK0001234567-submissions-001.json"}]}}
        def fetch(url, *_):
            calls.append(url)
            if "-submissions-" in url:
                return response(columns("10-K", accession="0001234567-25-000001"))
            return response(recent)
        sec = client(fetch)
        history = sec.history("1234567")
        self.assertTrue(history.complete)
        self.assertEqual({"10-K", "F-1/A"}, {f.form for f in history.filings})
        self.assertIs(history, sec.history("0001234567"))
        self.assertEqual(2, len(calls))
        canonical = sec.resolve(SecClient._from_hit(hit()), history)
        self.assertEqual("prospectus.htm", canonical.primary_document)

    def test_incomplete_or_cross_issuer_archive_is_rejected(self):
        for archives in ([{"name": "CIK0007654321-submissions-001.json"}], [None]):
            data = {"cik": 1234567, "name": "Example", "filings": {"recent": columns(), "files": archives}}
            with self.assertRaises(SecError):
                client(lambda *_: response(data)).history("1234567")

    def test_history_columns_must_align(self):
        data = columns()
        data["filingDate"] = []
        with self.assertRaises(SecError):
            SecClient._rows("0001234567", "Example", data)

    def test_exact_primary_form_is_isolated_from_exhibits(self):
        filing = Filing("0001234567", "0001234567-26-000001", "F-1/A", "2026-11-30")
        sgml = "<DOCUMENT><TYPE>EX-4\n<TEXT>Exhibit transfer agent terms</TEXT></DOCUMENT>" \
               "<DOCUMENT><TYPE>F-1/A\n<TEXT>Only this primary prospectus</TEXT></DOCUMENT>"
        def fetch(url, *_):
            return 200, {}, ("<html>Index unavailable</html>" if url.endswith("-index.htm") else sgml).encode()
        self.assertEqual("Only this primary prospectus", client(fetch).document(filing))

    def test_ipo_resolution_repairs_fee_pointer_with_same_form_and_accession(self):
        f = Filing("0001234567", "0001234567-26-000001", "F-1/A", "2026-11-30", "ex107.htm")
        history = IssuerHistory(f.cik, "Example", [f])
        base = urlparse(f.directory_url).path
        def row(url):
            return f'<tr><td>1</td><td>Form</td><td><a href="{url}">F</a></td><td>F-1/A</td></tr>'
        def resolve(index):
            sec = client(lambda *_: (200, {}, index.encode()))
            return sec.resolve(f, history).primary_document
        self.assertEqual("real.htm", resolve(row(f"/ix?doc={base}/real.htm")))
        for incorrect in [row(f"{base}/../bad.htm"), row("https://example.org/a.htm"),
                          row(f"{base}1/other.htm"), row(f"{base}/a.htm")+row(f"{base}/b.htm"),
                          row(f"{base}/ex107.htm")]:
            with self.assertRaises(SecError):
                resolve(incorrect)

    def test_index_requires_exact_form_column(self):
        filing = Filing("0001234567", "0001234567-26-000001", "F-1/A", "2026-11-30")
        base = urlparse(filing.directory_url).path
        index = f'<table><tr><td>1</td><td>F-1/A exhibit</td><td><a href="{base}/bad.htm">bad.htm</a></td><td>EX-10</td></tr>' \
                f'<tr><td>2</td><td>Prospectus</td><td><a href="{base}/good.htm">good.htm</a></td><td>F-1/A</td></tr></table>'
        seen = []
        def fetch(url, *_):
            seen.append(url)
            return 200, {}, (index if url.endswith("index.htm") else "primary").encode()
        self.assertEqual("primary", client(fetch).document(filing))
        self.assertTrue(seen[-1].endswith("good.htm"))

    def test_untrusted_urls_and_paths_are_rejected(self):
        for document in ("../foo.htm", "/foo.htm", "https://other.example/a", "foo.htm?secret=1"):
            self.assertFalse(valid_document(document))
        with self.assertRaises(SecError):
            client(lambda *_: self.fail("must not fetch")).text("https://example.com/filing.htm")
        with self.assertRaises(SecError):
            _SecRedirect().redirect_request(None, None, 302, "", {}, "https://example.com")


if __name__ == "__main__":
    unittest.main()
