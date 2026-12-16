"""Read job sites that publish their vacancies as data (a public API, an RSS feed, an applicant tracking system's board), over
plain HTTP and inside `run next`: no agent, no browser, seconds instead of minutes.

A registry source becomes a feed with ``"feed": {"type": ...}``. ``READERS`` maps a type to ``steps`` (the requests it takes: a
search, a page, an employer's board) and ``read`` (one step -> cards). Progress is one ``source_progress`` row per finished step,
so a run that is killed continues with the next step and never repeats one before the source's refresh. Cards go through
``triage.add_batch`` like those of an agent: nothing about excluded platforms, employers or duplicates is decided here.

One failing feed never affects the others or the run: it is marked ``blocked`` and tried again on a later day."""
import html as htmlmod
import json
import re
import time
from urllib.parse import quote, quote_plus

from . import ats, cv as cvmod
from . import db, fetch, ops, registry, roles, rules, triage
from .canon import norm_employer, norm_title
from .fetch import plain_text

BUDGET_S = 45        # seconds one `run next` may spend on feeds
TURN_JOBS = 20       # undecided jobs one feed may have waiting: a feed lists thousands, and what nobody can judge in time only delays the rest
MIN_TURN_JOBS = 5    # new jobs a feed may store in a turn however many of its earlier ones still wait
BOARD_JOBS = 5       # new jobs from one employer's board until the next refresh: the largest must not keep the others waiting
TURNS_PER_RUN = 2    # turns of one feed in one run
LOCK_TTL = 300
MAX_BYTES = 10 * 1024 * 1024  # a whole board in one answer (the largest seen: 4.3 MB)
MAX_QUERIES = 16     # searches per feed: a request each, not a browser agent
NETWORK_FAILURES = 2  # requests in a row without any answer: the connection is down, which is no feed's fault
STEP_FAILURES = 3    # employers' boards in a row that could not be read


class FeedError(Exception):
    """The feed answered with something this reader does not know, or with an HTTP error."""


class NoAnswer(Exception):
    """No HTTP answer at all: network, DNS or timeout."""


def _s(v):
    return "" if v is None else " ".join(str(v).split())


def _get(url):
    fetch.pause(url)
    try:
        return fetch.get(url, max_bytes=MAX_BYTES)
    except fetch.FetchError as exc:
        if exc.status is None and "larger than" not in str(exc):
            raise NoAnswer(str(exc))
        err = FeedError(str(exc))
        err.status = exc.status
        raise err


def _json(url):
    try:
        return json.loads(_get(url))
    except ValueError:
        raise FeedError("the answer is not JSON: %s" % url)


def _rows(data, key=None):
    """The list of records in an answer; anything else means that the feed has changed."""
    rows = data.get(key) if key and isinstance(data, dict) else data
    if not isinstance(rows, list):
        raise FeedError("no list of vacancies in the answer")
    return [r for r in rows if isinstance(r, dict)]


def _card(url, title, employer="", location="", description="", apply_url="", posted_at="", salary=""):
    return {"url": _s(url), "title": htmlmod.unescape(_s(title)), "employer": htmlmod.unescape(_s(employer)), "location": _s(location),
            "description": plain_text(description, ats.DESCRIPTION_MAX) if description else "", "apply_url": _s(apply_url), "posted_at": _s(posted_at),
            "salary": _s(salary)}


def _names(v):
    return "; ".join(_s(x) for x in v if _s(x)) if isinstance(v, list) else _s(v)


def _pay(low, high, currency="", period=""):
    nums = [_s(x) for x in (low, high) if isinstance(x, (int, float)) and x > 0 or isinstance(x, str) and re.match(r"^[1-9]", x)]
    return " ".join(x for x in ("-".join(nums), _s(currency), ("per " + _s(period)) if _s(period) else "") if x) if nums else ""


# ------------------------------------------------------------------ job boards: (steps, read)
def _one(_env):
    return ["all"]


def _searches(env):
    return env["queries"]


def _remoteok(env, step):
    return [_card(x.get("url"), x.get("position"), x.get("company"), x.get("location"), x.get("description"), posted_at=x.get("date"),
                  salary=_pay(x.get("salary_min"), x.get("salary_max"), "USD", "year"))
            for x in _rows(_json("https://remoteok.com/api")) if x.get("position")]  # the first record is a legal notice


