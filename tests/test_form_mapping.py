"""BUILD-SPEC 8F: form mapping must never fabricate an answer. One test per label so failures name the label."""
import re
import unittest

from tests.helpers import BaseCase

# Labels that were answered with the candidate's own data by v1.0. Each must now be unknown (required => skip).
FABRICATION_LABELS = [
    "Years of professional React experience",
    "How many years of experience do you have managing teams?",
    "Years of professional experience outside Nigeria",
    "Referrer's email",
    "Recruiter email",
    "Hiring manager email",
    "LinkedIn of referrer",
    "Full name of your previous manager",
    "Legal name of your employer",
    "First name of referrer",
    "Company website",
    "Website where you saw this job",
    "Emergency contact phone",
    "Which location are you applying for?",
    "Job location",
    "Preferred work location",
    "Office location preference",
    "Are you currently enrolled in a university?",
    "Did you attend a university?",
    "High school",
    "Degree in Computer Science?",
    "Do you consent to receive text messages about your application?",
    "Are you okay with us contacting you by phone?",
    "Email preference: may we email you about other roles?",
    "Can you work in the EST time zone?",
    "Are you able to overlap at least 4 hours with US Pacific Time zone?",
    "Major accomplishments",
    "Is your resume up to date?",
]

# Legit labels: (label, kind, options, expected answer)
POSITIVE_LABELS = [
    ("First name", "text", None, "Jane"),
    ("Last Name *", "text", None, "Doe"),
    ("Email", "text", None, "jane@example.com"),
    ("Email address", "text", None, "jane@example.com"),
    ("Phone", "text", None, "+44 7700 900123"),
    ("Phone number", "text", None, "+44 7700 900123"),
    ("LinkedIn Profile", "text", None, "https://www.linkedin.com/in/jane-doe-example/"),
    ("LinkedIn URL", "text", None, "https://www.linkedin.com/in/jane-doe-example/"),
    ("GitHub", "text", None, "https://github.com/janedoe-example"),
    ("Website", "text", None, "https://janedoe.example.com/"),
    ("Portfolio URL", "text", None, "https://janedoe.example.com/"),
    ("City", "text", None, "Lagos"),
    ("Country", "text", None, "Nigeria"),
    ("Location", "text", None, "Lagos, Nigeria"),
    ("Current location", "text", None, "Lagos, Nigeria"),
    ("How many years of experience do you have?", "text", None, "7"),
    ("Total years of professional experience", "text", None, "7"),
    ("Are you willing to relocate?", "radio", ["Yes", "No"], "Yes"),
    ("Resume/CV", "file", None, "<CV>"),
    ("Phone (mobile) - do not include the country code", "text", None, "7700 900123"),
    ("Country", "select", ["Ghana", "Nigeria", "Kenya"], "Nigeria"),
]


def _slug(s):
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")[:60]


