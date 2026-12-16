"""Plain-HTTP helpers for static job boards that publish schema.org JobPosting JSON-LD (no browser needed).

Stdlib only. Fetches are strictly sequential, and requests to one host are DELAY_S apart (see ``pause``)."""
import gzip
import html as htmlmod
import http.client
import ipaddress
import json
import re
import time
import urllib.error
import urllib.request
import zlib
from urllib.parse import parse_qsl, urldefrag, urljoin, urlsplit, urlunsplit

from .canon import ats_keys

USER_AGENT = "job-search-cli/1.0"
TIMEOUT_S = 20   # one wait for the server
DEADLINE_S = 30  # the whole answer: a server that sends a little at a time never trips TIMEOUT_S
MAX_BYTES = 3 * 1024 * 1024
DELAY_S = 1.0
DEFAULT_CARD_PATTERN = r"^/jobs/[a-z0-9-]+-[0-9a-f]{8}$"
# Applicant tracking systems: the first link to one of these hosts on a board page is the real application form.
ATS_HOSTS = ("ashbyhq.com", "greenhouse.io", "lever.co", "workable.com", "smartrecruiters.com", "myworkdayjobs.com", "recruitee.com",
             "breezy.hr", "teamtailor.com", "bamboohr.com", "jobvite.com", "icims.com", "rippling.com", "pinpointhq.com", "personio.de",
             "personio.com", "dover.com", "gem.com", "comeet.com", "join.com", "paylocity.com", "ultipro.com", "oraclecloud.com")


class FetchError(Exception):
    def __init__(self, msg, status=None):
        Exception.__init__(self, msg)
        self.status = status


_last = {}  # host -> when its last request ended


def _host(url):
    try:
        return (urlsplit(url or "").hostname or "").lower()
    except ValueError:
        return ""


def public_url(url):
    """True for an http(s) address on the public internet: a link taken from a web page must not make us read the local network."""
    if not re.match(r"^https?://", url or "", re.I):
        return False
    host = _host(url)
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return "." in host and not host.endswith((".local", ".localhost", ".internal", ".lan"))


def pause(url, delay=None):
    """Sleep so that requests to the host of ``url`` are at least DELAY_S apart. Other hosts need not wait for it."""
    last = _last.get(_host(url))
    wait = 0 if last is None else last + (DELAY_S if delay is None else delay) - time.monotonic()
    if wait > 0:
        time.sleep(wait)


def _read(resp, cap, deadline):
    """The body, up to ``cap`` + 1 bytes. Raises FetchError when it is not complete by ``deadline``."""
    one = getattr(resp, "read1", None) or resp.read  # read1 returns after one packet; read waits until the buffer is full
    parts, size = [], 0
    while size <= cap:
        if time.monotonic() > deadline:
            raise FetchError("no complete answer within %d s" % DEADLINE_S)
        chunk = one(65536)
        if not chunk:
            break
        parts.append(chunk)
        size += len(chunk)
    return b"".join(parts)[:cap + 1]


def get(url, timeout=None, max_bytes=None, json_body=None):
    """GET ``url`` (POST when ``json_body`` is given) and return the decoded text. Raises FetchError (``status`` set for HTTP errors)."""
    if not re.match(r"^https?://", url or "", re.I):
        raise FetchError("not an http(s) URL: %r" % (url,))
    cap = MAX_BYTES if max_bytes is None else max_bytes
    headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8", "Accept-Encoding": "gzip, deflate"}
    data = None
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    deadline = time.monotonic() + DEADLINE_S
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S if timeout is None else timeout) as resp:
            raw = _read(resp, cap, deadline)
            enc = (resp.headers.get("Content-Encoding") or "").lower()
            charset = resp.headers.get_content_charset() or "utf-8"
    except urllib.error.HTTPError as exc:
        raise FetchError("HTTP %s for %s" % (exc.code, url), exc.code)
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:  # HTTPException: the server hung up half way
        raise FetchError("%s: %s" % (type(exc).__name__, exc))
    finally:
        _last[_host(url)] = time.monotonic()
    if len(raw) > cap:
        raise FetchError("response larger than %d bytes: %s" % (cap, url))
    try:
        if "gzip" in enc or raw[:2] == b"\x1f\x8b":
            raw = _bounded(gzip.decompress, raw, cap)
        elif "deflate" in enc:
            raw = _bounded(zlib.decompress, raw, cap)
    except (OSError, EOFError, zlib.error) as exc:
        raise FetchError("cannot decompress %s: %s" % (url, exc))
    return raw.decode(charset, "replace")


def _bounded(fn, raw, cap):
    out = fn(raw)
    if len(out) > cap * 4:
        raise FetchError("decompressed response too large")
    return out


DESCRIPTION_MAX = 12000  # place and visa wording is often in the last paragraph


def plain_text(html, limit=DESCRIPTION_MAX):
    """A JobPosting description (HTML) as plain text: block tags become line breaks, entities are decoded, trimmed to ``limit``."""
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", str(html or ""))
    text = re.sub(r"(?i)<\s*(br|/p|/div|/li|/h[1-6]|/tr)\b[^>]*>", "\n", text)
    text = htmlmod.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"[ \t\r\f\v\u00a0]+", " ", text)
    text = re.sub(r" ?\n[ \n]*", "\n", text).strip()
    return text[:limit]