def _remotive(env, step):
    return [_card(x.get("url"), x.get("title"), x.get("company_name"), x.get("candidate_required_location"), x.get("description"),
                  posted_at=x.get("publication_date"), salary=x.get("salary")) for x in _rows(_json("https://remotive.com/api/remote-jobs"), "jobs")]


def _jobicy_steps(env):
    return ["newest"] + (["dev"] if env["software"] else [])


def _jobicy(env, step):
    url = "https://jobicy.com/api/v2/remote-jobs?count=100" + ("&industry=dev" if step == "dev" else "")
    return [_card(x.get("url"), x.get("jobTitle"), x.get("companyName"), x.get("jobGeo"), x.get("jobDescription"), posted_at=x.get("pubDate"),
                  salary=_pay(x.get("salaryMin"), x.get("salaryMax"), x.get("salaryCurrency"), x.get("salaryPeriod"))) for x in _rows(_json(url), "jobs")]


def _himalayas(env, step):
    out = []
    for page in (1, 2, 3):
        rows = _rows(_json("https://himalayas.app/jobs/api/search?q=%s&page=%d" % (quote_plus(step), page)), "jobs")
        out += [_card(x.get("applicationLink") or x.get("guid"), x.get("title"), x.get("companyName"), _names(x.get("locationRestrictions")) or "Worldwide",
                      x.get("description"), salary=_pay(x.get("minSalary"), x.get("maxSalary"), x.get("currency"), x.get("salaryPeriod"))) for x in rows]
        if len(rows) < 20 or env["late"]():
            break
    return out


def _workingnomads(env, step):
    return [_card(x.get("url"), x.get("title"), x.get("company_name"), x.get("location"), x.get("description"), posted_at=x.get("pub_date"))
            for x in _rows(_json("https://www.workingnomads.com/api/exposed_jobs/"))]


def _wwr_steps(env):
    if not env["software"]:
        return ["all"]
    return ["remote-full-stack-programming-jobs", "remote-front-end-programming-jobs", "remote-back-end-programming-jobs", "remote-devops-sysadmin-jobs",
            "remote-programming-jobs"]


def _tag(item, name):
    m = re.search(r"<%s\b[^>]*>(.*?)</%s>" % (name, name), item, re.S)
    text = m.group(1).strip() if m else ""
    if text.startswith("<![CDATA["):
        return text[9:].rsplit("]]>", 1)[0].strip()
    return htmlmod.unescape(text)


def _weworkremotely(env, step):
    page = _get("https://weworkremotely.com/remote-jobs.rss" if step == "all" else "https://weworkremotely.com/categories/%s.rss" % step)
    if "<rss" not in page[:400]:
        raise FeedError("the answer is not an RSS feed")
    out = []
    for item in re.findall(r"<item\b[^>]*>(.*?)</item>", page, re.S):
        employer, sep, title = _tag(item, "title").partition(": ")
        out.append(_card(_tag(item, "guid") or _tag(item, "link").split("?")[0], title if sep else employer, employer if sep else "",
                         _tag(item, "region"), _tag(item, "description"), posted_at=_tag(item, "pubDate")))
    return out


def _landingjobs(env, step):
    out = []
    for x in _rows(_json("https://landing.jobs/api/v1/jobs?limit=50&offset=%d" % (50 * (int(step.split()[1]) - 1)))):
        places = ["%s, %s" % (_s(p.get("city")), _s(p.get("country_code"))) for p in x.get("locations") or [] if isinstance(p, dict)]
        url = _s(x.get("url"))
        m = re.match(r"^https://landing\.jobs/at/([^/]+)/", url)  # the record names the employer only in its address
        out.append(_card(url, x.get("title"), m.group(1).replace("-", " ").title() if m else "", "; ".join((["Remote"] if x.get("remote") is True else []) + places),
                         "\n".join(_s(x.get(k)) for k in ("role_description", "main_requirements", "nice_to_have", "perks")), posted_at=x.get("published_at"),
                         salary=_pay(x.get("gross_salary_low"), x.get("gross_salary_high"), x.get("currency_code"), "year")))
    return out


def _arbeitnow(env, step):
    """Mostly on-site jobs in Germany: only those marked remote are of use to a candidate elsewhere."""
    return [_card(x.get("url"), x.get("title"), x.get("company_name"), "Remote; %s" % _s(x.get("location")), x.get("description"))
            for x in _rows(_json("https://www.arbeitnow.com/api/job-board-api?page=%s" % step.split()[1]), "data") if x.get("remote") is True]


