"""Deterministic outreach email template. The owner's template is fixed: only the bracketed values change."""
import re


def _t(v):
    return v.strip() if isinstance(v, str) else ""


def full_name(profile):
    ident = profile.get("identity") if isinstance(profile.get("identity"), dict) else {}
    name = _t(ident.get("full_name"))
    if not name:
        name = " ".join(x for x in (_t(ident.get("first_name")), _t(ident.get("last_name"))) if x)
    return name


def _links(profile):
    links = profile.get("links") if isinstance(profile.get("links"), dict) else {}
    return [("Portfolio", _t(links.get("portfolio")) or _t(links.get("website"))),
            ("LinkedIn", _t(links.get("linkedin"))),
            ("GitHub", _t(links.get("github")))]


_HONORIFICS = {"dr", "mr", "ms", "mrs", "miss", "mx", "prof", "professor"}


def greeting_name(contact_name):
    """First name for the greeting; "Hiring Manager" when the name is blank, an email address, or has no letters."""
    name = _t(contact_name)
    if not name or "@" in name or not re.search(r"[^\W\d_]", name):
        return "Hiring Manager"
    for tok in name.split():
        if tok.rstrip(".,").lower() in _HONORIFICS:
            continue
        return tok if re.search(r"[^\W\d_]", tok) else "Hiring Manager"
    return "Hiring Manager"


def compose(profile, opportunity, contact_name=None):
    """-> {"subject", "body", "greeting_name"}. ``opportunity`` supplies ``employer`` and ``title``."""
    profile = profile if isinstance(profile, dict) else {}
    opportunity = opportunity if isinstance(opportunity, dict) else {}
    greeting = greeting_name(contact_name)
    company = _t(opportunity.get("employer"))
    years = profile.get("years_experience")
    years = str(years) if isinstance(years, int) and not isinstance(years, bool) and years > 0 else "several"
    outreach = profile.get("outreach") if isinstance(profile.get("outreach"), dict) else {}
    exp = _t(outreach.get("experience_line")) or "working in software development"
    links = [(k, v) for k, v in _links(profile) if v]
    resume = "I've attached my resume for you to have a look."
    if links:
        resume += " You can also check out my work here:"
    paras = [
        "Hi %s," % greeting,
        "I came across the opportunity at %s and thought it would be a good fit for my experience." % company,
        "I've spent the last %s years %s, and I'd be interested in bringing that experience to your team." % (years, exp),
        resume,
    ]
    if links:
        paras.append("\n".join("%s: %s" % kv for kv in links))
    paras.append("Thanks for your time. I look forward to hearing from you.")
    body = "\n\n".join(paras)
    body = "\n".join(line.rstrip() for line in body.split("\n")).strip()
    title = _t(opportunity.get("title"))
    subject = ("Application: %s — %s" % (title, full_name(profile))) if title else ("Application — %s" % full_name(profile))
    return {"subject": subject, "body": body, "greeting_name": greeting}


def normalise_body(text):
    return re.sub(r"\s+", " ", text if isinstance(text, str) else "").strip()


def body_matches(expected, actual):
    return normalise_body(expected) == normalise_body(actual)
