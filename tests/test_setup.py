"""setup questions / answer / decline / status / scaffold and config migrate."""
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from tests.helpers import FIXTURE_CONFIG, SCRIPTS  # noqa: F401  (helpers puts scripts/ on sys.path)

from jobsearch_lib import cli, setupq  # noqa: E402

CASES = {
    "US": {"name": "Maria Garcia", "city": "Austin", "country": "United States", "tz": "America/Chicago", "phone": "+1 (512) 555-0134", "iso": "US", "region": "americas"},
    "DE": {"name": "Anna Schmidt", "city": "Berlin", "country": "Germany", "tz": "Europe/Berlin", "phone": "+49 151 2345678", "iso": "DE", "region": "europe"},
    "IN": {"name": "Priya Nair", "city": "Bengaluru", "country": "India", "tz": "Asia/Kolkata", "phone": "+91 98450 12345", "iso": "IN", "region": "asia", "offset": 5.5, "label": "UTC+5:30"},
    "BR": {"name": "Joao Silva", "city": "Sao Paulo", "country": "Brazil", "tz": "America/Sao_Paulo", "phone": "+55 11 91234-5678", "iso": "BR", "region": "americas"},
    "JP": {"name": "Haruto", "city": "Osaka", "country": "Japan", "tz": "Asia/Tokyo", "phone": None, "iso": "JP", "region": "asia", "offset": 9, "label": "UTC+9"},
    "NG": {"name": "Ada Okafor", "city": "Lagos", "country": "Nigeria", "tz": "Africa/Lagos", "phone": "+234 701 234 5678", "iso": "NG", "region": "africa"},
}


class Ws(object):
    def __init__(self):
        self.root = tempfile.mkdtemp(prefix="jobsearch-setup-")
        self.ws = os.path.join(self.root, "workspace")
        os.makedirs(os.path.join(self.ws, "cvs"))
        with open(os.path.join(self.ws, "cvs", "cv.pdf"), "wb") as fh:
            fh.write(b"%PDF-1.4\n")
        self.cfg = os.path.join(self.ws, "job-search-config")
        self.profile = os.path.join(self.cfg, "candidate-profile.json")
        self.code = None

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def run(self, *argv, **kw):
        args = ["--workspace", self.ws] + [str(a) for a in argv]
        if "json" in kw:
            args += ["--json", json.dumps(kw["json"])]
        out = io.StringIO()
        self.code = cli.main(args, stdout=out)
        text = out.getvalue()
        assert text.count("\n") == 1, text
        return json.loads(text)

    def load(self):
        with open(self.profile, encoding="utf-8") as fh:
            return json.load(fh)

    def save(self, obj):
        os.makedirs(self.cfg, exist_ok=True)
        with open(self.profile, "w", encoding="utf-8") as fh:
            json.dump(obj, fh)


def scaffold_input(c, answers=None):
    ident = {"full_name": c["name"], "email": "person@mail.test"}
    if c["phone"]:
        ident["phone"] = c["phone"]
    d = {"identity": ident, "location": {"city": c["city"], "country": c["country"]}, "timezone": c["tz"], "years_experience": 5,
         "cvs": {"main": {"file": "cv.pdf", "title": "Software Engineer", "keywords": ["Python", "Go", "SQL"]}},
         "experience": [{"name": "Acme GmbH", "kind": "employment", "cvs": ["main"], "title": "Engineer", "start": "2020-01", "end": "present",
                         "technologies": ["Python"]}],
         "education": [{"qualification": "BSc", "institution": "State University", "year": 2018}], "certifications": [],
         "answers": {"pay_floor": {"amount": 3000, "currency": "usd", "period": "month"}}}
    if answers:
        d["answers"].update(answers)
    return d


