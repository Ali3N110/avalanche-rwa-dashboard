#!/usr/bin/env python3
"""Recompute every KPI by a second code path and compare with the published kpis.json.

Shares no code with scripts/rwa. It finds the block of each day end with Routescan's time index, reads every contract with
single eth_call requests (the pipeline uses Multicall3), and rebuilds balances, mints, burns and transfers from
Routescan's token transfer list (the pipeline uses raw event logs).

Usage: python scripts/verify_headlines.py [--live]    --live compares with the JSON on the public page
"""
import concurrent.futures as cf
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIVE = "https://ali3n110.github.io/avalanche-rwa-dashboard/data/"
RPC = "https://api.avax.network/ext/bc/C/rpc"
RS = "https://api.routescan.io/v2/network/mainnet/evm/43114/etherscan/api"
NONE = "0x0000000000000000000000000000000000000000"
EURUSD = "0x192f2DBA961Bb0277520C082d6bfa87D5961333E"
HDR = {"User-Agent": "Mozilla/5.0 (rwa-dashboard-verify)", "Content-Type": "application/json", "Accept": "application/json"}


_lock, _at = threading.Lock(), [0.0]


def get(url, body=None, tries=7):
    for i in range(tries):
        with _lock:                               # all threads together: one request in 0.35 s, one in 0.8 s for the RPC node
            _at[0] = max(time.time(), _at[0] + (0.8 if url == RPC else 0.35))
            wait = _at[0] - time.time()
        time.sleep(max(0, wait))
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=json.dumps(body).encode() if body else None, headers=HDR), timeout=90) as r:
                return json.loads(r.read())
        except Exception as e:  # noqa: BLE001
            ra = (e.headers.get("Retry-After") or "") if isinstance(e, urllib.error.HTTPError) and e.code == 429 else ""
            if ra.isdigit() and int(ra) > 120:     # a long block: stop at once instead of asking again
                sys.exit(f"{url.split('?')[0]}: rate limited, retry after {ra} s")
            if i == tries - 1:
                raise
            time.sleep(4 * (i + 1))


MEMO = os.path.join(tempfile.gettempdir(), "rwa_verify_reads.json")   # reads at past blocks never change, so a stopped run can go on
_memo = {}


def rpc(method, params):
    key = json.dumps([method, params])
    if key not in _memo:
        _memo[key] = _rpc(method, params)
    return _memo[key]


def _rpc(method, params):
    for i in range(5):
        j = get(RPC, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        if "result" in j:
            return {"timestamp": j["result"]["timestamp"]} if method == "eth_getBlockByNumber" else j["result"]
        if "revert" in str(j.get("error")).lower():
            return "0x"
        time.sleep(2 * (i + 1))
    raise RuntimeError(j)


def published(name):
    if "--live" in sys.argv:
        return get(LIVE + name + f".json?t={int(time.time())}")
    with open(os.path.join(ROOT, "data", name + ".json"), encoding="utf-8") as f:
        return json.load(f)


def end_block(d):
    """Last block of UTC day d: found by Routescan's time index, proven with two block timestamps on the RPC node."""
    ts = int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp()) + 86400
    for i in range(5):
        r = get(f"{RS}?module=block&action=getblocknobytime&timestamp={ts - 1}&closest=before").get("result")
        if str(r).isdigit():
            break
        time.sleep(2 * (i + 1))
    n = int(r)
    t = lambda k: int(rpc("eth_getBlockByNumber", [hex(k), False])["timestamp"], 16)  # noqa: E731
    while t(n) >= ts:
        n -= 1
    while t(n + 1) < ts:
        n += 1
    return n


def read(to, data, block, slot=0):
    r = rpc("eth_call", [{"to": to, "data": data}, hex(block)])
    return int(r[2 + 64 * slot:66 + 64 * slot], 16) if len(r) >= 66 + 64 * slot else None