class FormMappingTests(BaseCase):
    def field(self, label, kind="text", options=None, required=True):
        f = {"label": label, "required": required, "kind": kind}
        if options is not None:
            f["options"] = options
        return self.run_cli("rules", "evaluate", json={"checks": ["form"], "form": {"fields": [f]}})

    def assertUnknown(self, label, kind="text", options=None):
        r = self.field(label, kind, options)
        self.assertEqual(r["answers"], {}, (label, r["answers"]))
        self.assertEqual(r["decision"], "skip", r)
        self.assertIn(r["code"], ("SKIPPED_UNKNOWN_MANDATORY_FIELD", "SKIPPED_UNKNOWN_LEGAL_DECLARATION"))
        self.assertEqual([u["label"] for u in r["unknown_fields"]], [label.strip().rstrip("*").strip()])
        # optional => left blank, never answered
        opt = self.field(label, kind, options, required=False)
        self.assertEqual(opt["answers"], {})
        self.assertEqual(opt["decision"], "proceed")

    def assertAnswer(self, label, kind, options, want):
        r = self.field(label, kind, options)
        self.assertEqual(r["decision"], "proceed", (label, r["unknown_fields"]))
        self.assertEqual(list(r["answers"].values()), [want], (label, r["answers"]))

    # ---- choice fields
    def test_choice_answer_must_be_one_of_the_options(self):
        self.assertUnknown("Country", "radio", ["United States", "Canada"])
        self.assertAnswer("How many years of experience do you have?", "select", ["0-2", "3-5", "5+"], "5+")
        self.assertUnknown("How many years of experience do you have?", "select", ["0-10", "5-15"])  # ambiguous overlap
        self.assertUnknown("Phone country code", "select", ["United Kingdom (+44)", "Ireland (+353)"])
        self.assertUnknown("Location", "select", [])  # a choice field without options cannot be answered
        self.assertAnswer("Phone country code", "select", ["+353", "+44"], "+44")
        self.assertAnswer("Email", "select", ["JANE@example.com"], "JANE@example.com")  # the option's own text is returned

    def test_yes_no_only_from_profile_booleans(self):
        self.assertAnswer("Are you willing to relocate?", "text", None, "Yes")
        self.assertAnswer("Are you open to working remotely?", "radio", ["Yes", "No"], "Yes")
        self.assertAnswer("Do you currently reside in Nigeria?", "radio", ["Yes", "No"], "Yes")
        for label in ("Are you willing to relocate to New York at your own expense?", "Do you have a valid passport?",
                      "Are you currently employed?", "Do you have experience with React?"):
            self.assertUnknown(label, "radio", ["Yes", "No"])
        # a profile value that is not a yes/no answer can never fill a yes/no field
        self.assertUnknown("Email", "radio", ["Yes", "No"])

    def test_file_fields(self):
        self.assertAnswer("Upload your resume", "file", None, "<CV>")
        self.assertAnswer("CV (PDF)", "file", None, "<CV>")
        self.assertUnknown("Resume", "text")        # a text field is not a file upload
        self.assertUnknown("Portfolio", "file")     # a URL is not a file
        self.assertUnknown("Cover letter", "file")

    def test_label_decoration_is_ignored(self):
        self.assertAnswer("Your email (required)", "text", None, "jane@example.com")
        self.assertAnswer("  First   Name:  *", "text", None, "Jane")
        self.assertAnswer("LinkedIn Profile URL", "text", None, "https://www.linkedin.com/in/jane-doe-example/")

    def test_declaration_kind_without_a_consent_label_is_never_answered(self):
        r = self.field("Email", "declaration")
        self.assertEqual(r["code"], "SKIPPED_UNKNOWN_LEGAL_DECLARATION")

    def test_privacy_consent_checkboxes_are_auto_accepted(self):
        self.assertAnswer("I agree to the privacy policy", "checkbox", ["I agree"], "I agree")
        self.assertAnswer("I've read the Privacy Notice and consent to the processing of my data", "checkbox", None, "Yes")
        self.assertAnswer("Recruitment Privacy Notice", "declaration", None, "Yes")
        self.assertAnswer("Do you consent to the processing of your data?", "radio", ["Yes", "No"], "Yes")
        # a multi-choice declaration with no clear affirmative option is still left for review
        self.assertUnknown("Select your consent preference", "select", ["Full consent", "Partial consent", "No consent"])

    def test_mixed_form_answers_only_known_and_reports_each_unknown(self):
        fields = [{"label": "First name", "required": True}, {"label": "Recruiter email", "required": True},
                  {"label": "Phone", "required": True}, {"label": "Company website", "required": False}]
        r = self.run_cli("rules", "evaluate", json={"checks": ["form"], "form": {"fields": fields}})
        self.assertEqual(r["answers"], {"First name": "Jane", "Phone": "+44 7700 900123"})
        self.assertEqual([u["label"] for u in r["unknown_fields"]], ["Recruiter email"])
        self.assertEqual(r["blank_optional"], ["Company website"])


def _add(name, fn):
    assert not hasattr(FormMappingTests, name), name
    setattr(FormMappingTests, name, fn)


for _label in FABRICATION_LABELS:
    _add("test_fabrication_unknown__" + _slug(_label), (lambda lb: lambda self: self.assertUnknown(lb))(_label))
for _i, (_label, _kind, _opts, _want) in enumerate(POSITIVE_LABELS):
    _add("test_legit_answer__%02d_%s" % (_i, _slug(_label)), (lambda a: lambda self: self.assertAnswer(*a))((_label, _kind, _opts, _want)))


if __name__ == "__main__":
    unittest.main()