def _workable(env, step):
    out, token = [], ""
    for _page in range(3):
        d = _json("https://jobs.workable.com/api/v1/jobs?query=%s&workplace=remote%s" % (quote(step), "&pageToken=" + quote(token, safe="") if token else ""))
        for x in _rows(d, "jobs"):
            try:
                j = ats.parse_workable(x)
            except (ats.AtsError, ats.Closed):
                continue
            out.append(dict(_card(x.get("url"), j["title"], j["employer"], j["location"], posted_at=x.get("created"), salary=j["salary"]), description=j["description"]))
        token = _s(d.get("nextPageToken"))
        if not token or env["late"]():
            break
    return out


# ------------------------------------------------------------------ employers' boards on an applicant tracking system
def _board(kind, org, employer=""):
    """Every open vacancy of one employer. Greenhouse gives no text here: it is read with the form when the job is screened."""
    o = quote(org, safe="")
    if kind == "greenhouse":
        return [_card("https://job-boards.greenhouse.io/%s/jobs/%s" % (org, x.get("id")), x.get("title"), _s(x.get("company_name")) or employer,
                      (x.get("location") or {}).get("name") if isinstance(x.get("location"), dict) else "", posted_at=x.get("first_published"))
                for x in _rows(_json("https://boards-api.greenhouse.io/v1/boards/%s/jobs" % o), "jobs") if x.get("id")]
    if kind == "lever":
        out = []
        for x in _rows(_json("https://api.lever.co/v0/postings/%s?mode=json" % o)):
            try:
                j = ats.parse_lever_posting(x)
            except ats.AtsError:
                continue
            out.append(dict(_card(x.get("hostedUrl"), j["title"], employer or org, j["location"]), description=j["description"]))
        return out
    if kind == "ashby":
        return [_card(x.get("jobUrl"), x.get("title"), employer or org,
                      "; ".join(y for y in [_s(x.get("location"))] + [_s((p or {}).get("location")) for p in x.get("secondaryLocations") or [] if isinstance(p, dict)] if y),
                      x.get("descriptionHtml"), posted_at=x.get("publishedAt"), salary=(x.get("compensation") or {}).get("compensationTierSummary"))
                for x in _rows(_json("https://api.ashbyhq.com/posting-api/job-board/%s?includeCompensation=true" % o), "jobs") if x.get("isListed") is not False]
    raise FeedError("unknown applicant tracking system %r" % kind)


def known_boards(conn, kind):
    """{organisation: employer} whose vacancies this user has met on this system, minus the employers they excluded and those that
    are a source of their own."""
    own = {_s(f.get("org")).lower() for f in (ops._row_extra(r).get("feed") for r in conn.execute("SELECT * FROM sources"))
           if isinstance(f, dict) and f.get("type") == "employer" and f.get("ats") == kind}
    out = {}
    for r in conn.execute("SELECT employer, application_url, original_employer_url, job_url FROM opportunities ORDER BY created_at, job_id"):
        for u in (r["application_url"], r["original_employer_url"], r["job_url"]):
            loc = ats.locate(u)
            if loc and loc[0] == kind and loc[3] != "jobs.eu.lever.co" and loc[1].lower() not in out and loc[1].lower() not in own:
                out[loc[1].lower()] = (loc[1], _s(r["employer"]), u)
    return {org: emp for org, emp, u in out.values() if not ops.excluded_employer(conn, emp, u)}


def _boards_steps(env):
    return sorted(known_boards(env["conn"], env["conf"].get("ats")), key=str.lower)


def _boards(env, step):
    return _board(env["conf"].get("ats"), step, known_boards(env["conn"], env["conf"].get("ats")).get(step, ""))


def _employer(env, step):
    return _board(env["conf"].get("ats"), _s(env["conf"].get("org")), _s(env["name"]))


READERS = {"remoteok": (_one, _remoteok), "remotive": (_one, _remotive), "jobicy": (_jobicy_steps, _jobicy), "himalayas": (_searches, _himalayas),
           "workingnomads": (_one, _workingnomads), "weworkremotely": (_wwr_steps, _weworkremotely),
           "landingjobs": (lambda env: ["page 1", "page 2", "page 3"], _landingjobs), "arbeitnow": (lambda env: ["page 1", "page 2", "page 3"], _arbeitnow),
           "workable": (_searches, _workable), "employer": (_one, _employer), "known_boards": (_boards_steps, _boards)}


