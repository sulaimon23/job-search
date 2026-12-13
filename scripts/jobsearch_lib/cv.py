"""CV selection and availability checks."""
import os
import re

from .paths import load_json_file, config_path, config_resolve, cvs_dir


def load_profile(workspace=None):
    return load_json_file(config_path("candidate-profile.json", workspace))


def load_selection(workspace=None):
    return load_json_file(config_path("cv-selection.json", workspace))


def config_status(workspace):
    """Where each config file is read from; ``using_example`` means the user has not created their own yet."""
    out = {}
    for name in ("candidate-profile.json", "cv-selection.json"):
        path, source = config_resolve(name, workspace)
        out[name] = {"path": str(path), "source": source}
    out["using_example"] = any(v["source"] == "example" for v in out.values() if isinstance(v, dict))
    return out


def cv_path(workspace, filename):
    """CVs live in ``<workspace>/cvs/``; a file directly in the workspace root is still accepted (legacy layout)."""
    primary = os.path.join(str(cvs_dir(workspace)), filename)
    legacy = os.path.join(str(workspace), filename)
    if not os.path.isfile(primary) and os.path.isfile(legacy):
        return legacy
    return primary


def check_cv_file(workspace, filename):
    """Return dict(exists, valid_pdf, size, error)."""
    path = cv_path(workspace, filename)
    info = {"file": filename, "path": path, "exists": False, "valid_pdf": False, "size": 0}
    try:
        if not os.path.isfile(path):
            info["error"] = "file not found (expected in %s)" % os.path.dirname(path)
            return info
        info["exists"] = True
        info["size"] = os.path.getsize(path)
        with open(path, "rb") as fh:
            head = fh.read(5)
        info["valid_pdf"] = head.startswith(b"%PDF")
        if not info["valid_pdf"]:
            info["error"] = "file does not start with %PDF"
    except OSError as exc:
        info["error"] = "unreadable: %s" % exc
    return info


def _kw_found(pattern, text):
    try:
        return re.search(r"(?<![a-z0-9])(?:%s)(?![a-z0-9])" % pattern, text, re.I) is not None
    except re.error:
        return pattern.lower() in text


def score_cvs(title, description, required_skills, selection=None, workspace=None):
    sel = selection or load_selection(workspace)
    mult = float(sel.get("title_multiplier", 1.5))
    title = title or ""
    body = " ".join([title, description or "", " ".join(required_skills or [])])
    scores = {}
    detail = {}
    for key, cfg in sel["cvs"].items():
        bonus_hit = [p for p in cfg.get("category_titles", []) if re.search(p, title, re.I)]
        score = float(cfg.get("category_bonus", 0)) if bonus_hit else 0.0
        hits = []
        for kw, weight in cfg.get("evidence_keywords", {}).items():
            if _kw_found(kw, body):
                w = float(weight) * (mult if _kw_found(kw, title) else 1.0)
                score += w
                hits.append((kw, w))
        scores[key] = round(score, 3)
        detail[key] = {"title_match": bool(bonus_hit), "hits": hits}
    return scores, detail


def select(payload, workspace, selection=None, profile=None):
    sel = selection or load_selection(workspace)
    prof = profile or load_profile(workspace)
    title = payload.get("title") or ""
    scores, detail = score_cvs(title, payload.get("description"), payload.get("required_skills"), sel, workspace)
    tie = sel.get("tie_breaker", "generalist")
    best = max(scores.values())
    top = [k for k, v in scores.items() if abs(v - best) < 1e-9]
    chosen = tie if tie in top else sorted(top, key=lambda k: list(scores).index(k))[0]
    reasons = []
    for key in scores:
        d = detail[key]
        kws = ", ".join("%s(+%.1f)" % (re.sub(r"\\[bsdw]|[()?|*+]", "", k)[:24], w) for k, w in sorted(d["hits"], key=lambda x: -x[1])[:6])
        reasons.append("%s: score %.1f (%s; keywords: %s)" % (
            key, scores[key], "title matches category" if d["title_match"] else "no category title match", kws or "none"))
    if len(top) > 1:
        reasons.append("tie between %s resolved to %s" % (", ".join(top), chosen))
    for key in scores:
        if key != chosen and detail[key]["title_match"] and not detail[chosen]["title_match"]:
            reasons.append("role title matches the %s CV category, but the %s CV has stronger keyword evidence (%.1f vs %.1f)"
                           % (key, chosen, scores[chosen], scores[key]))
    reasons.append("%s CV scores highest (%.1f)" % (chosen, scores[chosen]))
    filename = prof["cvs"][chosen]["file"]
    info = check_cv_file(workspace, filename)
    out = {"cv_key": chosen, "filename": filename, "path": info["path"], "scores": scores, "reasons": reasons,
           "available": bool(info["exists"] and info["valid_pdf"])}
    if out["available"]:
        out.update({"decision": "proceed", "code": None})
    else:
        out.update({"decision": "skip", "code": "SKIPPED_CV_UNAVAILABLE",
                    "reason": "selected CV %s unavailable: %s" % (filename, info.get("error", "unknown"))})
    return out


