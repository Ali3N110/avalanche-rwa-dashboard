"""C-Chain reads: day boundaries, contract state at the end of each UTC day, and full Transfer history.

Two independent paths meet here. Path A reads totalSupply() from the contract at every day end. Path B adds up
Transfer logs (Routescan). When they disagree, `repair` finds the exact block and takes its logs from the RPC node:
Routescan is known to miss single blocks (BENJI at 78747741, XMMF at 79050280).
"""
import concurrent.futures as cf
import json
import os
from collections import defaultdict

from . import series as S
from .net import FetchError, http_json, rpc, rpc_batch

RS = "https://api.routescan.io/v2/network/mainnet/evm/43114/etherscan/api"
MULTICALL = "0xcA11bde05977b3631167028862bE2a173976CA11"
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
ZERO = "0x" + "0" * 40
SEL = {"totalSupply": "0x18160ddd", "decimals": "0x313ce567", "symbol": "0x95d89b41", "balanceOf": "0x70a08231",
       "convertToAssets": "0x07a2d13a", "priceLastUpdated": "0x52aaead8", "latestRoundData": "0xfeaf968c",
       "exchangeRate": "0x3ba0b9a9", "totalAssets": "0x01e1d114", "aggregate3": "0x82ad56cb"}
FEEDS = {"USDCUSD": "0xF096872672F44d6EBA71458D74fe67F9a77a23B9", "EURUSD": "0x192f2DBA961Bb0277520C082d6bfa87D5961333E"}


# ---------------------------------------------------------------- ABI
def word(n):
    return hex(int(n))[2:].rjust(64, "0")


def addr_word(a):
    return a[2:].lower().rjust(64, "0")


def addr(topic):
    return "0x" + topic[-40:].lower()


def h2i(h):
    """Hex quantity to int. Routescan writes zero as '0x' in some fields."""
    return int(h, 16) if h not in ("0x", "", None) else 0


