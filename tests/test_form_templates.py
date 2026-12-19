"""Work-authorization and sponsorship wordings that used to wait for the user although the stored facts decide them (2026-12-18).
Profiles are fictional: a Nigerian-resident candidate authorised only in Nigeria."""
import unittest

from tests.test_form_coverage import make_profile
from tests.test_form_truth import NO, TruthBase


class AuthorizationWordingTests(TruthBase):
    def setUp(self):
        self.p = make_profile("NG")

    def test_authorised_to_be_employed_in_a_named_country(self):
        self.check(self.p, "Are you authorized to be employed in the US?", "No")
        self.check(self.p, "Are you authorized to be employed in Nigeria?", "Yes")

    def test_have_authorization_to_work_in_a_named_country(self):
        self.check(self.p, "Do you currently have authorization to work in Canada?", "No")
        self.check(self.p, "Do you currenlty have authorization to work in Canada?", "No")
        self.check(self.p, "Do you have the legal authorization to work in Nigeria?", "Yes")

    def test_home_location_wordings(self):
        self.check(self.p, "Are you legally authorized to work in the location you currently reside?", "Yes")
        self.check(self.p, "Are you legally authorized to work in the place where you live?", "Yes")

    def test_be_employed_where_the_candidate_lives(self):
        label = "Are you authorized to be employed in the location you currently reside?"
        self.check(self.p, label, "Yes", country="United States")
        self.assertIsNone(self.bound(self.p, label, country="United States"))

    def test_an_unanswered_home_wording_waits_instead_of_skipping_the_job(self):
        for label in ("Are you authorized to be employed in the place you live in for this role?",
                      "Are you authorized to work in the location you currently reside for any employer and any hours?",
                      "Are you authorized to work in the city you live in on a permanent basis?"):
            self.check(self.p, label, NO, country="United States")
            self.assertIsNone(self.bound(self.p, label, country="United States"), label)
        # somewhere the candidate does not live yet is still the country of the job
        self.assertEqual(self.bound(self.p, "Are you authorized to work in the location you want to reside?", country="United States"), "SKIPPED_WORK_AUTH_REQUIRED")

    def test_a_required_marker_is_not_the_verb_require(self):
        # "(required)" once read as "do you require ...", which answered Yes to having a visa and turned the skip decision round
        for label in ("Do you have a visa for the US (required)?", "Do you have a work visa for Canada [required]?", "Do you have a work visa for Canada - required",
                      "Do you have a work visa for Canada? *"):
            self.check(self.p, label, NO)
        self.check(self.p, "Do you have authorization to work in Nigeria (required)?", "Yes")
        self.assertIsNone(self.bound(self.p, "Do you have authorization to work in Nigeria (required)?", country="United States"))
        self.check(self.p, "Do you have authorization to work in Canada (required)?", "No")
        self.assertEqual(self.bound(self.p, "Do you have authorization to work in Canada (required)?"), "SKIPPED_WORK_AUTH_REQUIRED")
        # the verb itself still counts
        self.check(self.p, "Will you require sponsorship in Canada (required)?", "Yes")
        self.check(self.p, "Do you require a visa for the US?", "Yes")
        self.check(self.p, "Is sponsorship required?", NO, country="Canada")

    def test_still_waiting(self):
        for label in ("Are you authorized to work in the US or Canada?",  # two countries
                      "Are you not authorized to be employed in the US?",  # negation
                      "Are you authorized to be employed by any employer in the US?",
                      "Do you have authorization to work in the EU?"):  # a bloc
            self.check(self.p, label, NO)


class SponsorshipWordingTests(TruthBase):
    def setUp(self):
        self.p = make_profile("NG")  # facts: authorised only in Nigeria, complete list

    def test_now_or_in_the_future_tail(self):
        self.check(self.p, "Will you need visa sponsorship now or in the future?", "Yes", country="United States")
        self.check(self.p, "Will you require sponsorship, either now or in the future?", "Yes", country="Canada")
        self.check(self.p, "Will you require visa sponsorship for employment authorization in the US, either now or in the futur", "Yes")
        self.check(self.p, "Will you require sponsorship for employment authorization in Nigeria, now or in the future?", "No")

    def test_tail_does_not_override_the_job_country(self):
        self.check(self.p, "Will you need visa sponsorship now or in the future?", "No", country="Nigeria")

    def test_the_answer_decides_the_skip_whatever_the_category(self):
        # "employment authorization" puts these in the work_authorization category; they are still sponsorship questions, so Yes (not No) is the
        # answer that ties the job to a country the candidate cannot work in
        us = "Will you require visa sponsorship for employment authorization in the US, either now or in the future?"
        self.check(self.p, us, "Yes")
        self.assertEqual(self.bound(self.p, us), "SKIPPED_WORK_AUTH_REQUIRED")
        self.assertEqual(self.bound(self.p, us[:100]), "SKIPPED_WORK_AUTH_REQUIRED")  # as some form readers cut it
        home = "Will you require visa sponsorship for employment authorization in Nigeria, either now or in the future?"
        self.check(self.p, home, "No")
        for country in (None, "Nigeria", "United States"):
            self.assertIsNone(self.bound(self.p, home, **({"country": country} if country else {})), country)
        self.assertEqual(self.bound(self.p, "Will you require sponsorship, either now or in the future?", country="Canada"), "SKIPPED_WORK_AUTH_REQUIRED")
        self.assertIsNone(self.bound(self.p, "Will you require sponsorship, either now or in the future?", country="Nigeria"))
        self.p["work_preferences"]["apply_if_sponsorship_needed"] = True  # the user applies anyway: answered truthfully, never skipped
        self.assertIsNone(self.bound(self.p, us))

    def test_still_waiting(self):
        for label in ("Will you need visa sponsorship now or in the future for your spouse?",
                      "Will you require sponsorship now or in the future (US roles only)?",  # a qualifier the template cannot read
                      "Will you need visa sponsorship now or in the future in Europe?"):  # a bloc
            self.check(self.p, label, NO, country="United States")


if __name__ == "__main__":
    unittest.main()


class RemoteSponsorshipWordingTests(TruthBase):
    """A remote role with no country is answered for the candidate's home country (policy 2026-12-18): no sponsorship needed there."""

    def setUp(self):
        self.p = make_profile("NG")

    def test_remote_wordings_answer_no(self):
        for label in ("Will you now or in the future require sponsorship for a visa to remain in your current location?",
                      "Will you now or in the future require visa sponsorship to obtain or extend work authorization?",
                      "If hired, will you require immigration sponsorship?"):
            for country in ("Remote", None):
                self.check(self.p, label, "No", **({"country": country} if country else {}))

    def test_a_named_country_still_decides(self):
        self.check(self.p, "Will you need sponsorship to work in the U.S. now or anytime in the future?", "Yes", country="Remote")
        self.check(self.p, "If hired, will you require immigration sponsorship?", "Yes", country="United States")

    def test_a_region_or_qualifier_still_waits(self):
        self.check(self.p, "If hired, will you require immigration sponsorship?", NO, country="Europe")
        self.check(self.p, "Will you now or in the future require sponsorship (US roles only)?", NO, country="Remote")