# ------------------------------------------------------------------ crawl
_ROLE_RX = re.compile(r"\b(engineer\w*|developer|development|architect|programm(er|ing)|devops|sre|swe|cto|tech(nical)? lead)\b", re.I)
_ANYWHERE_RX = re.compile(r"\b(worldwide|world|anywhere|global(ly)?|international)\b", re.I)
_REMOTE_RX = re.compile(r"\b(remote|home[ -]based|distributed)\b", re.I)


class Judge(object):
    """Which titles of a feed, which lists every profession, are worth storing, and which of them first. The place only decides the
    order: whether the candidate can take a job from where they live is judged later, from its text."""

    def __init__(self, ctx, terms):
        self.terms = terms
        self.software = bool(getattr(terms, "software", True))
        try:
            self.sel = cvmod.load_selection(ctx.workspace)
        except (OSError, ValueError):
            self.sel = None
        try:
            self.home = rules.home_from_profile(cvmod.load_profile(ctx.workspace))
        except (OSError, ValueError, AttributeError, TypeError):
            self.home = None

    def place(self, card):
        """0: names the candidate's country or region, or the whole world. 1: remote, or says nothing. 2: another place."""
        where = card["location"]
        if _ANYWHERE_RX.search(where) or self.home and rules._mentions_home([x.strip() for x in re.split(r"[;,|/()]", where) if x.strip()], self.home):
            return 0
        return 1 if not where or _REMOTE_RX.search(where + " " + card["title"]) else 2

    def score(self, title):
        """None: another profession. Otherwise how close the title is to the candidate's CVs."""
        points = 0.0
        if self.software and self.sel is not None:
            if cvmod.title_off_discipline(title, self.sel):
                return None
            try:
                points = max(cvmod.score_cvs(title, "", None, selection=self.sel)[0].values() or [0.0])
            except (KeyError, TypeError, ValueError, AttributeError):
                points = 0.0
        named = roles.title_matches(title, self.terms)
        if not named and not (self.software and _ROLE_RX.search(title) and (points > 0 or roles.SOFTWARE_RX.search(title))):
            return None  # a word such as "cloud" or "AI" alone: "Cloud Alliances Manager", "Marketing Cloud Assistant"
        return points + (1.0 if named else 0.0)


def _fill_known(conn, run_id, card, chk):
    """A job stored earlier without its text gets the text, and the address of its form, from the feed."""
    if chk["status"] != "NEW" or not chk["job_id"]:
        return False
    row = conn.execute("SELECT description, application_url, job_url FROM opportunities WHERE job_id=?", (chk["job_id"],)).fetchone()
    fields = {}
    if not _s(row["description"]) and card["description"]:
        fields["description"] = card["description"]
    if ats.has_form(card["url"]) and not ats.locate(row["application_url"]) and not ats.locate(row["job_url"]):
        fields["application_url"] = card["url"]
    if fields:
        with db.tx(conn):
            ops.opp_set(conn, chk["job_id"], fields, run_id)
            if "application_url" in fields:
                ops.persist_chain_keys(conn, chk["job_id"], [card["url"]])  # the same vacancy met under this address later is this job
    return bool(fields)


def _post(card):
    """The vacancy behind a posting: one employer's title and text, whatever place it was posted for. None when there is no text."""
    employer, title, text = norm_employer(card["employer"]), norm_title(card["title"]), _post_text(card["description"])
    return (employer, title, text) if employer and title and text else None


def _post_text(description):
    return " ".join(" ".join(x for x in (description or "").split("\n") if not x.startswith("Location: ")).split())[:2000]


def _posted_elsewhere(conn, post):
    """None: this text is new. "open": stored for another place and waiting, qualified or applied to. "over": every copy of it was turned down."""
    same = [r for r in conn.execute("SELECT job_id, status, description FROM opportunities WHERE employer_norm=? AND title_norm=?", post[:2])
            if _post_text(r["description"]) == post[2]]
    if any(r["status"] not in ("SKIPPED", "CLOSED") or ops._live_application(conn, r["job_id"]) for r in same):
        return "open"
    return "over" if same else None


