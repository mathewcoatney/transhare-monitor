"""Synthetic prospectuses exercise decisions that would change real alerts."""
from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import date

from ipo_monitor.analysis import analyze_filing, filing_text
from ipo_monitor.models import Filing, IssuerHistory


AS_OF = date(2026, 11, 30)
BASE = """
Harbor Example Holdings Limited
This is the initial public offering of our ordinary shares.
We are offering 2,500,000 ordinary shares.
The initial public offering price per share will be between US$4.00 and US$6.00.
We have applied to list our ordinary shares on the Nasdaq Capital Market
under the symbol “HARB”. Nasdaq has not yet approved our listing application.
There can be no assurance our application will be approved.
The transfer agent and registrar for our ordinary shares is Transhare Corporation.
"""


class AnalysisTests(unittest.TestCase):
    def setUp(self) -> None:
        self.filing = Filing("1234567", "0001234567-26-000010", "F-1/A", "2026-11-29", "harbor.htm", "333-123456", company="Harbor Example Holdings Limited")

    def analyze(self, document: str = BASE, *, filing: Filing | None = None, extra: list[Filing] | None = None, complete: bool = True, tickers: list[str] | None = None):
        selected = filing or self.filing
        history = IssuerHistory(selected.cik, selected.company, [selected] + (extra or []), tickers=tickers or [], complete=complete)
        return analyze_filing(selected, document, history, as_of=AS_OF)

    def historical(self, form: str, filed: str, *, registration: str = "333-123456", accession: str = "0001234567-26-000011") -> Filing:
        return replace(self.filing, accession=accession, form=form, filed=filed, file_number=registration)

    def test_real_ipo_requires_evidence_and_has_truthful_terms(self):
        result = self.analyze()
        self.assertTrue(result.eligible)
        self.assertEqual((result.ticker, result.exchange, result.transfer_agent), ("HARB", "NASDAQ", "Transhare Corporation"))
        self.assertEqual(result.stage, "TERMS FILED")
        self.assertEqual(result.facts["price_range"].value, "$4.00-$6.00 proposed")
        self.assertIn("not public float", result.facts["offered_shares"].value)
        self.assertTrue(all(item.excerpt and item.url == self.filing.url for item in result.facts.values()))

    def test_markup_quotes_nbsp_and_inline_xbrl(self):
        doc = "<html><head><title>Ignore</title></head><body>" + "".join(f"<p>{part}</p>" for part in BASE.splitlines()) + "</body></html>"
        doc = doc.replace("Transhare Corporation", "<span>Transhare</span>&nbsp;Corporation")
        self.assertTrue(self.analyze(doc).eligible)
        self.assertNotIn("Ignore", filing_text(doc))

    def test_hidden_html_cannot_supply_qualifying_facts(self):
        doc = "<html><body><div style='display: none'>" + BASE + "</div><p>Other filing.</p></body></html>"
        self.assertFalse(self.analyze(doc).eligible)
        self.assertEqual(filing_text(doc), "Other filing.")

    def test_assigned_metadata_ticker_does_not_make_issuer_public(self):
        self.assertTrue(self.analyze(tickers=["HARB"]).eligible)

    def test_metadata_ticker_does_not_replace_unverified_offering_symbol(self):
        result = self.analyze(BASE.replace('under the symbol “HARB”', 'under a trading symbol to be determined'), tickers=["WRONG"])
        self.assertTrue(result.eligible)
        self.assertEqual(result.ticker, "")
        self.assertTrue(result.warnings)

    def test_ticker_does_not_extract_is_or_lowercase_words(self):
        result = self.analyze(BASE.replace('under the symbol “HARB”', 'Our trading symbol is not yet determined'))
        self.assertEqual(result.ticker, "")

    def test_spac_unit_symbol_is_preserved(self):
        doc = BASE.replace("ordinary shares", "units").replace("HARB", "HABRU")
        doc += " We are a newly organized blank check company."
        result = self.analyze(doc, tickers=["HABR", "HABRW"])
        self.assertTrue(result.eligible)
        self.assertTrue(result.is_spac)
        self.assertEqual(result.ticker, "HABRU")
        self.assertIn("units", result.facts["offered_shares"].value)

    def test_initial_public_offering_variant(self):
        self.assertTrue(self.analyze(BASE.replace("This is the initial", "This is an initial")).eligible)
        self.assertTrue(self.analyze(BASE.replace("This is the initial public offering of our ordinary shares.", "We are offering our shares in an initial public offering.")).eligible)

    def test_other_company_ipo_does_not_establish_this_issuer_ipo(self):
        doc = BASE.replace("This is the initial public offering of our ordinary shares.", "This is an initial public offering of ordinary shares of Unrelated Business Limited.")
        self.assertFalse(self.analyze(doc).eligible)

    def test_initial_ipo_term_mentioned_in_risk_factors_is_insufficient(self):
        doc = BASE.replace("This is the initial public offering of our ordinary shares.", "Risks associated with an initial public offering can be significant.")
        self.assertEqual(self.analyze(doc).disposition, "review")

    def test_incidental_nasdaq_does_not_pass_listing_filter(self):
        doc = BASE.replace("We have applied to list our ordinary shares on the Nasdaq Capital Market\nunder the symbol “HARB”.", "Nasdaq sets certain standards for listed companies.")
        self.assertFalse(self.analyze(doc).eligible)

    def test_otc_issuer_with_nasdaq_risk_language_is_rejected(self):
        result = self.analyze(BASE + " Our ordinary shares trade on OTCQB. Nasdaq imposes standards we do not meet.")
        self.assertEqual(result.disposition, "rejected")
        self.assertIn("already trading", result.reasons[0])

    def test_already_traded_primary_ipo_text_is_not_enough(self):
        for statement in ["Our ordinary shares are currently listed on Nasdaq.", "Our ordinary shares began trading on November 27.", "We have completed our initial public offering."]:
            with self.subTest(statement=statement):
                self.assertEqual(self.analyze(BASE + statement).disposition, "rejected")

    def test_approved_for_listing_is_not_live_trading(self):
        doc = BASE.replace("We have applied to list our ordinary shares on the Nasdaq Capital Market", "Our ordinary shares have been approved for listing on Nasdaq")
        self.assertTrue(self.analyze(doc).eligible)

    def test_applied_to_have_stock_listed_is_not_already_trading(self):
        doc = BASE.replace("We have applied to list our ordinary shares", "We have applied to have our ordinary shares listed")
        result = self.analyze(doc)
        self.assertTrue(result.eligible)
        self.assertEqual(result.ticker, "HARB")

    def test_conditional_listing_risks_are_not_present_trading(self):
        for prefix in ["If", "Assuming", "Once", "When", "Unless", "Until", "Even if", "After this offering, if"]:
            with self.subTest(prefix=prefix):
                result = self.analyze(BASE + f" {prefix} our ordinary shares are listed on Nasdaq, the price may decline.")
                self.assertTrue(result.eligible)
        result = self.analyze(BASE + " If our ordinary shares are listed on Nasdaq, risks remain. Our ordinary shares currently trade on OTCQB.")
        self.assertEqual(result.disposition, "rejected")

    def test_reserved_symbol_tied_to_own_listing_is_evidence(self):
        doc = BASE.replace("We have applied to list our ordinary shares on the Nasdaq Capital Market\nunder the symbol “HARB”.", "We have reserved the symbol “HARB” for the listing of our ordinary shares on the Nasdaq Capital Market.")
        result = self.analyze(doc)
        self.assertTrue(result.eligible)
        self.assertEqual(result.ticker, "HARB")

    def test_alternative_exchanges_are_not_presented_as_selected(self):
        doc = BASE.replace("We have applied to list", "We will apply to list").replace("Nasdaq Capital Market", 'Nasdaq Stock Market ("Nasdaq")/the New York Stock Exchange ("NYSE")')
        result = self.analyze(doc)
        self.assertTrue(result.eligible)
        self.assertEqual(result.exchange, "NASDAQ / NYSE (not selected)")
        self.assertTrue(any("alternatives" in warning for warning in result.warnings))

    def test_real_cover_qualifiers_parentheticals_and_legal_suffixes(self):
        variants = [
            'This is an initial public offering (the "Offering") of our ordinary shares.',
            'This is a firm commitment initial public offering of shares of common stock of Harbor Example Holdings Limited.',
            'This is a firm commitment underwritten initial public offering by Harbor Example Holdings Limited of 2,500,000 shares of common stock.',
            'This is an initial public offering of 2,500,000 ordinary shares with a par value of $0.000001 per share of Harbor Example Holdings Ltd.',
            'This is an initial public offering on a firm commitment basis of our ordinary shares.',
        ]
        for statement in variants:
            with self.subTest(statement=statement):
                doc = BASE.replace("This is the initial public offering of our ordinary shares.", statement)
                self.assertTrue(self.analyze(doc).eligible)

    def test_exhibit_only_amendment_has_explicit_review_reason(self):
        for statement in [
            'This Amendment No. 2 is being filed solely for the purpose of filing Exhibit 4.4 to the Registration Statement.',
            'This Amendment No. 3 does not contain copies of the prospectus included in the Registration Statement.',
        ]:
            result = self.analyze(statement)
            self.assertEqual(result.disposition, "review")
            self.assertIn("Exhibit-only", result.reasons[0])

    def test_dual_ipo_resale_registration_is_explicit_review(self):
        result = self.analyze('This registration contains disclosure that will be circulated as two separate final prospectuses. ' + BASE)
        self.assertEqual(result.disposition, "review")
        self.assertIn("concurrent resale", result.reasons[0])

    def test_direct_listing_is_not_mistaken_for_ipo(self):
        doc = BASE.replace("This is the initial public offering of our ordinary shares.", 'Unlike an initial public offering, the resale in our direct listing is not underwritten.')
        result = self.analyze(doc)
        self.assertEqual(result.disposition, "rejected")
        self.assertIn("Direct listing", result.reasons[0])

    def test_proposed_otc_market_is_outside_scope(self):
        doc = BASE.replace("We have applied to list our ordinary shares on the Nasdaq Capital Market\nunder the symbol “HARB”.", 'We intend to seek a market maker to file an application for our common stock to be eligible for trading on the OTCQB Venture Market.')
        self.assertEqual(self.analyze(doc).disposition, "rejected")

    def test_transfer_agent_table_row_does_not_need_colon(self):
        doc = BASE.replace("The transfer agent and registrar for our ordinary shares is Transhare Corporation.", "\nTransfer Agent\nTranshare Corporation\nUse of proceeds")
        self.assertTrue(self.analyze(doc).eligible)

    def test_nyse_american_intended_listing(self):
        doc = BASE.replace("We have applied to list", "We intend to apply to list").replace("Nasdaq Capital Market", "NYSE American")
        result = self.analyze(doc)
        self.assertTrue(result.eligible)
        self.assertEqual(result.exchange, "NYSE AMERICAN")

    def test_agent_name_without_role_is_insufficient(self):
        doc = BASE.replace("The transfer agent and registrar for our ordinary shares is Transhare Corporation.", "We discussed Transhare Corporation at a meeting.")
        self.assertFalse(self.analyze(doc).eligible)

    def test_former_and_terminated_agents_do_not_pass(self):
        for statement in ["Our former transfer agent: Transhare Corporation.", "Transhare Corporation is no longer our transfer agent.", "The transfer agent for our shares is not Transhare Corporation.", "Our transfer agent is Transhare Corporation. We replaced Transhare Corporation with Other Agent LLC."]:
            with self.subTest(statement=statement):
                doc = BASE.replace("The transfer agent and registrar for our ordinary shares is Transhare Corporation.", statement)
                self.assertFalse(self.analyze(doc).eligible)

    def test_vstock_role_and_table_label(self):
        for statement in ["VStock Transfer, LLC is our transfer agent and registrar.", "Transfer Agent: VStock Transfer, LLC", "We have appointed VStock Transfer, LLC as our transfer agent."]:
            with self.subTest(statement=statement):
                doc = BASE.replace("The transfer agent and registrar for our ordinary shares is Transhare Corporation.", statement)
                result = self.analyze(doc)
                self.assertTrue(result.eligible)
                self.assertEqual(result.transfer_agent, "VStock Transfer")

    def test_resale_prospectus_cannot_be_marked_ipo(self):
        result = self.analyze(BASE + " This prospectus relates to the resale of our shares by selling shareholders.")
        self.assertEqual(result.disposition, "rejected")

    def test_resale_risk_boilerplate_does_not_reject_ipo(self):
        result = self.analyze(BASE + " Shares eligible for future sale may be sold by shareholders under Rule 144. Resales could depress the market price. The SEC has not approved or disapproved these securities.")
        self.assertTrue(result.eligible)

    def test_shelf_or_secondary_prospectus_rejected(self):
        for statement in ["This prospectus is part of a shelf registration statement.", "This offering is a secondary offering."]:
            self.assertEqual(self.analyze(BASE + statement).disposition, "rejected")

    def test_periodic_history_applies_to_final_prospectuses_too(self):
        for periodic in ["10-K", "10-Q", "20-F", "40-F", "10-K/A"]:
            with self.subTest(periodic=periodic):
                result = self.analyze(filing=replace(self.filing, form="424B4"), extra=[self.historical(periodic, "2026-01-01")])
                self.assertEqual(result.disposition, "rejected")

    def test_incomplete_history_is_review_not_eligible(self):
        self.assertEqual(self.analyze(complete=False).disposition, "review")

    def test_periodic_history_rejects_without_fetching_primary_document(self):
        result = self.analyze("", extra=[self.historical("20-F", "2026-01-01")])
        self.assertEqual(result.disposition, "rejected")
        self.assertIn("periodic-report history", result.reasons[0])

    def test_future_history_is_not_used(self):
        result = self.analyze(extra=[self.historical("10-K", "2027-01-01")])
        self.assertTrue(result.eligible)

    def test_only_current_registration_amendments_count(self):
        extras = [self.historical("F-1/A", "2026-11-20", accession="0001234567-26-000002"), self.historical("F-1/A", "2025-11-20", registration="333-OTHER", accession="0001234567-25-000001")]
        result = self.analyze(extra=extras)
        self.assertEqual(result.amendment_count, 2)
        self.assertNotIn("IMMINENT", result.stage)
        self.assertNotIn("PRICING SOON", result.stage_detail)

    def test_many_amendments_are_not_a_timing_prediction(self):
        extras = [self.historical("F-1/A", "2026-11-20", accession=f"0001234567-26-00000{i}") for i in range(1, 7)]
        doc = BASE.replace("The initial public offering price per share will be between US$4.00 and US$6.00.", "")
        result = self.analyze(doc, extra=extras)
        self.assertEqual(result.stage, "PIPELINE")
        self.assertEqual(result.amendment_count, 7)

    def test_same_registration_effectiveness_is_evidence_backed(self):
        effect = self.historical("EFFECT", "2026-11-30")
        result = self.analyze(extra=[effect])
        self.assertEqual(result.stage, "EFFECTIVE")
        self.assertEqual(result.facts["effectiveness"].url, effect.url)
        self.assertIn("unconfirmed", result.stage_detail)

    def test_other_registration_effectiveness_does_not_leak(self):
        effect = self.historical("EFFECT", "2026-11-30", registration="333-OTHER")
        self.assertEqual(self.analyze(extra=[effect]).stage, "TERMS FILED")

    def test_later_final_or_withdrawal_closes_stale_pipeline(self):
        for form in ["424B4", "424B3", "RW"]:
            with self.subTest(form=form):
                result = self.analyze(extra=[self.historical(form, "2026-11-30")])
                self.assertEqual(result.disposition, "rejected")
                self.assertIn("Superseded", result.reasons[0])

    def test_same_day_final_supersedes_preliminary_when_time_unknown(self):
        self.assertEqual(self.analyze(extra=[self.historical("424B4", self.filing.filed)]).disposition, "rejected")

    def test_other_registration_terminal_filing_does_not_close_new_ipo(self):
        for form in ["424B4", "424B3", "RW"]:
            with self.subTest(form=form):
                self.assertTrue(self.analyze(extra=[self.historical(form, "2026-11-30", registration="333-OTHER")]).eligible)
                self.assertTrue(self.analyze(extra=[self.historical(form, "2025-11-30", registration="333-OTHER")]).eligible)

    def test_final_is_recent_but_does_not_claim_live(self):
        selected = replace(self.filing, form="424B4")
        result = self.analyze(filing=selected)
        self.assertTrue(result.eligible)
        self.assertEqual(result.stage, "FINAL PROSPECTUS")
        self.assertIn("unconfirmed", result.stage_detail)
        self.assertNotIn("LIVE", result.stage)

    def test_stale_final_is_suppressed(self):
        selected = replace(self.filing, form="424B4", filed="2026-11-25")
        self.assertEqual(self.analyze(filing=selected).disposition, "rejected")
        self.assertTrue(self.analyze(filing=replace(selected, filed="2026-11-26")).eligible)
        self.assertTrue(self.analyze(filing=replace(selected, filed="2026-11-27")).eligible)

    def test_offer_price_requires_exact_non_assumed_statement(self):
        doc = BASE.replace("The initial public offering price per share will be between US$4.00 and US$6.00.", "The initial public offering price is $5.25 per share.")
        final = self.analyze(doc, filing=replace(self.filing, form="424B4"))
        self.assertEqual(final.facts["offer_price"].value, "$5.25 stated IPO price")
        result = self.analyze(doc.replace("The initial", "Assuming the initial"))
        self.assertNotIn("offer_price", result.facts)

    def test_final_common_stock_price_and_hypothetical_amount(self):
        base = BASE.replace("The initial public offering price per share will be between US$4.00 and US$6.00.",
                            "The initial public offering price of our common stock is $6.00 per share.")
        final = replace(self.filing, form="424B4")
        self.assertEqual("$6.00 stated IPO price", self.analyze(base, filing=final).facts["offer_price"].value)
        example = base.replace("The initial", "The assumed initial")
        self.assertNotIn("offer_price", self.analyze(example, filing=final).facts)

    def test_risk_keywords_do_not_create_flags(self):
        doc = BASE + " We review the business. We do not use a variable interest entity. We are a Cayman Islands holding company. Underwriters may receive warrants as compensation."
        result = self.analyze(doc)
        self.assertEqual(result.flags, [])
        self.assertEqual(result.facts["domicile"].value, "Cayman Islands")
        self.assertNotIn("operations", result.facts)

    def test_positive_vie_and_offered_warrants_are_supported(self):
        doc = BASE + " We conduct our business through a variable interest entity. We are offering ordinary shares and pre-funded warrants."
        result = self.analyze(doc)
        self.assertIn("VIE structure explicitly disclosed", result.flags)
        self.assertIn("Pre-funded warrants in offering", result.flags)

    def test_research_roles_have_exact_evidence(self):
        doc = BASE + """
        We expect to enter into an underwriting agreement with Harbor Securities, LLC, as representative of the underwriters.
        Our current auditor is Example Assurance PAC.
        Our U.S. counsel is Example Law LLP.
        We are a Cayman Islands holding company. We conduct our operations in Hong Kong.
        """
        result = self.analyze(doc)
        self.assertEqual(result.facts["underwriter"].value, "Harbor Securities, LLC")
        self.assertEqual(result.facts["auditor"].value, "Example Assurance PAC")
        self.assertEqual(result.facts["counsel"].value, "Example Law LLP")
        self.assertEqual(result.facts["domicile"].value, "Cayman Islands")
        self.assertEqual(result.facts["operations"].value, "Hong Kong")

    def test_us_counsel_does_not_cross_sentence_into_singapore_role(self):
        doc = BASE + " We are represented by Example US Law Group, P.C. with respect to certain legal matters as to U.S. federal securities. Certain legal matters as to Singapore law will be passed upon for us by Singapore Example LLP."
        result = self.analyze(doc)
        self.assertEqual(result.facts["counsel"].value, "Example US Law Group, P.C.")
        self.assertNotIn("Singapore Example LLP", result.facts["counsel"].value)

    def test_unknown_us_counsel_cannot_be_filled_from_next_foreign_clause(self):
        doc = BASE + " Certain legal matters as to U.S. federal securities are described elsewhere. Certain legal matters as to Singapore law will be passed upon for us by Singapore Example LLP."
        self.assertNotIn("counsel", self.analyze(doc).facts)

    def test_issuer_counsel_is_distinct_from_underwriter_and_local_counsel(self):
        doc = BASE + " We are being represented by Issuer Example LLP with respect to certain legal matters of U.S. federal securities laws. The representative of the underwriters is being represented by Underwriter Example Law, P.C. with respect to certain legal matters as to U.S. federal securities. Certain legal matters as to Singapore law will be passed upon for us by Singapore Example LLP."
        self.assertEqual(self.analyze(doc).facts["counsel"].value, "Issuer Example LLP")

    def test_no_known_provider_names_are_inferred_from_mentions(self):
        result = self.analyze(BASE + " Examples in industry literature include Aegis, EF Hutton and Marcum Asia.")
        self.assertNotIn("underwriter", result.facts)
        self.assertNotIn("auditor", result.facts)

    def test_missing_file_number_does_not_invent_effectiveness(self):
        result = self.analyze(filing=replace(self.filing, file_number=""), extra=[self.historical("EFFECT", "2026-11-30", registration="")])
        self.assertTrue(result.eligible)
        self.assertEqual(result.amendment_count, 0)
        self.assertNotIn("effectiveness", result.facts)
        self.assertTrue(result.warnings)

    def test_unsupported_form_and_invalid_date_do_not_alert(self):
        self.assertEqual(self.analyze(filing=replace(self.filing, form="S-3")).disposition, "rejected")
        self.assertFalse(self.analyze(filing=replace(self.filing, filed="invalid")).eligible)
        self.assertFalse(self.analyze(filing=replace(self.filing, filed="2027-01-01")).eligible)


if __name__ == "__main__":
    unittest.main()
