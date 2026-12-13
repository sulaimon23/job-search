"""The candidate's own roles: what to search for, and whether the candidate works in software at all.

Source of truth, in order: ``profile.target_roles``, the titles of ``profile.cvs.*``, titles named in cv-selection.json.
The registry's built-in title lists (registry/search-terms.json) are software titles of the project's first user: they are
used only as synonyms for a software role the candidate has, and as the last fallback when the profile names no role at all.
"""
import re

from .countries import as_list

# A role is "software" when its title names the discipline. "Engineer" alone is not enough (civil, mechanical, ...).
# The same holds for the other everyday words: a curriculum developer, a programme manager and a mobile nurse are not software.
_NOT_SOFTWARE_DEV = ("business", "property", "estate", "land", "housing", "curriculum", "course", "content", "instructional", "training", "learning",
                     "talent", "leadership", "organizational", "organisational", "community", "fund", "partnership", "market", "franchise", "recipe",
                     "policy", "people", "staff", "workforce", "economic", "product", "assessment", "elearning", "e-learning")
SOFTWARE_RX = re.compile(
    r"software|" + "".join(r"(?<!\b%s )" % re.escape(w) for w in _NOT_SOFTWARE_DEV) + r"\bdeveloper|programm(?:er|ing)\b|devops|\bsre\b|site\s+reliability|"
    r"front[\s-]?end|back[\s-]?end|full[\s-]?stack|web\s+(engineer|dev)|\bmobile\s+(app|apps|engineer|software)\b|\b(ios|android)\b|cloud|"
    r"platform\s+engineer|infrastructure\s+(engineer|architect)|machine\s+learning|\bml\b|\bai\b|\bllm\b|data\s+(engineer|scientist)|"
    r"\bqa\s+(engineer|automation|test\w*|analyst|lead)\b|\b(automation|manual)\s+(qa|tester)\b|sdet|security\s+engineer|"
    r"embedded\s+(engineer|systems?|linux)|firmware|\bcto\b|\bswe\b|application\s+engineer|solutions?\s+engineer|"
    r"(react|angular|vue|node|python|java|golang|rust|ruby|php|\.net)\s+engineer|technical\s+lead|tech\s+lead", re.I)
# registry/search-terms.json group -> pattern a candidate role must match for that group to be added as synonyms
GROUP_RX = (
    ("frontend", re.compile(r"front[\s-]?end|react|angular|vue|\bui\b|web\s+(engineer|dev)|typescript|javascript", re.I)),
    ("general", re.compile(r"software|full[\s-]?stack|developer|programm|web\s+(engineer|dev)|application\s+engineer|product\s+engineer|\bswe\b", re.I)),
    ("ai", re.compile(r"\bai\b|\bllm\b|machine\s+learning|\bml\b|agent", re.I)),
    ("devops", re.compile(r"devops|cloud|\bsre\b|site\s+reliability|platform\s+engineer|infrastructure", re.I)),
)
_SPLIT_RX = re.compile(r"\s+/\s+|\s+&\s+|\s+and\s+|;")


_HEADLINE_RX = re.compile(r"\s*\|\s*|\s+/\s+|\s+[\u2013\u2014-]\s+")


def headline_titles(headline):
    """Job titles in a CV headline: "Senior Frontend Engineer, Angular, React, Cloud (AWS)" -> ["Senior Frontend Engineer"],
    "AI Trainer & Evaluator / Software Engineer" -> both. The technologies listed after the title are not something to search
    for. A part of one word ("Manager, Finance", "Nurse") is kept whole."""
    out = []
    for part in _HEADLINE_RX.split(_clean(headline)):
        head = part.split(",")[0].strip()
        if len(head.split()) < 2:
            head = part.strip()
        if head and (len(head.split()) > 1 or not out):
            out.append(head)
    return out


def _clean(v):
    return " ".join(str(v).split())


def profile_roles(profile, selection=None):
    """([titles], source) where source is "target_roles", "cv_titles", "cv_selection" or "" (nothing named)."""
    prof = profile if isinstance(profile, dict) else {}
    roles = _dedupe(_clean(r) for r in as_list(prof.get("target_roles")) if isinstance(r, str))
    if roles:
        return roles, "target_roles"
    cvs = prof.get("cvs") if isinstance(prof.get("cvs"), dict) else {}
    roles = _dedupe(t for v in cvs.values() if isinstance(v, dict) and isinstance(v.get("title"), str) and v["title"].strip()
                    for t in headline_titles(v["title"]))
    if roles:
        return roles, "cv_titles"
    sel = selection.get("cvs") if isinstance(selection, dict) and isinstance(selection.get("cvs"), dict) else {}
    roles = _dedupe(_clean(v["title"]) for v in sel.values() if isinstance(v, dict) and isinstance(v.get("title"), str) and v["title"].strip())
    return roles, ("cv_selection" if roles else "")


def _dedupe(items):
    out, seen = [], set()
    for x in items:
        if x and x.lower() not in seen:
            seen.add(x.lower())
            out.append(x)
    return out


def is_software(profile, selection=None):
    """False only when the profile names roles and none of them is a software role. No roles named: True (the old default)."""
    roles, _src = profile_roles(profile, selection)
    return not roles or any(SOFTWARE_RX.search(r) for r in roles)


def role_variants(role):
    """A role title and its parts: "AI Engineer / Evaluator" -> the whole title and "AI Engineer". A part is kept when it is a
    software term or has two words or more ("Evaluator" alone would match anything)."""
    pieces = [p.strip() for p in _SPLIT_RX.split(role) if p.strip()]
    if len(pieces) < 2:
        return [role]
    return _dedupe([role] + [p for p in pieces if len(p) > 2 and (len(p.split()) > 1 or SOFTWARE_RX.search(p))])