def _store(ctx, run_id, sid, cards, judge, room):
    """Store the cards of one step. Returns the counts; ``left`` new ones did not fit in ``room`` and wait for the next turn."""
    conn = ctx.conn
    out = {"seen": len(cards), "stored": 0, "known": 0, "filled": 0, "other_professions": 0, "other_places": 0, "left": 0}
    new, posts = [], set()
    for card in cards:
        if not fetch.public_url(card["url"]) or not card["title"]:
            continue
        points = judge.score(card["title"])
        if points is None:
            out["other_professions"] += 1
            continue
        chk = ops.job_check(conn, {"urls": [card["url"]], "employer": card["employer"], "title": card["title"]})
        if chk["known"]:
            out["known"] += 1
            out["filled"] += _fill_known(conn, run_id, card, chk)
        else:
            new.append((judge.place(card), -points, card))
    new.sort(key=lambda x: x[:2])  # stable: the feed's own order, newest first, inside a score
    fresh = []
    for place, _p, card in new:
        post = _post(card)
        before = None if post is None else "open" if post in posts else _posted_elsewhere(conn, post)
        if before == "open" or before and place:
            out["other_places"] += 1  # the same text posted once per city: one application, not twelve. Turned down for other places only, the
            continue                  # posting for the candidate's own place still counts
        posts.add(post)
        fresh.append(card)
    batch = fresh[:max(0, room)]
    out["left"] = len(fresh) - len(batch)
    if batch:
        r = triage.add_batch(ctx, {"run_id": run_id, "source_id": sid, "jobs": batch})
        out["stored"], out["known"] = r["stored"], out["known"] + r["already_known"]
    return out


def crawl(ctx, run_id, row, judge, deadline, clock=time.monotonic):
    """One turn of one feed: steps until the time, the room for new jobs, or the feed itself is used up."""
    conn, sid = ctx.conn, row["id"]
    conf = ops._row_extra(row).get("feed")
    out = {"id": sid, "seen": 0, "stored": 0, "filled": 0, "finished": False, "error": None, "offline": False}
    steps_of, read = READERS.get(conf.get("type") if isinstance(conf, dict) else None, (None, None))
    if read is None:
        return dict(out, error="unknown feed type in the registry")
    env = {"late": lambda: clock() >= deadline, "conn": conn, "conf": conf, "name": row["name"], "software": judge.software, "queries": roles.search_queries(judge.terms, MAX_QUERIES)}
    done = {r["query"] for r in conn.execute("SELECT query FROM source_progress WHERE source_id=? AND exhausted_at IS NOT NULL", (sid,))}
    todo = [s for s in steps_of(env) if s not in done]
    many = conf.get("type") == "known_boards"
    waiting = conn.execute("SELECT count(*) FROM opportunities WHERE source_id=? AND status='NEW'", (sid,)).fetchone()[0]
    most = max(MIN_TURN_JOBS, TURN_JOBS - waiting)
    silent = failed = 0
    answered, mute = False, []  # employers' boards without an answer, until another one shows that the connection is fine
    while todo:
        if clock() >= deadline or out["stored"] >= most:
            return out
        step, n = todo[0], None
        try:
            room = most - out["stored"]
            n = _store(ctx, run_id, sid, read(env, step), judge, min(room, BOARD_JOBS) if many else room)
            silent = failed = 0
            answered = True
        except NoAnswer as exc:
            silent += 1
            if many:
                mute.append(todo.pop(0))  # a board that hangs must not use up every turn of the others
            if silent >= NETWORK_FAILURES:
                return dict(out, offline=True, error=str(exc), mute=mute)
            continue
        except (FeedError, ats.AtsError, KeyError, TypeError, ValueError, AttributeError) as exc:
            failed += 1
            if not many or failed >= STEP_FAILURES and getattr(exc, "status", None) not in (404, 410):
                return dict(out, error="%s: %s" % (step, exc))
            # one employer that left this system must not hide the others: its board waits for the next refresh
        if n:
            for k in ("seen", "stored", "filled"):
                out[k] += n[k]
            if n["left"] and not many:
                return out  # this step is read again in the next turn; what is stored by then is known
            ops.coverage_record(conn, "GLOBAL", sid, step, n["seen"], n["stored"], run_id, "global_remote")
        _finish_steps(conn, sid, run_id, mute + [step])
        mute = []
        todo.pop(0)
    if mute and not answered:
        return dict(out, offline=True, error="no answer from %s" % ", ".join(mute), mute=mute)
    _finish_steps(conn, sid, run_id, mute)
    return dict(out, finished=True)


