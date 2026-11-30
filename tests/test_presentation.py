import json
import unittest
from datetime import date

from ipo_monitor.models import Assessment, Evidence, Filing
from ipo_monitor.presentation import export_watchlist, render_alert, render_report


def candidate(**changes):
    filing = Filing("0001234567", "0001234567-26-000001", "F-1/A", "2026-11-25", "ipo.htm", "333-123456")
    values = dict(filing=filing, company="Example Holdings Ltd", disposition="eligible", ticker="EXMU", exchange="NASDAQ", transfer_agent="Transhare Corporation", stage="TERMS FILED", stage_detail="Proposed terms disclosed; launch date unconfirmed.", amendment_count=2, facts={
        "ipo": Evidence("Initial public offering", "This is an initial public offering of our ordinary shares.", filing.url),
        "price_range": Evidence("$4.00–$5.00", "We expect a price between $4.00 and $5.00 per share.", filing.url),
        "offered_shares": Evidence("2,000,000 ordinary shares", "We are offering 2,000,000 ordinary shares.", filing.url),
    })
    values.update(changes)
    return Assessment(**values)


class PresentationTests(unittest.TestCase):
    def test_card_contains_actionable_facts_without_predicting_launch(self):
        payload = render_alert(candidate(), as_of=date(2026, 11, 30))
        self.assertEqual(payload["allowed_mentions"], {"parse": []})
        self.assertEqual(payload["username"], "Transhare • IPO Intelligence")
        embed = payload["embeds"][0]
        fields = {f["name"]: f["value"] for f in embed["fields"]}
        self.assertIn("5 days old", fields["Filing"])
        self.assertIn("2 amendments in this registration", fields["Filing"])
        self.assertIn("not a verified tradable float", fields["Offering terms"])
        self.assertIn("IPO date unconfirmed", fields["What still needs confirmation"])
        self.assertIn("symbol=NASDAQ%3AEXMU", fields["Research links"])
        self.assertNotIn("PRICING SOON", str(payload))

    def test_age_is_reproducible_and_not_invented_without_as_of(self):
        fields = {f["name"]: f["value"] for f in render_alert(candidate())["embeds"][0]["fields"]}
        self.assertIn("Nov 25, 2026", fields["Filing"])
        self.assertNotIn("days old", fields["Filing"])

    def test_final_prospectus_does_not_claim_live_trading(self):
        payload = render_alert(candidate(stage="FINAL PROSPECTUS"))
        fields = {f["name"]: f["value"] for f in payload["embeds"][0]["fields"]}
        self.assertIn("not independently verified", fields["What still needs confirmation"])
        self.assertNotIn("LIVE", payload["embeds"][0]["description"])

    def test_source_text_cannot_create_mentions_or_markdown_links(self):
        a = candidate(company="@everyone **GREAT** [click](https://evil.example) <@123>")
        a.facts["ipo"] = Evidence("IPO", "@here [evil](https://evil.example)", "https://evil.example")
        payload = render_alert(a)
        text = str(payload)
        self.assertNotIn("@everyone", text)
        self.assertNotIn("@here", text)
        self.assertIn("\\\\[click\\\\]", text)
        evidence_field = next(f for f in payload["embeds"][0]["fields"] if f["name"] == "Filing evidence")
        self.assertIn(f"[Read source]({a.filing.url})", evidence_field["value"])
        self.assertNotIn("[Read source](https://evil.example)", evidence_field["value"])

    def test_adversarial_long_values_stay_within_discord_limits(self):
        a = candidate(company="Long *Issuer* @everyone " * 1000)
        for key in ("offer_price", "price_range", "offered_shares", "gross_proceeds", "underwriter", "auditor", "counsel", "domicile", "operations", "ipo"):
            a.facts[key] = Evidence("Long value *x* " * 1000, "Long quoted excerpt " * 1000, a.filing.url)
        a.flags = ["Long flag " * 1000] * 10
        a.warnings = ["Long warning " * 1000] * 10
        embed = render_alert(a)["embeds"][0]
        total = len(embed["title"]) + len(embed["description"]) + len(embed["footer"]["text"])
        for f in embed["fields"]:
            self.assertLessEqual(len(f["value"]), 1024)
            self.assertLessEqual(len(f["name"]), 256)
            total += len(f["value"]) + len(f["name"])
        self.assertLessEqual(total, 6000)
        self.assertLessEqual(len(embed["title"]), 256)
        self.assertLessEqual(len(embed["fields"]), 25)

    def test_watchlist_qualifies_normalizes_and_deduplicates(self):
        data = [candidate(), candidate(), candidate(ticker="FUND.U", exchange="NYSE"), candidate(ticker="ALPHA", exchange="NYSE American"), candidate(ticker="IS"), candidate(ticker="SUSP", disposition="review"), candidate(ticker="OTCX", exchange="OTCQB"), candidate(ticker="EVIL?redirect=bad"), candidate(ticker="REJT", disposition="rejected")]
        self.assertEqual(export_watchlist(data), "AMEX:ALPHA\nNASDAQ:EXMU\nNYSE:FUND.U\n")

    def test_report_preserves_rejections_reviews_and_evidence(self):
        good = candidate()
        rejected = candidate(company="Resale Ltd", disposition="rejected", reasons=["Resale-only prospectus", "Already-public issuer"])
        review = candidate(company="Uncertain Inc", disposition="review", reasons=["Transfer-agent role unconfirmed"])
        report = render_report([good, rejected, review], {"scan_status": "complete", "webhook_url": "NEVER_SHOW_THIS"})
        self.assertIn("Resale-only prospectus; Already-public issuer", report)
        self.assertIn("Transfer-agent role unconfirmed", report)
        self.assertIn(good.filing.url, report)
        self.assertIn(good.facts["ipo"].excerpt, report)
        self.assertNotIn("NEVER_SHOW_THIS", report)

    def test_unselected_exchange_is_not_invented_for_watchlist(self):
        item = candidate(ticker="SOUD", exchange="NASDAQ / NYSE (not selected)")
        self.assertEqual("", export_watchlist([item]))
        self.assertIn("not selected", json.dumps(render_alert(item)))


if __name__ == "__main__":
    unittest.main()
