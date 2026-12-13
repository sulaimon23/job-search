"""Time zones by IANA name, also on a computer without a time zone database (Windows ships none, and the project installs nothing).

The system database is used when it knows the zone. Otherwise the zone is built from ``registry/timezones.json``: the current rule of every
zone as a POSIX TZ string. It holds no history, which nothing here needs: only present and future offsets are computed.
"""
import io
import struct

from .paths import REPO_ROOT, load_json_file

_rules = None
_cache = {}


def _rule(name):
    global _rules
    if _rules is None:
        _rules = {z: rule for rule, zones in load_json_file(REPO_ROOT / "registry" / "timezones.json")["rules"].items() for z in zones}
    return _rules.get(name)


def _tzif(rule):
    """A minimal TZif (RFC 8536) version 2 file: no transitions, one placeholder type, and the rule in the footer."""
    block = struct.pack(">4sc15x6l", b"TZif", b"2", 0, 0, 0, 0, 1, 4) + struct.pack(">lbb", 0, 0, 0) + b"UTC\0"
    return io.BytesIO(block + block + b"\n" + rule.encode("ascii") + b"\n")


def zone(name):
    """tzinfo for an IANA name. ImportError without the zoneinfo module, KeyError for a name nobody knows, ValueError for a malformed one."""
    from zoneinfo import ZoneInfo  # inside the function: callers handle a Python without it
    try:
        return ZoneInfo(name)
    except (KeyError, OSError):  # ZoneInfoNotFoundError is a KeyError; a folder name ("Europe") is an OSError on some systems
        if name not in _cache:
            rule = _rule(name)
            if rule is None:
                raise KeyError("no time zone named %r" % (name,))
            _cache[name] = ZoneInfo.from_file(_tzif(rule), key=name)
        return _cache[name]