def _finish_steps(conn, sid, run_id, steps):
    for s in steps:
        ops.source_update(conn, sid, "in_progress", run_id=run_id, query=s, exhausted=True)


def due(conn, run_id, locality):
    """Feeds to read now, the one read longest ago first, at most TURNS_PER_RUN times in a run."""
    ops._revive_due(conn)
    turns = {r["ref"]: r["n"] for r in conn.execute("SELECT ref, count(*) n FROM dispatches WHERE run_id=? AND kind='feed' GROUP BY ref", (run_id,))}
    served = ops._last_served(conn)
    rows = [r for r in conn.execute("SELECT * FROM sources WHERE status IN ('pending','in_progress') AND kind IN ('job_board','employer','ats') ORDER BY seq, id")
            if ops._row_extra(r).get("feed") and ops._in_locality(r, locality) and turns.get(r["id"], 0) < TURNS_PER_RUN]
    return sorted(rows, key=lambda r: served.get(r["id"], ""))


def sweep(ctx, run_id, locality, budget_s=BUDGET_S, clock=time.monotonic):
    """Read the feeds that are due until the time is used. Returns one result per feed that had a turn."""
    if ctx.offline:
        return []
    conn, out = ctx.conn, []
    rows = due(conn, run_id, locality)
    if not rows:
        return out
    judge = Judge(ctx, registry.default_search_terms(ctx.registry_dir, ctx.workspace))
    deadline, owner = clock() + budget_s, "%s:feed" % run_id
    silent = []  # feeds that gave no answer at all: their own fault only when another one does answer
    for row in rows:
        if clock() >= deadline:
            break
        key = ops.source_lock_key(row["id"])
        if not ops.lock_claim(conn, key, LOCK_TTL, owner).get("claimed"):
            continue  # another session is reading it
        try:
            with db.tx(conn):
                conn.execute("INSERT INTO dispatches(run_id,kind,ref,dispatched_at) VALUES(?,?,?,?)", (run_id, "feed", row["id"], db.now_iso()))
            try:
                r = crawl(ctx, run_id, row, judge, deadline, clock)
            except Exception as exc:  # an answer nobody thought of must not stop the run from getting its next unit
                r = {"id": row["id"], "seen": 0, "stored": 0, "filled": 0, "finished": False, "error": "%s: %s" % (type(exc).__name__, exc), "offline": False}
            if r["finished"]:
                ops.source_update(conn, row["id"], "done", note="feed read: %d listings, %d new" % (r["seen"], r["stored"]), run_id=run_id)
            elif r["error"] and not r["offline"]:
                ops.source_update(conn, row["id"], "blocked", note="feed: %s" % _s(r["error"])[:200], run_id=run_id)
        finally:
            ops.lock_release(conn, key, owner)
        out.append(r)
        if r["offline"]:
            silent.append(r)
        if len(silent) >= NETWORK_FAILURES and len(silent) == len(out):
            return out
    if len(silent) < len(out):
        for r in silent:
            r["offline"] = False
            if r.get("mute"):  # only these employers' boards are at fault: left out until the next refresh, so that the feed can finish
                _finish_steps(conn, r["id"], run_id, r["mute"])
                continue
            ops.source_update(conn, r["id"], "blocked", note="feed: %s" % _s(r["error"])[:200], run_id=run_id)
    return out


def line(results):
    """One line for the user, or "" when the sweep changed nothing worth telling."""
    read = [r for r in results if not r["error"]]
    failed = [r["id"] for r in results if r["error"] and not r["offline"]]
    parts = []
    if any(r["seen"] for r in read):
        parts.append("%d site%s read without a browser (%s): %d listings, %d new jobs stored"
                     % (len(read), "" if len(read) == 1 else "s", ", ".join(r["id"] for r in read), sum(r["seen"] for r in results), sum(r["stored"] for r in results)))
    if sum(r["filled"] for r in results):
        parts.append("%d stored jobs got their missing text" % sum(r["filled"] for r in results))
    if failed:
        parts.append("could not be read, tried again on a later day: %s" % ", ".join(failed))
    if any(r["offline"] for r in results):
        parts.append("no network connection")
    return "; ".join(parts)