# ---------------------------------------------------------------- JSON-LD
_LD_RX = re.compile(r"<script\b[^>]*\btype\s*=\s*[\"']?application/ld\+json[\"']?[^>]*>(.*?)</script>", re.I | re.S)


def _load_tolerant(text):
    text = text.strip()
    if text.startswith("<!--"):
        text = re.sub(r"^<!--|-->$", "", text).strip()
    for cand in (text, re.sub(r",\s*([}\]])", r"\1", text)):  # a trailing comma is the usual hand-written slip
        try:
            return json.loads(cand, strict=False)
        except ValueError:
            continue
    return None


def _flatten(node, out, depth=0):
    if depth > 6:
        return
    if isinstance(node, list):
        for x in node:
            _flatten(x, out, depth + 1)
    elif isinstance(node, dict):
        out.append(node)
        for key in ("@graph", "mainEntity", "itemListElement", "item"):
            if key in node:
                _flatten(node[key], out, depth + 1)


def _is_job(d):
    t = d.get("@type")
    return (t == "JobPosting") if isinstance(t, str) else (isinstance(t, list) and "JobPosting" in t)


def parse_jsonld_jobposting(html):
    """The first schema.org JobPosting in the page's ld+json blocks (handles @graph, lists, malformed blocks), else None."""
    for m in _LD_RX.finditer(html or ""):
        data = _load_tolerant(m.group(1))
        if data is None and "&quot;" in m.group(1):
            data = _load_tolerant(htmlmod.unescape(m.group(1)))
        if data is None:
            continue
        nodes = []
        _flatten(data, nodes)
        for n in nodes:
            if _is_job(n):
                return n
    return None


# ---------------------------------------------------------------- links
_HREF_RX = re.compile(r"""<a\b[^>]*?\bhref\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.I | re.S)


def _hrefs(html):
    for m in _HREF_RX.finditer(html or ""):
        h = htmlmod.unescape((m.group(1) if m.group(1) is not None else m.group(2)) or "").strip()
        if h:
            yield h


def extract_card_links(html, base, pattern=DEFAULT_CARD_PATTERN):
    """Absolute, query-less, de-duplicated card URLs (page order) on ``base``'s host whose path matches ``pattern``."""
    rx = re.compile(pattern)
    host = urlsplit(base).netloc.lower()
    out, seen = [], set()
    for h in _hrefs(html):
        u = urlsplit(urljoin(base, urldefrag(h)[0]))
        if u.scheme not in ("http", "https") or u.netloc.lower() != host or not rx.search(u.path):
            continue
        url = urlunsplit((u.scheme, u.netloc.lower(), u.path.rstrip("/") or "/", "", ""))
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def _ats_host(host):
    host = host.lower()
    return any(host == a or host.endswith("." + a) for a in ATS_HOSTS)


_ID_SEGMENT_RX = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-|\d{5,}|^[0-9a-z]*\d[0-9a-z]*$", re.I)


def _vacancy_specific(url):
    """A known ATS identity, or a path whose last segment carries an id (uuid, 5+ digits, a code with a digit)."""
    if ats_keys(url):
        return True
    segs = [x for x in urlsplit(url).path.split("/") if x]
    return len(segs) >= 2 and any(_ID_SEGMENT_RX.search(seg) for seg in segs[1:])


def extract_apply_url(html, posting=None, page_url=None):
    """The direct application link: the first vacancy-specific link to a known ATS host (a company-root ATS page such as
    ``jobs.lever.co/acme`` names no vacancy and is ignored), else the first deeper ATS link, else the JobPosting ``url`` when it is off
    the board, else None."""
    ats = []
    for h in _hrefs(html):
        u = urlsplit(h)
        if u.scheme in ("http", "https") and _ats_host(u.netloc):
            ats.append(h)
    for h in ats:
        if _vacancy_specific(h):
            return h
    for h in ats:
        if len([x for x in urlsplit(h).path.split("/") if x]) >= 2:
            return h
    if isinstance(posting, dict):
        own = urlsplit(page_url).netloc.lower() if page_url else ""
        url = posting.get("url")
        if isinstance(url, str) and re.match(r"^https?://", url) and urlsplit(url).netloc.lower() != own:
            return url
    return None


def next_page_url(html, current_url):
    """Smallest ``?page=N`` link on the same path with N greater than the current page, else None."""
    cur = urlsplit(current_url)
    pg0 = dict(parse_qsl(cur.query)).get("page", "0")
    now = int(pg0) if pg0.isdigit() else 0
    best = None
    for h in _hrefs(html):
        u = urlsplit(urljoin(current_url, h))
        if u.netloc.lower() != cur.netloc.lower() or u.path.rstrip("/") != cur.path.rstrip("/"):
            continue
        pg = dict(parse_qsl(u.query)).get("page", "")
        if pg.isdigit() and int(pg) > now and (best is None or int(pg) < best[0]):
            best = (int(pg), urlunsplit((u.scheme, u.netloc, u.path, u.query, "")))
    return best[1] if best else None