def price(a, d, block, closes):
    p = a["price"]
    if p["method"] == "fixed_usd":
        return 1.0
    if p["method"] == "centrifuge_vault":
        return read(p["vault"], "0x07a2d13a" + format(10 ** a["decimals"], "064x"), block) / 1e6
    if p["method"] == "chainlink":
        v = read(p["feed"], "0xfeaf968c", block, 1)
        return v / 1e8 if v else None
    if p["method"] == "opentrade_rate":
        r = read(a["contract"], "0x3ba0b9a9", block) or 0
        return r / 1e18 * (1 if p["currency"] == "USD" else read(EURUSD, "0xfeaf968c", block, 1) / 1e8)
    if p["method"] == "yahoo_close":
        return closes[max(x for x in closes if x <= d.isoformat())]
    raise ValueError(p["method"])


def transfers(a, last):
    """Whole history from the token transfer list, oldest first, paged by block."""
    out, seen, frm = [], defaultdict(int), 0
    while True:
        j = get(f"{RS}?module=account&action=tokentx&contractaddress={a['contract']}&startblock={frm}&endblock={last}&page=1&offset=1000&sort=asc")
        rows = j.get("result") or []
        if not isinstance(rows, list):
            raise RuntimeError(str(j)[:200])
        page = defaultdict(int)
        for t in rows:
            k = (t["hash"], t["from"].lower(), t["to"].lower(), t["value"])
            page[k] += 1
            if page[k] > seen[k]:                 # identical transfers inside one transaction are real, repeated pages are not
                seen[k] += 1
                out.append((int(t["blockNumber"]), int(t["timeStamp"]), k[1], k[2], int(t["value"])))
        if len(rows) < 1000:
            return out
        frm = int(rows[-1]["blockNumber"])


