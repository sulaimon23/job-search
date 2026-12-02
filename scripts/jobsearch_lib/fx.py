"""FX conversion to monthly USD with a 24h cache (stale <= 7d allowed)."""
import json
import math
import os
import time
import urllib.request

PERIOD_FACTOR = {"hour": 173.33, "day": 21.67, "week": 52.0 / 12.0, "month": 1.0, "year": 1.0 / 12.0}
PERIOD_ALIASES = {
    "hour": "hour", "hourly": "hour", "hr": "hour", "h": "hour", "per hour": "hour",
    "day": "day", "daily": "day", "week": "week", "weekly": "week", "wk": "week",
    "month": "month", "monthly": "month", "mo": "month", "per month": "month",
    "year": "year", "yearly": "year", "annual": "year", "annually": "year", "yr": "year", "pa": "year", "per year": "year",
}
SYMBOLS = {"$": "USD", "us$": "USD", "usd": "USD", "€": "EUR", "£": "GBP", "₦": "NGN", "¥": "JPY"}
FRESH_SECONDS = 24 * 3600
STALE_SECONDS = 7 * 24 * 3600
URLS = [
    ("open.er-api.com", "https://open.er-api.com/v6/latest/USD"),
    ("frankfurter.app", "https://api.frankfurter.app/latest?from=USD"),
]


def norm_period(p):
    return PERIOD_ALIASES.get(str(p or "").strip().lower())


def norm_currency(c):
    s = str(c or "").strip()
    if not s:
        return ""
    if s.lower() in SYMBOLS:
        return SYMBOLS[s.lower()]
    return s.upper()


def monthly_local(amount, period):
    return float(amount) * PERIOD_FACTOR[period]


def _cache_path(state_dir):
    return os.path.join(str(state_dir), "fx-cache.json")


def _load_cache(state_dir):
    try:
        with open(_cache_path(state_dir), "r", encoding="utf-8") as fh:
            c = json.load(fh)
        if isinstance(c, dict) and isinstance(c.get("rates"), dict) and c.get("fetched_at"):
            float(c["fetched_at"])
            for k, v in c["rates"].items():  # a corrupt cache is treated as absent, never an internal error
                if isinstance(v, bool) or not math.isfinite(float(v)):
                    return None
            return c
    except (OSError, ValueError, TypeError, OverflowError):
        pass
    return None


def _save_cache(state_dir, cache):
    path = _cache_path(state_dir)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cache, fh)
    os.replace(tmp, path)


def _fetch():
    last = None
    for name, url in URLS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "job-search/1.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            rates = data.get("rates")
            if isinstance(rates, dict) and rates:
                rates = {k.upper(): float(v) for k, v in rates.items()}
                rates["USD"] = 1.0
                date = data.get("date") or data.get("time_last_update_utc") or ""
                return {"rates": rates, "source": name, "date": str(date)}
        except Exception as exc:  # network/parse failures fall through to next provider
            last = exc
    raise RuntimeError("fx fetch failed: %s" % (last,))


def get_rate(currency, state_dir, offline=False, rates=None, now=None):
    """Return dict(rate, source, date, verified, stale). rate = units of currency per 1 USD."""
    cur = norm_currency(currency)
    if cur == "USD":
        return {"rate": 1.0, "source": "usd", "date": "", "verified": True, "stale": False}
    if rates and cur in {k.upper() for k in rates}:
        r = {k.upper(): v for k, v in rates.items()}[cur]
        return {"rate": float(r), "source": "injected", "date": "", "verified": True, "stale": False}
    now = time.time() if now is None else now
    cache = _load_cache(state_dir)
    if cache:
        age = now - float(cache["fetched_at"])
        if age <= FRESH_SECONDS and cur in cache["rates"]:
            return {"rate": float(cache["rates"][cur]), "source": cache.get("source", "cache"), "date": cache.get("date", ""),
                    "verified": True, "stale": False}
    if not offline:
        try:
            fresh = _fetch()
            fresh["fetched_at"] = now
            _save_cache(state_dir, fresh)
            if cur in fresh["rates"]:
                return {"rate": fresh["rates"][cur], "source": fresh["source"], "date": fresh["date"], "verified": True, "stale": False}
            return {"rate": None, "source": fresh["source"], "date": fresh["date"], "verified": False, "stale": False,
                    "error": "currency %s not in rate table" % cur}
        except RuntimeError:
            pass
    if cache and cur in cache["rates"] and (now - float(cache["fetched_at"])) <= STALE_SECONDS:
        return {"rate": float(cache["rates"][cur]), "source": cache.get("source", "cache"), "date": cache.get("date", ""),
                "verified": True, "stale": True}
    return {"rate": None, "source": "none", "date": "", "verified": False, "stale": False, "error": "no verifiable rate for %s" % cur}


def convert(amount, currency, period, state_dir, offline=False, rates=None, now=None):
    """Convert an amount per period to monthly USD. monthly_usd is None when unverifiable."""
    per = norm_period(period)
    cur = norm_currency(currency)
    out = {"amount": amount, "currency": cur, "period": per, "monthly_usd": None, "rate": None, "rate_source": None,
           "rate_date": None, "verified": False, "stale": False}
    if per is None or not cur or amount is None:
        out["error"] = "amount, currency and a valid period (hour/day/week/month/year) are required"
        return out
    try:
        local_monthly = monthly_local(amount, per)
    except (TypeError, ValueError):
        out["error"] = "amount is not numeric"
        return out
    if isinstance(amount, bool) or not math.isfinite(local_monthly) or local_monthly <= 0:
        out["error"] = "amount must be a finite positive number"
        return out
    r = get_rate(cur, state_dir, offline=offline, rates=rates, now=now)
    out.update({"rate": r["rate"], "rate_source": r["source"], "rate_date": r["date"], "verified": r["verified"], "stale": r["stale"]})
    if r.get("error"):
        out["error"] = r["error"]
    rate = r["rate"]
    if r["verified"] and isinstance(rate, (int, float)) and math.isfinite(rate) and rate > 0:
        out["monthly_usd"] = round(local_monthly / rate, 2)
    elif r["verified"]:
        out.update({"verified": False, "error": "rate %r for %s is not a finite positive number" % (rate, cur)})
    out["monthly_local"] = round(local_monthly, 2)
    return out