def encode_multicall(calls):
    """aggregate3 with allowFailure = true for every (target, calldata)."""
    tail, offs = "", []
    for to, data in calls:
        offs.append(len(calls) * 32 + len(tail) // 2)
        b = data[2:]
        tail += addr_word(to) + word(1) + word(96) + word(len(b) // 2) + b + "0" * (-len(b) % 64)
    return SEL["aggregate3"] + word(32) + word(len(calls)) + "".join(word(o) for o in offs) + tail


def decode_multicall(h):
    b = bytes.fromhex(h[2:])
    num = lambda o: int.from_bytes(b[o:o + 32], "big")  # noqa: E731
    out = []
    for i in range(num(32)):
        p = 64 + num(64 + 32 * i)
        n = num(p + 64)
        out.append(b[p + 96:p + 96 + n] if num(p) and n else None)
    return out


def multicall(calls, block):
    """Results as raw bytes, or None where the contract did not exist or reverted."""
    out = []
    for i in range(0, len(calls), 80):
        out += decode_multicall(rpc("eth_call", [{"to": MULTICALL, "data": encode_multicall(calls[i:i + 80])}, hex(block)]))
    return out


def first_uint(b):
    return None if not b else int.from_bytes(b[:32], "big")


# ---------------------------------------------------------------- day boundaries
def block_ts(n):
    return h2i(rpc("eth_getBlockByNumber", [hex(n), False])["timestamp"])


def update_boundaries(path, start, last_day, log=print):
    """{day: last block of that UTC day}. New days are found by interpolation on block timestamps, then proven."""
    b = _load(path) if os.path.exists(path) else {}
    miss = [d for d in S.day_range(start, last_day) if d not in b]
    if not miss:
        return b
    head = h2i(rpc("eth_blockNumber", []))
    head_ts = block_ts(head)
    for d in miss:
        end = S.day_start_ts(S.add_days(d, 1))
        if head_ts < end:
            raise FetchError(f"chain head is before the end of {d}")
        prev = b.get(S.add_days(d, -1))
        lo, lo_ts = (prev, S.day_start_ts(d) - 1) if prev else (1, S.day_start_ts("2020-09-23"))
        hi, hi_ts = head, head_ts
        while hi - lo > 1:           # invariant: ts(lo) < end <= ts(hi)
            g = lo + int((end - lo_ts) / max(1, hi_ts - lo_ts) * (hi - lo))
            step = max(1, (hi - lo) // 50)
            for m in (g - step, g + step, (lo + hi) // 2):
                m = min(max(m, lo + 1), hi - 1)
                if not lo < m < hi:
                    continue
                t = block_ts(m)
                if t < end:
                    lo, lo_ts = m, t
                else:
                    hi, hi_ts = m, t
        b[d] = lo
        log(f"  day {d} ends at block {lo}")
        _dump_lines(path, b)
    return b


def _load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _dump_lines(path, d):
    """JSON object with one key per line, so a daily commit shows a one-line diff."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write("{\n" + ",\n".join(f"{json.dumps(k)}:{json.dumps(d[k], separators=(',', ':'))}" for k in sorted(d)) + "\n}\n")
    os.replace(tmp, path)


# ---------------------------------------------------------------- state at the end of each day
def reads_for(a):
    """{key: (target, calldata, word index)} needed for one asset at every day end."""
    r = {f"{a['id']}.supply": (a["contract"], SEL["totalSupply"], 0)}
    p = a["price"]
    if p["method"] == "centrifuge_vault":
        r[f"{a['id']}.px"] = (p["vault"], SEL["convertToAssets"] + word(p["share_unit"]), 0)
        r[f"{a['id']}.px_ts"] = (p["vault"], SEL["priceLastUpdated"], 0)
    elif p["method"] == "chainlink":
        r[f"{a['id']}.px"] = (p["feed"], SEL["latestRoundData"], 1)
        r[f"{a['id']}.px_ts"] = (p["feed"], SEL["latestRoundData"], 3)
    elif p["method"] == "opentrade_rate":
        r[f"{a['id']}.px"] = (a["contract"], SEL["exchangeRate"], 0)
        r[f"{a['id']}.assets"] = (a["contract"], SEL["totalAssets"], 0)
    return r


FEED_READS = {}
for _k, _f in FEEDS.items():
    FEED_READS[f"{_k}.px"] = (_f, SEL["latestRoundData"], 1)
    FEED_READS[f"{_k}.px_ts"] = (_f, SEL["latestRoundData"], 3)


def update_state(path, assets, bounds, start, last_day, log=print, workers=2):
    """Read every missing value. A value is None only when the contract call itself failed at that block."""
    st = _load(path) if os.path.exists(path) else {}
    jobs = []
    for d in S.day_range(start, last_day):
        row = st.setdefault(d, {})
        need = dict(FEED_READS)
        for a in assets:
            if a["launch"] <= d:
                need.update(reads_for(a))
        todo = {k: v for k, v in need.items() if k not in row}
        if todo:
            jobs.append((d, todo))

    def one(job):
        d, todo = job
        res = multicall([(t, c) for t, c, _ in todo.values()], bounds[d])
        return d, {k: (None if r is None or len(r) < 32 * (i + 1) else int.from_bytes(r[32 * i:32 * i + 32], "big"))
                   for (k, (_, _, i)), r in zip(todo.items(), res)}
    done = 0
    with cf.ThreadPoolExecutor(workers) as ex:
        for chunk in range(0, len(jobs), 12):
            try:
                for d, vals in ex.map(one, jobs[chunk:chunk + 12]):
                    st[d].update({k: (str(v) if v is not None else None) for k, v in vals.items()})
                    done += 1
            finally:                     # keep what was read, so the next run continues from here
                _dump_lines(path, st)
            log(f"  state: {done}/{len(jobs)} days")
    return st


# ---------------------------------------------------------------- Transfer history
class Events:
    """All Transfer events of one token, kept in a compact JSON file: address and tx tables, one event per line."""

    def __init__(self, path, asset):
        self.path, self.asset = path, asset
        self.to_block, self.rows, self.keys, self.methods, self.repaired = 0, [], set(), {}, []
        if os.path.exists(path):
            j = _load(path)
            self.to_block, self.methods, self.repaired = j["to_block"], j["methods"], j["repaired"]
            A = j["addresses"]
            for bl, ts, li, f, t, v, tx in j["events"]:
                self._add((bl, ts, li, A[f], A[t], int(v), tx))

    def _add(self, row):
        k = (row[6], row[2])
        if k in self.keys:
            return False
        self.keys.add(k)
        self.rows.append(row)
        return True

    def add_logs(self, logs):
        n = 0
        for l in logs:
            if len(l["topics"]) != 3 or l["topics"][0] != TRANSFER:
                continue
            n += self._add((h2i(l["blockNumber"]), h2i(l["timeStamp"]), h2i(l["logIndex"]), addr(l["topics"][1]),
                            addr(l["topics"][2]), h2i(l["data"]), l["transactionHash"]))
        return n

    def fetch(self, to_block):
        """Page through Routescan with a block cursor. Restarts a little before the last seen block."""
        frm, req = max(0, self.to_block - 3000), 0
        while True:
            r = http_json(f"{RS}?module=logs&action=getLogs&address={self.asset['contract']}&topic0={TRANSFER}"
                          f"&fromBlock={frm}&toBlock={to_block}&page=1&offset=1000")
            req += 1
            res = r.get("result")
            if not isinstance(res, list):
                if "No records" in str(r.get("message", "")) + str(res):
                    break
                raise FetchError(f"routescan logs {self.asset['id']}: {str(r)[:160]}")
            new = self.add_logs(res)
            if len(res) < 1000:
                break
            last = max(h2i(l["blockNumber"]) for l in res)
            if last == frm and not new:
                raise FetchError(f"{self.asset['id']}: more than 1,000 logs in block {frm}")
            frm = last
        self.to_block = to_block
        self.rows.sort(key=lambda r: (r[0], r[2]))
        return req

    def add_block_from_rpc(self, block):
        logs = rpc("eth_getLogs", [{"address": self.asset["contract"], "topics": [TRANSFER], "fromBlock": hex(block), "toBlock": hex(block)}])
        ts = hex(block_ts(block))
        n = self.add_logs([{**l, "timeStamp": ts} for l in logs])
        if n:
            self.repaired.append({"block": block, "events": n})
            self.rows.sort(key=lambda r: (r[0], r[2]))
        return n

    def supply_at(self, block):
        s = 0
        for bl, _, _, f, t, v, _ in self.rows:
            if bl > block:
                break
            s += (v if f == ZERO else 0) - (v if t == ZERO else 0)
        return s

    def balances(self, block):
        bal = defaultdict(int)
        for bl, _, _, f, t, v, _ in self.rows:
            if bl > block:
                break
            bal[f] -= v
            bal[t] += v
        bal.pop(ZERO, None)
        return {a: v for a, v in bal.items() if v}

    def update_methods(self):
        """The function called by every transaction that minted or burned. Used to tell event types apart."""
        need = sorted({r[6] for r in self.rows if ZERO in (r[3], r[4])} - set(self.methods))
        for h, t in zip(need, rpc_batch([("eth_getTransactionByHash", [h]) for h in need])):
            self.methods[h] = t["input"][:10]

    def save(self):
        A = sorted({r[3] for r in self.rows} | {r[4] for r in self.rows})
        ix = {a: i for i, a in enumerate(A)}
        ev = ",\n".join(json.dumps([r[0], r[1], r[2], ix[r[3]], ix[r[4]], str(r[5]), r[6]], separators=(",", ":")) for r in self.rows)
        with open(self.path + ".tmp", "w", encoding="utf-8", newline="\n") as f:
            f.write(f'{{"id":{json.dumps(self.asset["id"])},"to_block":{self.to_block},"repaired":{json.dumps(self.repaired)},\n'
                    f'"methods":{json.dumps(dict(sorted(self.methods.items())), separators=(",", ":"))},\n'
                    f'"addresses":{json.dumps(A, separators=(",", ":"))},\n"events":[\n{ev}\n]}}\n')
        os.replace(self.path + ".tmp", self.path)


def _first_bad(lo, hi, bad):
    """Smallest block in (lo, hi] where bad(block) is true, given bad(lo) false and bad(hi) true."""
    while hi - lo > 1:
        m = (lo + hi) // 2
        if bad(m):
            hi = m
        else:
            lo = m
    return hi


def repair(ev, state, bounds, last_day, log=print, limit=20):
    """Find blocks missing from Routescan and add their logs from the RPC node. Supply first, then holder balances."""
    a, key = ev.asset, f"{ev.asset['id']}.supply"
    days = [d for d in S.day_range(a["launch"], last_day)]
    for _ in range(limit):
        bad = next((d for d in days if h2i_dec(state[d].get(key)) != ev.supply_at(bounds[d])), None)
        if bad is None:
            break
        lo = bounds.get(S.add_days(bad, -1)) or bounds[bad] - 90000
        sup = lambda b: first_uint(multicall([(a["contract"], SEL["totalSupply"])], b)[0]) or 0  # noqa: E731
        b = _first_bad(lo, bounds[bad], lambda m: sup(m) != ev.supply_at(m))
        n = ev.add_block_from_rpc(b)
        log(f"  {a['id']}: supply mismatch on {bad}, block {b}, {n} logs added from RPC")
        if not n:
            break
    end = bounds[last_day]
    for _ in range(limit):
        bad = holder_mismatches(ev, end)
        if not bad:
            break
        who = bad[0][0]
        bal = lambda b: first_uint(multicall([(a["contract"], SEL["balanceOf"] + addr_word(who))], b)[0]) or 0  # noqa: E731
        b = _first_bad(ev.rows[0][0] - 1, end, lambda m: bal(m) != ev.balances(m).get(who, 0))
        n = ev.add_block_from_rpc(b)
        log(f"  {a['id']}: balance mismatch for {who}, block {b}, {n} logs added from RPC")
        if not n:
            break


def h2i_dec(v):
    return 0 if v is None else int(v)


def holder_mismatches(ev, block):
    """Every holder rebuilt from logs against balanceOf() at the same block. Returns [(address, logs, chain)]."""
    bal = ev.balances(block)
    who = sorted(bal, key=lambda x: -bal[x])
    res = multicall([(ev.asset["contract"], SEL["balanceOf"] + addr_word(w)) for w in who], block) if who else []
    return [(w, bal[w], first_uint(r) or 0) for w, r in zip(who, res) if (first_uint(r) or 0) != bal[w]]


def code_kind(addresses):
    """{address: 'contract' | 'wallet'}. A delegated wallet (EIP-7702, code 0xef0100...) is still a wallet."""
    r = rpc_batch([("eth_getCode", [a, "latest"]) for a in addresses])
    return {a: ("wallet" if c in ("0x", "") or c.startswith("0xef0100") else "contract") for a, c in zip(addresses, r)}