def main():
    reg, k, meta = published("registry"), published("kpis"), published("meta")
    last = date.fromisoformat(meta["last_complete_day"])
    A = [a for a in reg["assets"] if a["in_total"]]
    want = [last, last - timedelta(7), last - timedelta(30)]
    pool = cf.ThreadPoolExecutor(2)
    blocks = dict(zip(want, pool.map(end_block, want)))
    y = get("https://query1.finance.yahoo.com/v8/finance/chart/SECZ?range=1y&interval=1d")["chart"]["result"][0]
    closes = {datetime.fromtimestamp(t, timezone.utc).date().isoformat(): c for t, c in zip(y["timestamp"], y["indicators"]["quote"][0]["close"]) if c}
    tx = {a["id"]: r for a, r in zip(A, pool.map(lambda a: transfers(a, blocks[last]), A))}
    dd = lambda ts: datetime.fromtimestamp(ts, timezone.utc).date()  # noqa: E731

    # prices needed: the three snapshots, and the day before each day with a mint, burn or transfer in the last 60 days
    need = {(a["id"], d) for a in A for d in want}
    for a in A:
        for r in tx[a["id"]]:
            if dd(r[1]) > last - timedelta(60):
                need |= {(a["id"], dd(r[1])), (a["id"], dd(r[1]) - timedelta(1))}
    by = {a["id"]: a for a in A}
    moving = {(i, d) for i, d in need if by[i]["price"]["method"] not in ("fixed_usd", "yahoo_close")}
    extra = sorted({d for _, d in moving} - set(blocks))
    blocks.update(zip(extra, pool.map(end_block, extra)))
    ok = [(i, d) for i, d in sorted(need) if d.isoformat() >= by[i]["launch"]]
    px = dict(zip(ok, pool.map(lambda x: price(by[x[0]], x[1], blocks.get(x[1]), closes), ok)))
    sup = {(a["id"], d): (read(a["contract"], "0x18160ddd", blocks[d]) or 0) / 10 ** a["decimals"] for a in A for d in want}

    val = {(i, d): sup[i, d] * (px.get((i, d)) or 0) for i, d in sup}
    tot = {d: sum(val[a["id"], d] for a in A) for d in want}
    holders = {}
    for d in want:
        who = set()
        for a in A:
            bal = defaultdict(int)
            for b, _, f, t, v in tx[a["id"]]:
                if b <= blocks[d]:
                    bal[f] -= v
                    bal[t] += v
            p = px.get((a["id"], d)) or 0
            who |= {w for w, v in bal.items() if w != NONE and v / 10 ** a["decimals"] * p >= 1}
        holders[d] = len(who)

    def window(n, shift=0):
        fl = mv = 0.0
        hi = last - timedelta(shift)
        lo = hi - timedelta(n - 1)
        for a in A:
            wal = {w.lower() for w in a.get("redemption_wallets", [])}
            for _, ts, f, t, v in tx[a["id"]]:
                d = dd(ts)
                if not lo <= d <= hi:
                    continue
                q = v / 10 ** a["decimals"]
                p1, p0 = px.get((a["id"], d)) or 0, px.get((a["id"], d - timedelta(1)))
                if NONE in (f, t):
                    fl += (1 if f == NONE else -1) * q * (p0 if p0 else p1)
                elif t not in wal and f != t:
                    mv += q * p1
        return fl, mv
    f30, m30 = window(30)
    f7, m7 = window(7)
    fp, mp = window(30, 30)
    big = max(A, key=lambda a: val[a["id"], last])["id"]
    share = {d: max(val[a["id"], d] for a in A) / tot[d] * 100 for d in want}
    n = {d: sum(1 for a in A if val[a["id"], d] >= 1000) for d in want}
    a7, a30 = want[1], want[2]
    pct = lambda x, z: (x / z - 1) * 100  # noqa: E731
    rows = [("Total value", k["value"]["value"], tot[last], .001), ("  7D change %", k["value"]["d7"], pct(tot[last], tot[a7]), .02), ("  30D change %", k["value"]["d30"], pct(tot[last], tot[a30]), .02),
            ("Net issuance 30D", k["net_issuance_30d"]["value"], f30, .1), ("  last 7D", k["net_issuance_30d"]["w7"], f7, .1), ("  prior 30D", k["net_issuance_30d"]["prev"], fp, .1),
            ("Assets above $1,000", k["assets"]["value"], n[last], 0), ("  7D", k["assets"]["d7"], n[last] - n[a7], 0), ("  30D", k["assets"]["d30"], n[last] - n[a30], 0),
            ("Holder addresses", k["holders"]["value"], holders[last], .3), ("  7D", k["holders"]["d7"], holders[last] - holders[a7], None), ("  30D", k["holders"]["d30"], holders[last] - holders[a30], None),
            (f"Largest share % ({big})", k["largest_share"]["value"], share[last], .02), ("  7D pts", k["largest_share"]["d7"], share[last] - share[a7], None), ("  30D pts", k["largest_share"]["d30"], share[last] - share[a30], None),
            ("Moved between holders 30D", k["transfers_30d"]["value"], m30, .1), ("  last 7D", k["transfers_30d"]["w7"], m7, .1), ("  prior 30D", k["transfers_30d"]["prev"], mp, .1)]
    bad = 0
    print(f"day {last}, block {blocks[last]} (pipeline {meta['end_block']})")
    bad += blocks[last] != meta["end_block"]
    for name, pub, again, tol in rows:
        diff = abs(pub - again)
        rel = diff / abs(again) * 100 if again else (0 if diff < 1 else 100)
        good = diff <= (0.011 if "%" in name or "pts" in name else 1.01) or (tol is not None and rel <= tol) or (tol is None and diff <= 1)
        bad += not good
        print(f"{'OK  ' if good else 'DIFF'} {name:32} page {pub:>16,.2f}   direct {again:>16,.2f}   {rel:.4f}%")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    if os.path.exists(MEMO) and time.time() - os.path.getmtime(MEMO) < 6 * 3600:
        with open(MEMO, encoding="utf-8") as f:
            _memo.update(json.load(f))
    try:
        main()
        done = True
    except SystemExit as e:
        done = not isinstance(e.code, str)
        raise
    finally:
        if "done" in globals() and done:
            if os.path.exists(MEMO):
                os.remove(MEMO)
        else:
            with open(MEMO, "w", encoding="utf-8") as f:
                json.dump(dict(_memo), f)