class ScaffoldTests(unittest.TestCase):
    def setUp(self):
        self.w = Ws()
        self.addCleanup(self.w.cleanup)

    def test_six_countries_validate_without_errors(self):
        for code, c in CASES.items():
            w = Ws()
            self.addCleanup(w.cleanup)
            r = w.run("setup", "scaffold", json=scaffold_input(c))
            self.assertEqual(w.code, 0, (code, r))
            self.assertTrue(r["validation"]["ok"], (code, r["validation"]))
            self.assertEqual(r["validation"]["errors"], [], code)
            prof = w.load()
            self.assertEqual((prof["location"]["country_iso2"], prof["location"]["region"]), (c["iso"], c["region"]), code)
            self.assertEqual(prof["location"]["display"], "%s, %s" % (c["city"], c["country"]))
            if setupq.standard_offset_hours(c["tz"]) is not None and "offset" in c:
                self.assertEqual((prof["timezone"]["utc_offset_hours"], prof["timezone"]["label"]), (c["offset"], c["label"]), code)
            self.assertEqual(prof["minimum_compensation"], {"amount": 3000, "currency": "USD", "period": "month", "basis": "gross"})
            self.assertNotIn("unknown_patterns", prof)
            self.assertNotIn("known_answers", prof)
            with open(os.path.join(w.cfg, "cv-selection.json"), encoding="utf-8") as fh:
                sel = json.load(fh)
            self.assertEqual(sel["tie_breaker"], "main")
            self.assertIn("main", sel["cvs"])
            self.assertEqual(w.run("config", "validate")["errors"], [])

    def test_single_name_and_no_phone_are_not_invented(self):
        r = self.w.run("setup", "scaffold", json=scaffold_input(CASES["JP"]))
        prof = self.w.load()
        self.assertEqual((prof["identity"]["first_name"], prof["identity"]["full_name"]), ("Haruto", "Haruto"))
        self.assertNotIn("last_name", prof["identity"])
        self.assertNotIn("phone", prof["identity"])
        self.assertNotIn("links", {k for k, v in prof.items() if v == {}} - {"links"})
        self.assertTrue(any("identity.phone" in x for x in r["validation"]["warnings"]), r["validation"])
        self.assertEqual(prof["links"], {})

    def test_phone_split(self):
        self.assertEqual(setupq.split_phone("+1 (512) 555-0134"), ("+1 (512) 555-0134", "+1", "(512) 555-0134"))
        self.assertEqual(setupq.split_phone("+4915123456789")[1:], ("+49", "15123456789"))
        self.assertEqual(setupq.split_phone("0044 7700 900123")[1:], ("+44", "7700 900123"))
        self.assertEqual(setupq.split_phone("+234 701 234 5678")[1:], ("+234", "701 234 5678"))
        with self.assertRaises(setupq.AnswerError):
            setupq.split_phone("0151 2345678")

    def test_refuses_to_overwrite_unless_forced(self):
        self.w.run("setup", "scaffold", json=scaffold_input(CASES["DE"]))
        before = self.w.load()
        r = self.w.run("setup", "scaffold", json=scaffold_input(CASES["US"]))
        self.assertEqual(self.w.code, 2, r)
        self.assertIn("--force", r["error"])
        self.assertEqual(self.w.load(), before)
        r = self.w.run("setup", "scaffold", "--force", json=scaffold_input(CASES["US"]))
        self.assertEqual(self.w.code, 0, r)
        self.assertEqual(self.w.load()["location"]["country_iso2"], "US")
        self.assertEqual(len(r["backups"]), 2)
        self.w.run("setup", "answer", json={"answers": {"over_18": True}})  # a later answer must not replace the old profile's backup
        with open(r["backups"][0], encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["location"]["country_iso2"], "DE")

    def test_missing_required_is_reported_not_invented(self):
        d = scaffold_input(CASES["DE"])
        d.pop("timezone")
        d["answers"] = {}
        r = self.w.run("setup", "scaffold", json=d)
        self.assertFalse(r["status"]["ready"])
        self.assertEqual(sorted(r["status"]["missing_required"]), ["pay_floor", "timezone"])
        self.assertNotIn("timezone", self.w.load())
        self.assertFalse(r["validation"]["ok"])

    def test_bad_values_are_reported_per_id(self):
        d = scaffold_input(CASES["DE"], {"over_18": "perhaps"})
        r = self.w.run("setup", "scaffold", json=d)
        self.assertEqual(self.w.code, 1)
        self.assertIn("over_18", r["errors"])
        self.assertTrue(r["validation"]["ok"], r["validation"])

    def test_scaffold_needs_cvs(self):
        d = scaffold_input(CASES["DE"])
        d.pop("cvs")
        r = self.w.run("setup", "scaffold", json=d)
        self.assertEqual(self.w.code, 2, r)


