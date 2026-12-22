"""USD price of one token at the end of each UTC day. No price source means no USD value, never a guess."""
import json
import os
from datetime import datetime, timezone

from . import series as S
from .net import FetchError, http_json

MAX_AGE_DAYS = {"centrifuge_vault": 7, "chainlink": 5, "yahoo_close": 5, "fx": 4}


def update_closes(path, ticker, first_day, last_day):
    """Daily NYSE closes from Yahoo Finance (unofficial). Returns ({day: close}, problem or None).

    Cached closes are never rewritten: a difference above 0.5% (a split, or a bad reply) is reported as a problem.
    """
    have = json.load(open(path)) if os.path.exists(path) else {}
    try:
        p1 = S.day_start_ts(max(first_day, S.add_days(max(have), -10)) if have else first_day)
        p2 = S.day_start_ts(S.add_days(last_day, 1))
        r = http_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?period1={p1}&period2={p2}&interval=1d", tries=4)
        r = r["chart"]["result"][0]
        new = {S.utc_day(t): c for t, c in zip(r["timestamp"], r["indicators"]["quote"][0]["close"]) if c}
    except (FetchError, KeyError, TypeError, IndexError) as e:
        return have, f"Yahoo Finance could not be read this run ({type(e).__name__}); cached closes used"
    diff = [d for d in new if d in have and abs(new[d] / have[d] - 1) > 0.005]
    if diff:
        return have, f"closes changed for past days: {diff[:3]}"
    have.update({d: round(c, 6) for d, c in new.items() if d <= last_day and d not in have})
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(dict(sorted(have.items())), f, indent=0)
    return have, None


def carry(closes, day):
    """Last close on or before `day`, and its age in days."""
    ds = [d for d in closes if d <= day]
    if not ds:
        return None, None
    d = max(ds)
    return closes[d], (datetime.fromisoformat(day) - datetime.fromisoformat(d)).days


def _i(row, k):
    v = row.get(k)
    return None if v is None else int(v)


def _age(ts, day):
    return (S.day_start_ts(S.add_days(day, 1)) - ts) / 86400 if ts else None


def feed(row, name):
    """A Chainlink feed with 8 decimals read at the day end."""
    v = _i(row, f"{name}.px")
    return v / 1e8 if v else None


def price_series(asset, state, days, closes):
    """({day: price or None}, {day: age of the price in days})"""
    m, p = asset["price"]["method"], asset["price"]
    out, age = {}, {}
    for d in days:
        row, v, g = state[d], None, 0.0
        if m == "fixed_usd":
            v = p["value"]
        elif m == "centrifuge_vault":
            r = _i(row, f"{asset['id']}.px")
            v, g = (r / 1e6 if r else None), _age(_i(row, f"{asset['id']}.px_ts"), d)
        elif m == "chainlink":
            r = _i(row, f"{asset['id']}.px")
            v, g = (r / 10 ** p["feed_decimals"] if r else None), _age(_i(row, f"{asset['id']}.px_ts"), d)
        elif m == "opentrade_rate":
            r = _i(row, f"{asset['id']}.px")
            fx = 1.0 if p["currency"] == "USD" else feed(row, "EURUSD")
            v = r / 1e18 * fx if r and fx else None
        elif m == "yahoo_close":
            v, g = carry(closes, d)
        out[d], age[d] = v, g
    return out, age


def now_utc():
    return datetime.now(timezone.utc)
