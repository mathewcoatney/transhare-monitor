import json
import unittest

from ipo_monitor.models import Filing
from ipo_monitor.quiet_card import digest, selected


SESSION = "2026-12-16"
STAMP = "2026-12-17T13:17:00+00:00"
PURCHASE = Filing("0000001234", "0000001234-26-000007", "4", SESSION)


def event(ticker="DEMO", route="matched", rv=42800):
    day = "2026-12-15" if route == "matched" else SESSION
    stats = dict(rv=rv, volume_k=112, dollars=300000, gap_bp=121, change_bp=-200, range_bp=630)
    evidence = dict(ticker=ticker, transaction_date=day, filed=SESSION,
                    price=2.684, shares=2500.5, row=1, url=PURCHASE.index_url,
                    accession=PURCHASE.accession, accepted_at="2026-12-16T21:12:00+00:00")
    filing = (dict(status="matched", evidence=evidence) if route == "matched"
              else dict(status="none", evidence=None))
    return dict(ticker=ticker, exchange="NASDAQ", screenable=True,
                agent="Transhare Corporation", cik=PURCHASE.cik,
                url="https://www.sec.gov/Archives/ipo.htm",
                quiet=dict(route=route, session=day, stats=stats, filing=filing))


def halt(ticker="HELD", reason="volatility pause"):
    return dict(ticker=ticker, screenable=False,
                halts=[dict(date="2026-12-14", code="LUDP", reason=reason)])


class QuietCardTests(unittest.TestCase):
    def test_prior_event_keeps_dates_and_disclosure_precision(self):
        payload = digest([event()], SESSION, STAMP)
        self.assertEqual(payload["allowed_mentions"], {"parse": []})
        embed = payload["embeds"][0]
        field = embed["fields"][0]
        self.assertIn(SESSION, embed["title"])
        self.assertIn("2026-12-15", field["name"])
        for text in ("filed 2026-12-16", PURCHASE.index_url, "2,500.5 shares at $2.684",
                     "4.28× RVOL", "≥112k shares", "$300,000 close × volume",
                     "Gap +1.21%", "Close change -2.00%", "Range 6.30%", "NASDAQ%3ADEMO"):
            self.assertIn(text, field["value"])
        self.assertIn("private", embed["description"])
        self.assertIn("one transaction", embed["description"])
        self.assertIn("today's gap", embed["fields"][-1]["name"])
        self.assertIn("Nasdaq halts", embed["fields"][-1]["value"])

    def test_threshold_and_small_volume_display(self):
        row = event(rv=99999)
        row["quiet"]["stats"]["volume_k"] = 0
        value = digest([row], SESSION, STAMP)["embeds"][0]["fields"][0]["value"]
        self.assertIn("9.9999×", value)
        self.assertIn("<1k shares", value)

    def test_no_route_no_reruns_and_no_halt_coverage(self):
        for row in (dict(screenable=True, status="NEW 3×", rvol=99),
                    dict(event(), screenable=False), dict(event(), halts=halt()["halts"]),
                    event(route="duplicate"), event(route="research"), event(route="late")):
            self.assertIsNone(digest([row], SESSION, STAMP, held=[]))
        self.assertIsNone(digest([event(), halt()], SESSION, ""))

    def test_claim_must_have_coherent_evidence(self):
        for change in (dict(ticker="OTHER"), dict(transaction_date=SESSION),
                       dict(price=0), dict(url="https://www.sec.gov.example.org/")):
            row = event()
            row["quiet"]["filing"]["evidence"].update(change)
            self.assertEqual([], selected([row]))
        for invalid in (dict(status="matched", evidence=None), dict(status="none", evidence=None)):
            row = event()
            row["quiet"]["filing"] = invalid
            self.assertIsNone(digest([row], SESSION, STAMP))

    def test_matched_first_stable_order_watch_has_no_buy_claim(self):
        rows = [event("MAYBE", "watch", 91000), event("ABC"), event("XYZ", rv=72500)]
        self.assertEqual(["ABC", "XYZ", "MAYBE"], [row["ticker"] for row in selected(rows)])
        fields = digest(rows, SESSION, STAMP)["embeds"][0]["fields"]
        self.assertEqual(["ABC", "XYZ", "MAYBE"], [f["name"].split()[0] for f in fields[:3]])
        self.assertIn("Watch only", fields[2]["name"])
        self.assertIn("No qualifying Form 4", fields[2]["value"])
        self.assertNotIn("insider", str(fields[2]).lower())
        self.assertNotIn("Purchase", str(fields[2]))

    def test_halt_only_keeps_notice_date_and_respects_receipts(self):
        embed = digest([halt()], SESSION, STAMP, partial=True)["embeds"][0]
        self.assertIn("0 new", embed["description"])
        self.assertIn("Partial data", embed["description"])
        self.assertIn("LUDP", embed["fields"][0]["value"])
        self.assertIn("2026-12-14", embed["fields"][0]["value"])
        self.assertIsNone(digest([halt()], SESSION, STAMP, held=[]))

    def test_embed_limits_and_complete_links_under_load(self):
        rows = [event(f"A{i}") for i in range(12)]
        for row in rows:
            row["url"] = "https://www.sec.gov/" + "z" * 400
        rows.extend(halt(f"H{i}", "@everyone " + "🚧" * 400) for i in range(7))
        self.assertEqual(8, len(selected(rows)))
        payload = digest(rows, SESSION, STAMP, partial=True)
        self.assertNotIn("@everyone", json.dumps(payload))
        embed = payload["embeds"][0]
        self.assertEqual(8 + 5 + 1, len(embed["fields"]))
        self.assertIn("6 more in report", embed["description"])
        parts = [embed["title"], embed["description"], embed["footer"]["text"]]
        for field in embed["fields"]:
            self.assertLessEqual(len(field["name"]), 256)
            self.assertLessEqual(len(field["value"]), 1024)
            self.assertEqual(field["value"].count("("), field["value"].count(")"))
            parts.extend([field["name"], field["value"]])
        self.assertLessEqual(len("".join(parts).encode("utf-16-le")) // 2, 6000)
