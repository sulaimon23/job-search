"""FX conversion to monthly USD with a 24h cache (stale <= 7d allowed)."""
import json
import math
import os
import re
import time
import urllib.request

PERIOD_FACTOR = {"hour": 173.33, "day": 21.67, "week": 52.0 / 12.0, "month": 1.0, "year": 1.0 / 12.0}
PERIOD_ALIASES = {
    "hour": "hour", "hourly": "hour", "hr": "hour", "h": "hour", "per hour": "hour",
    "day": "day", "daily": "day", "week": "week", "weekly": "week", "wk": "week",
    "month": "month", "monthly": "month", "mo": "month", "per month": "month",
    "year": "year", "yearly": "year", "annual": "year", "annually": "year", "yr": "year", "pa": "year", "per year": "year",
}
SYMBOLS = {"$": "USD", "us$": "USD", "usd": "USD", "€": "EUR", "£": "GBP", "₦": "NGN", "¥": "JPY", "₹": "INR", "rs": "INR", "₩": "KRW", "r$": "BRL",
           "a$": "AUD", "au$": "AUD", "c$": "CAD", "ca$": "CAD", "nz$": "NZD", "hk$": "HKD", "s$": "SGD", "₱": "PHP", "₫": "VND", "₺": "TRY", "₪": "ILS",
           "zł": "PLN", "kč": "CZK", "ksh": "KES", "₵": "GHS", "฿": "THB", "₴": "UAH", "rm": "MYR"}
# Approximate USD rates (units per 1 USD), used ONLY when no verified rate can be had (fresh clone, offline, providers down).
# They never decide a job close to the pay floor (rules.APPROX_BAND): a clear pass or clear miss is decided, anything near it is parked.
FALLBACK_RATES = {
    "EUR": 0.92, "GBP": 0.79, "CHF": 0.88, "SEK": 10.5, "NOK": 10.7, "DKK": 6.9, "PLN": 4.0, "CZK": 23.0, "HUF": 365.0, "RON": 4.6, "BGN": 1.8,
    "UAH": 41.0, "TRY": 35.0, "RUB": 90.0, "ISK": 138.0, "CAD": 1.37, "MXN": 18.5, "BRL": 5.5, "ARS": 1000.0, "CLP": 950.0, "COP": 4100.0, "PEN": 3.75,
    "UYU": 41.0, "CRC": 510.0, "AUD": 1.52, "NZD": 1.65, "JPY": 150.0, "KRW": 1400.0, "CNY": 7.2, "HKD": 7.8, "TWD": 32.0, "SGD": 1.34, "MYR": 4.5,
    "THB": 34.0, "IDR": 16000.0, "PHP": 57.0, "VND": 25000.0, "INR": 85.0, "PKR": 280.0, "BDT": 120.0, "LKR": 300.0, "NPR": 135.0,
    "AED": 3.67, "SAR": 3.75, "QAR": 3.64, "KWD": 0.31, "BHD": 0.38, "OMR": 0.38, "ILS": 3.7, "JOD": 0.71, "EGP": 50.0, "MAD": 10.0, "TND": 3.1,
    "NGN": 1550.0, "KES": 129.0, "GHS": 15.0, "ZAR": 18.0, "TZS": 2600.0, "UGX": 3700.0, "RWF": 1400.0, "ETB": 120.0, "XOF": 600.0, "XAF": 600.0,
    "ZMW": 27.0, "MUR": 46.0, "BWP": 13.6, "NAD": 18.0, "DZD": 135.0,
}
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
    if out["monthly_usd"] is None and cur in FALLBACK_RATES:
        # No verifiable rate: an approximate figure is offered separately. monthly_usd stays None, so nothing treats it as verified.
        out["monthly_usd_approx"] = round(local_monthly / FALLBACK_RATES[cur], 2)
    return out


_AMOUNT_JUNK = re.compile(r"[^\d.,'\u2019\u00a0\u202f\s]")


def parse_amount(text):
    """A number from pay text in any common notation, or None: "65.000 €", "65,000", "65 000,50", "1,50,000" (Indian grouping),
    "65'000" (Swiss), "65k", "12 lakh", "1.2 crore", "$1,234.56". Never guesses between two readings that differ."""
    if isinstance(text, bool):
        return None
    if isinstance(text, (int, float)):
        return float(text) if math.isfinite(text) else None
    raw = str(text or "").strip().lower()
    if not raw:
        return None
    mult = 1.0
    m = re.search(r"(\d)\s*(lakhs?|lacs?|lpa|crores?|cr\b|mn\b|millions?|m\b|k\b|thousand)", raw)
    if m:
        w = m.group(2)
        mult = 1e5 if w.startswith(("lakh", "lac", "lpa")) else 1e7 if w.startswith("cr") else 1e6 if w[0] == "m" else 1e3
    num = re.search(r"\d[\d.,'\u2019\u00a0\u202f ]*\d|\d", raw)
    if not num:
        return None
    t = re.sub(r"[ '\u2019\u00a0\u202f]", "", num.group(0))
    if "." in t and "," in t:
        dec = "." if t.rfind(".") > t.rfind(",") else ","
        t = t.replace("," if dec == "." else ".", "").replace(dec, ".")
    elif "," in t:
        parts = t.split(",")
        if len(parts) == 2 and len(parts[1]) != 3:
            t = parts[0] + "." + parts[1]          # 65000,50
        elif all(len(p) in (2, 3) for p in parts[1:]) and len(parts[-1]) == 3:
            t = "".join(parts)                     # 65,000  1,234,567  1,50,000
        else:
            return None
    elif "." in t:
        parts = t.split(".")
        if len(parts) > 2:
            if not all(len(p) == 3 for p in parts[1:]):
                return None
            t = "".join(parts)                     # 1.234.567
        elif len(parts[1]) == 3 and 1 <= len(parts[0]) <= 3 and parts[0] != "0":
            t = "".join(parts)                     # 65.000 is sixty-five thousand, not 65
    try:
        v = float(t) * mult
    except ValueError:
        return None
    return v if math.isfinite(v) and v >= 0 else None