class AnswerTests(unittest.TestCase):
    def setUp(self):
        self.w = Ws()
        self.addCleanup(self.w.cleanup)
        self.w.run("setup", "scaffold", json=scaffold_input(CASES["DE"]))

    def answer(self, answers):
        return self.w.run("setup", "answer", json={"answers": answers})

    def test_normalises_and_persists(self):
        prof = self.w.load()
        prof["zz_custom"] = {"keep": ["me"]}
        prof["facts"] = {"mystery": 1}
        self.w.save(prof)
        r = self.answer({"over_18": "yes", "criminal_record": "No", "work_auth_countries": ["Germany", "fr", "USA"], "work_auth_complete": False,
                         "expected_pay": "6,000 eur / month", "current_pay": {"amount": 70000, "currency": "eur", "period": "year"},
                         "employment_types": ["Permanent", "part time"], "languages": ["German: native", {"name": "english", "level": "Fluent", "cefr": "c1"}],
                         "home_country": "France", "notice_period": "1 month", "locality": {"scope": "countries", "countries": ["Germany", "Austria"]},
                         "experience_topics": ["startup", "fintech"], "date_of_birth": "1990-05-17", "honorific": "dr"})
        self.assertEqual(self.w.code, 0, r)
        self.assertEqual(r["errors"], {})
        p = self.w.load()
        self.assertEqual(p["zz_custom"], {"keep": ["me"]})
        self.assertEqual(p["facts"]["mystery"], 1)
        f = p["facts"]
        self.assertIs(f["over_18"], True)
        self.assertIs(f["criminal_record"], False)
        self.assertEqual(f["work_authorization"], {"countries": ["DE", "FR", "US"], "complete": False})
        self.assertEqual(f["expected_compensation"], {"amount": 6000, "currency": "EUR", "period": "month"})
        self.assertEqual(f["current_compensation"], {"amount": 70000, "currency": "EUR", "period": "year"})
        self.assertEqual(f["employment_types_ok"], ["permanent", "part_time"])
        self.assertEqual(f["languages"], [{"name": "German", "level": "native"}, {"name": "English", "level": "fluent", "cefr": "C1"}])
        self.assertEqual(f["experience_topics"], {"startup": True, "fintech": True})
        self.assertEqual(f["date_of_birth"], "1990-05-17")
        self.assertEqual(p["identity"]["honorific"], "Dr")
        self.assertEqual((p["location"]["country"], p["location"]["country_iso2"], p["location"]["region"], p["location"]["display"]),
                         ("France", "FR", "europe", "Berlin, France"))
        self.assertEqual(p["locality"], {"scope": "countries", "regions": [], "countries": ["DE", "AT"], "include_home_country": True})
        self.assertEqual(p["setup"]["answered_at"]["over_18"], __import__("datetime").date.today().isoformat())
        self.assertTrue(self.w.run("config", "validate")["ok"])

    def test_money_merges_without_dropping_siblings(self):
        self.answer({"expected_pay": {"amount": 5000, "currency": "EUR", "period": "month"}})
        p = self.w.load()
        p["facts"]["expected_compensation"]["by_employment_type"] = {"contract": {"amount": 50, "currency": "EUR", "period": "hour"}}
        self.w.save(p)
        self.answer({"expected_pay": {"amount": 5500, "currency": "EUR", "period": "month"}, "apply_if_unstated": True})
        p = self.w.load()
        self.assertEqual(p["facts"]["expected_compensation"]["amount"], 5500)
        self.assertIn("by_employment_type", p["facts"]["expected_compensation"])
        self.assertIs(p["minimum_compensation"]["apply_if_unstated"], True)
        self.assertEqual(p["minimum_compensation"]["amount"], 3000)

    def test_errors_per_id_and_valid_ones_still_stored(self):
        r = self.answer({"over_18": "yes", "work_auth_countries": ["Germany", "Atlantis"], "bogus_id": 1, "notice_period": 5, "sponsorship_ok": "maybe",
                         "expected_pay": {"amount": -1, "currency": "EUR", "period": "month"}, "languages": [{"name": "French", "level": "godlike"}],
                         "experience_topics": ["astronomy"], "pay_floor": {"amount": 1, "currency": "EUR", "period": "month", "basis": "net"},
                         "date_of_birth": "2999-01-01", "email": "not-an-email", "phone": "0151 123456", "home_country": "Atlantis"})
        self.assertEqual(self.w.code, 1)
        self.assertFalse(r["ok"])
        self.assertEqual(r["stored"], ["over_18"])
        self.assertEqual(sorted(r["errors"]), sorted(["work_auth_countries", "bogus_id", "notice_period", "sponsorship_ok", "expected_pay", "languages",
                                                      "experience_topics", "pay_floor", "date_of_birth", "email", "phone", "home_country"]))
        self.assertIn("Atlantis", r["errors"]["work_auth_countries"])
        self.assertEqual(r["errors"]["bogus_id"], "unknown question id")
        p = self.w.load()
        self.assertIs(p["facts"]["over_18"], True)
        self.assertNotIn("work_authorization", p.get("facts", {}))
        self.assertEqual(p["minimum_compensation"]["amount"], 3000)
        self.assertEqual(p["location"]["country_iso2"], "DE")

    def test_wrong_types(self):
        r = self.answer({"over_18": 5, "years_experience": "many", "target_roles": 7, "nationality": "", "work_auth_complete": [True],
                         "languages": "French", "locality": {"scope": "moon"}, "referees": [{"name": "A", "shoe": "9"}],
                         "self_identification": {"mood": "good"}, "timezone": "Mars/Olympus"})
        self.assertEqual(r["stored"], [])
        self.assertEqual(len(r["errors"]), 10, r["errors"])

    def test_answer_needs_a_profile_and_payload(self):
        w = Ws()
        self.addCleanup(w.cleanup)
        r = w.run("setup", "answer", json={"answers": {"over_18": True}})
        self.assertEqual(w.code, 2, r)
        r = self.w.run("setup", "answer", json={"nothing": 1})
        self.assertEqual(self.w.code, 2, r)

    def test_works_on_a_partial_profile(self):
        w = Ws()
        self.addCleanup(w.cleanup)
        w.save({"version": 1, "identity": {"email": "x@mail.test"}, "extra": {"a": 1}})
        q = w.run("setup", "questions")
        self.assertFalse(q["profile_exists"] is False)
        self.assertIn("pay_floor", [x["id"] for x in q["questions"]])
        self.assertEqual(q["counts"]["required"], 5)
        r = w.run("setup", "answer", json={"answers": {"pay_floor": "3000 USD per month", "home_country": "Brazil"}})
        self.assertEqual(r["stored"], ["pay_floor", "home_country"])
        p = w.load()
        self.assertEqual(p["extra"], {"a": 1})
        self.assertEqual(p["location"]["display"], "Brazil")
        self.assertEqual(p["identity"]["email"], "x@mail.test")

    def test_atomic_write_keeps_original_when_replace_fails(self):
        with open(self.w.profile, "rb") as fh:
            before = fh.read()
        with mock.patch("jobsearch_lib.setupq.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                setupq.answer(self.w.ws, {"over_18": True})
        self.assertEqual(open(self.w.profile, "rb").read(), before)
        self.assertEqual([f for f in os.listdir(self.w.cfg) if f.startswith(".tmp-")], [])

    def test_european_thousands_are_not_decimals(self):
        for text, want in (("65.000 EUR per year", 65000), ("65,000 EUR/year", 65000), ("65 000 EUR a year", 65000), ("65k EUR per year", 65000),
                           ("4.500 EUR per month", 4500), ("4500,50 EUR per month", 4500.5), ("25.50 EUR per hour", 25.5)):
            self.answer({"expected_pay": text})
            self.assertEqual(self.w.load()["facts"]["expected_compensation"]["amount"], want, text)
        for text in ("65 USD per year", "4.5 EUR per month"):
            self.assertIn("too small", self.answer({"expected_pay": text})["errors"]["expected_pay"])

    def test_a_later_list_answer_adds_and_reopens_the_complete_flag(self):
        self.answer({"languages": [{"name": "English", "level": "native", "cefr": "C2"}, {"name": "Spanish", "level": "fluent"}], "languages_complete": True})
        self.answer({"languages": [{"name": "english", "level": "native"}]})  # nothing new: the flag stays
        self.assertTrue(self.w.load()["facts"]["languages_complete"])
        self.assertEqual(self.w.load()["facts"]["languages"][0]["cefr"], "C2")
        self.answer({"languages": ["French: basic"]})
        facts = self.w.load()["facts"]
        self.assertEqual([x["name"].lower() for x in facts["languages"]], ["english", "spanish", "french"])
        self.assertNotIn("languages_complete", facts)
        self.answer({"languages": {"replace": ["English: native"]}, "languages_complete": True})
        facts = self.w.load()["facts"]
        self.assertEqual([x["name"] for x in facts["languages"]], ["English"])
        self.assertTrue(facts["languages_complete"])
        self.answer({"work_auth_countries": ["DE"], "work_auth_complete": True, "work_auth_sponsorship_later": False})
        self.assertIs(self.w.load()["facts"]["work_authorization"]["sponsorship_later"], False)
        self.answer({"work_auth_countries": ["FR"]})
        auth = self.w.load()["facts"]["work_authorization"]
        self.assertIn("FR", auth["countries"])
        self.assertIn("DE", auth["countries"])
        self.assertNotIn("complete", auth)
        self.assertNotIn("sponsorship_later", auth)

    def test_single_bak_utf8_and_indent(self):
        self.answer({"nationality": "Française"})
        self.answer({"over_18": True})
        self.assertEqual(sorted(f for f in os.listdir(self.w.cfg)), ["candidate-profile.json", "candidate-profile.json.bak", "cv-selection.json"])
        raw = open(self.w.profile, encoding="utf-8").read()
        self.assertIn("Française", raw)
        self.assertIn('\n  "version": 1', raw)
        self.assertNotIn("over_18", open(self.w.profile + ".bak", encoding="utf-8").read())

    def test_decline_status_and_questions(self):
        q = self.w.run("setup", "questions")
        ids = [x["id"] for x in q["questions"]]
        self.assertIn("expected_pay", ids)
        self.assertNotIn("honorific", ids)  # optional tier only with --tier optional / --all
        self.assertTrue(all(x["tier"] in ("required", "important") for x in q["questions"]))
        self.assertLessEqual(len(q["next_batch"]), 4)
        r = self.w.run("setup", "decline", "--id", "expected_pay", "--id", "referees")
        self.assertEqual(r["declined"], ["expected_pay", "referees"])
        self.assertNotIn("expected_pay", [x["id"] for x in self.w.run("setup", "questions")["questions"]])
        st = self.w.run("setup", "status")
        self.assertEqual(st["declined"], ["expected_pay", "referees"])
        self.assertNotIn("expected_pay", st["unanswered_important"])
        self.assertTrue(st["ready"])
        row = [x for x in self.w.run("setup", "questions", "--all")["questions"] if x["id"] == "expected_pay"][0]
        self.assertEqual(row["state"], "declined")
        opt = self.w.run("setup", "questions", "--tier", "optional")["questions"]
        self.assertTrue(opt and all(x["tier"] == "optional" for x in opt))
        # answering a declined question clears the decline
        self.answer({"expected_pay": "6000 EUR per month"})
        self.assertNotIn("expected_pay", self.w.load()["setup"]["declined"])
        row = [x for x in self.w.run("setup", "questions", "--all")["questions"] if x["id"] == "expected_pay"][0]
        self.assertEqual((row["state"], row["current"]["amount"]), ("answered", 6000))
        # required and unknown ids cannot be declined; an answered one is left alone
        r = self.w.run("setup", "decline", "--id", "pay_floor", "--id", "nope", "--id", "over_18")
        self.assertEqual(self.w.code, 1)
        self.assertEqual(sorted(r["errors"]), ["nope", "pay_floor"])

    def test_status_ready_flag_and_counts(self):
        st = self.w.run("setup", "status")
        self.assertEqual(set(st), {"ok", "ready", "profile_exists", "missing_required", "unanswered_important", "unanswered_optional", "declined", "answered"})
        p = self.w.load()
        del p["minimum_compensation"]
        self.w.save(p)
        st = self.w.run("setup", "status")
        self.assertFalse(st["ready"])
        self.assertEqual(st["missing_required"], ["pay_floor"])
        empty = Ws()
        self.addCleanup(empty.cleanup)
        st = empty.run("setup", "status")
        self.assertEqual((st["ready"], st["profile_exists"]), (False, False))

    def test_nysc_only_for_nigeria(self):
        de_ids = [x["id"] for x in self.w.run("setup", "questions", "--all")["questions"]]
        self.assertNotIn("nysc_status", de_ids)
        self.assertNotIn("nimc_slip", de_ids)
        r = self.answer({"nysc_status": "completed"})
        self.assertIn("nysc_status", r["errors"])
        ng = Ws()
        self.addCleanup(ng.cleanup)
        ng.run("setup", "scaffold", json=scaffold_input(CASES["NG"]))
        self.assertIn("nysc_status", [x["id"] for x in ng.run("setup", "questions")["questions"]])
        r = ng.run("setup", "answer", json={"answers": {"nysc_status": "Completed", "nimc_slip": "yes"}})
        self.assertEqual(r["stored"], ["nysc_status", "nimc_slip"])
        self.assertEqual(ng.load()["facts"]["local_eligibility"], {"nysc_status": "completed", "nimc_slip": True})
        self.assertTrue(ng.run("config", "validate")["ok"])

    def test_preflight_reports_setup_gaps(self):
        r = self.w.run("preflight", "--mode", "run")
        gaps = r["setup_gaps"]
        self.assertEqual(gaps["required"], [])
        self.assertIn("expected_pay", gaps["important"])
        self.assertEqual(gaps["count"], len(gaps["important"]))
        empty = Ws()
        self.addCleanup(empty.cleanup)
        r = empty.run("preflight", "--mode", "run")
        self.assertIn("setup_gaps", r)

    def test_registry_questions_are_well_formed(self):
        groups, qs = setupq.load_questions()
        gids = {g["id"] for g in groups}
        seen = set()
        for q in qs:
            self.assertNotIn(q["id"], seen)
            seen.add(q["id"])
            self.assertIn(q["group"], gids)
            self.assertIn(q["tier"], setupq.TIERS)
            self.assertIn(q["source"], ("cv_or_user", "user"))
            self.assertIsInstance(q["legal"], bool)
            self.assertTrue(q["question"].strip() and q["why"].strip())
            if q["type"] in ("choice", "multi"):
                self.assertTrue(q["options"])
        self.assertTrue(all(q["tier"] != "required" for q in qs if q.get("applies_when")))


class MigrateTests(unittest.TestCase):
    def setUp(self):
        self.w = Ws()
        self.addCleanup(self.w.cleanup)
        shutil.copytree(FIXTURE_CONFIG, self.w.cfg)

    def test_dry_run_changes_nothing(self):
        before = open(self.w.profile, "rb").read()
        r = self.w.run("config", "migrate", "--dry-run")
        self.assertTrue(r["dry_run"] and r["changed"])
        self.assertEqual(open(self.w.profile, "rb").read(), before)
        self.assertFalse(os.path.exists(self.w.profile + ".bak"))

    def test_keeps_the_users_own_entries(self):
        old = self.w.load()
        r = self.w.run("config", "migrate")
        new = self.w.load()
        self.assertIn("years_experience_technology", r["kept"]["unknown_patterns"])  # differs from the shipped one
        self.assertIn("residence_outside_nigeria", [e["category"] for e in new["unknown_patterns"]])
        self.assertEqual([e for e in old["known_answers"] if e["key"] not in ("how_did_you_hear", "resume_cv")], new["known_answers"])
        self.assertNotIn("current_role", [e["category"] for e in new["unknown_patterns"]])
        self.assertNotIn("how_did_you_hear", [e["key"] for e in new["known_answers"]])
        self.assertNotIn("form_matching_note", new)
        for k in old:
            if k not in ("unknown_patterns", "known_answers", "form_matching_note"):
                self.assertEqual(old[k], new[k], k)
        with open(r["backup"], encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), old)
        again = self.w.run("config", "migrate")
        self.assertFalse(again["changed"])

    def test_custom_pattern_with_a_shipped_category_name_is_kept(self):
        p = self.w.load()
        p["unknown_patterns"].append({"category": "visa_sponsorship", "legal": True, "patterns": ["my own visa wording"]})
        self.w.save(p)
        self.w.run("config", "migrate")
        cats = [e for e in self.w.load()["unknown_patterns"] if e["category"] == "visa_sponsorship"]
        self.assertEqual(cats, [{"category": "visa_sponsorship", "legal": True, "patterns": ["my own visa wording"]}])

    def test_removes_entries_equal_to_the_shipped_file(self):
        reg = os.path.join(self.w.root, "registry")
        os.makedirs(reg)
        shipped = {"version": 1, "unknown_patterns": [{"category": "visa_sponsorship", "legal": True, "patterns": ["shipped wording"]}],
                   "known_answers": []}
        with open(os.path.join(reg, "form-patterns.json"), "w", encoding="utf-8") as fh:
            json.dump(shipped, fh)
        p = self.w.load()
        p["unknown_patterns"] = [shipped["unknown_patterns"][0], {"category": "mine", "patterns": ["x"]}]
        p.pop("known_answers")
        self.w.save(p)
        out = io.StringIO()
        cli.main(["--workspace", self.w.ws, "--registry-dir", reg, "config", "migrate"], stdout=out)
        r = json.loads(out.getvalue())
        self.assertTrue(r["shipped_patterns_found"])
        self.assertEqual(self.w.load()["unknown_patterns"], [{"category": "mine", "patterns": ["x"]}])

    def test_no_profile_is_a_usage_error(self):
        w = Ws()
        self.addCleanup(w.cleanup)
        w.run("config", "migrate")
        self.assertEqual(w.code, 2)


if __name__ == "__main__":
    unittest.main()