ENGINEERING_TOKENS = re.compile(
    r"engineer|developer|programmer|architect|devops|\bsre\b|software|technical|technology|full[\s-]?stack|front[\s-]?end|back[\s-]?end|"
    r"machine learning|\bml\b|\bai\b|\bllm\b|data scien|research|scientist|infrastructure|platform|security|\bqa\b|sdet|\bcto\b|"
    r"member of technical|founding", re.I)
# A title that names one of these is a distinct profession. It only disqualifies when NO CV of the user has any evidence for
# the title at all (see title_off_discipline), so a security or DevOps candidate, whose cv-selection.json matches such
# titles, is never affected. Core software titles (software/frontend/backend/full-stack engineer) are not listed.
SPECIALTY_TITLES = (
    ("security", r"\b(security|infosec|appsec|corpsec|cyber\w*|threat|penetration|pentest\w*|red\s+team|offensive|detection)\b"),
    ("quality assurance", r"\b(qa|sdet|quality\s+(assurance|engineer\w*)|test\s+(engineer|automation)|automation\s+tester)\b"),
    ("machine learning / research", r"\b(machine\s+learning|ml|mlops|deep\s+learning|computer\s+vision|nlp|research\s+(engineer|scientist)|scientist|"
                                    r"model\s+optimi[sz]ation|ai\s+(research|systems))\b"),
    ("data", r"\b(data\s+(engineer\w*|analyst|architect|scientist|platform|infrastructure)|analytics\s+engineer|database\s+administrator|dba|etl)\b"),
    ("infrastructure / operations", r"\b(sre|site\s+reliability|devops|devsecops|infrastructure|network\s+engineer|systems?\s+administrator|"
                                    r"sysadmin|platform\s+engineer\w*|cloud\s+(engineer|architect|operations)|kubernetes)\b"),
    ("hardware / embedded", r"\b(embedded|firmware|hardware|fpga|asic|electrical|mechanical|robotics|rf\s+engineer|optical)\b"),
    ("mobile", r"\b(ios|android|mobile)\b"),
    ("games", r"\b(game(play)?|unity|unreal)\b"),
    ("blockchain", r"\b(blockchain|solidity|smart\s+contracts?|web3|protocol\s+engineer)\b"),
    ("enterprise systems", r"\b(salesforce|sap|servicenow|netsuite|dynamics\s+365|business\s+systems|erp|crm)\b"),
    ("management", r"\b((product|program|project|delivery|account|sales|marketing|operations)\s+manager|director|head\s+of|vp|"
                   r"vice\s+president|chief|cto)\b"),
    ("customer-facing", r"\b(sales\s+engineer|support\s+engineer|customer\s+(support|success)|technical\s+(support|writer|recruiter|account)|"
                        r"developer\s+(advocate|relations)|designer)\b"),
)  # engineering managers, forward-deployed and solutions engineers are left to the description: agents judged some of them a fit
_SPECIALTY_RXS = tuple((name, re.compile(rx, re.I)) for name, rx in SPECIALTY_TITLES)


_TECH_GATE = re.compile(r"engineer|developer|programmer|software|devops|\bsre\b|full[\s-]?stack|front[\s-]?end|back[\s-]?end|\bsdet\b|machine learning|\bllm\b|data scien", re.I)


def _selection_is_technical(selection):
    """True when the user's own CV keywords and title patterns mention technical work. The engineering and specialty word lists
    below only make sense for such a user: for a nurse, teacher or accountant they would reject every title that no keyword
    happens to match as "names no engineering role"."""
    parts = []
    for cfg in ((selection or {}).get("cvs") or {}).values():
        if isinstance(cfg, dict):
            parts.extend(str(p) for p in cfg.get("category_titles") or [])
            parts.extend(str(p) for p in (cfg.get("evidence_keywords") or {}))
    text = re.sub(r"\\[A-Za-z]", " ", " ".join(parts))  # drop regex classes such as \b and \s, keep the words
    text = re.sub(r"[^A-Za-z0-9+#. ]", " ", text)
    return _TECH_GATE.search(text) is not None


def title_off_discipline(title, selection):
    """Why a vacancy title is outside the user's disciplines, or None. Judged from the title alone, so it is deliberately narrow:
    no category title or evidence keyword of any CV in cv-selection.json matches the title, AND the title either carries no
    engineering word at all or names a distinct specialty (security, QA, ML research, data, infrastructure, hardware, mobile,
    management, ...). A generic "Software Engineer, X" title is never rejected here: only its description can tell."""
    title = "" if title is None else str(title).strip()
    if not title or not _selection_is_technical(selection):
        return None
    try:
        scores, _d = score_cvs(title, "", None, selection=selection)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if any(v > 0 for v in scores.values()):
        return None
    if not ENGINEERING_TOKENS.search(title):
        return "names no engineering role"
    for name, rx in _SPECIALTY_RXS:
        if rx.search(title):
            return "names a %s role" % name
    return None
