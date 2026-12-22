"""Fetch, derive, validate, then atomically publish to /data.

Nothing published in /data changes unless every hard check passes. data/health.json is always written, so the
page can say that the last refresh failed and which data it still shows.
"""
import csv
import json
import os
import shutil
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone

from . import chain as C, model as M, prices as P, series as S
from .net import FetchError, http_json
from .validate import Report

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA = os.path.join(ROOT, "data")
CACHE = os.path.join(DATA, "cache")
FILES = ("meta", "kpis", "findings", "market", "buidl", "assets", "events", "concentration", "usage", "arrivals")
START = "2024-09-03"          # first mint of the oldest tracked token (XTBT)
SNAP = ("date", "contract_held_usd", "wallet_held_usd")
LISTED_USD = 250_000          # smallest mint or burn in the published event list
SMALL_USD = 1_000             # assets below this are tracked but not counted as active


def log(*a):
    print(*a, flush=True)


def r0(x):
    return None if x is None else int(round(x))


def build(now=None):
    now = now or datetime.now(timezone.utc)
    lcd = S.last_complete_day(now)
    rep = Report(lcd)
    with open(os.path.join(DATA, "registry.json"), encoding="utf-8") as f:
        reg = json.load(f)
    assets = reg["assets"]
    counted = [a for a in assets if a["in_total"]]
    days = S.day_range(START, lcd)
    labels = {x["address"].lower(): x for x in reg["labels"]}

    log("day boundaries")
    bounds = C.update_boundaries(os.path.join(CACHE, "day_end_blocks.json"), S.add_days(START, -1), lcd, log)
    end = bounds[lcd]

    log("transfer history")
    evs, requests = {}, 0
    for a in assets:
        ev = C.Events(os.path.join(CACHE, "events", a["id"] + ".json"), a)
        requests += ev.fetch(end)
        evs[a["id"]] = ev
    log(f"  {requests} requests, {sum(len(e.rows) for e in evs.values())} events")

    log("contract state at each day end")
    state = C.update_state(os.path.join(CACHE, "daily_state.json"), assets, bounds, START, lcd, log)

    # ================================================================ supply: two independent paths
    dec = {a["id"]: 10 ** a["decimals"] for a in assets}
    meta_calls = C.multicall([(a["contract"], C.SEL[s]) for a in assets for s in ("decimals", "symbol")], end)
    bad_dec, bad_sym = [], []
    for i, a in enumerate(assets):
        d_, s_ = C.first_uint(meta_calls[2 * i]), _text(meta_calls[2 * i + 1])
        if d_ != a["decimals"]:
            bad_dec.append(f"{a['id']}: {d_}")
        if s_ != a["symbol"]:
            bad_sym.append(f"{a['id']}: {s_}")
    rep.require("decimals", "Decimals read from every contract match the registry", not bad_dec, str(bad_dec))
    rep.require("symbols", "Symbol read from every contract matches the registry", not bad_sym, str(bad_sym))
    repaired = {}
    for a in assets:
        ev = evs[a["id"]]
        C.repair(ev, state, bounds, lcd, log)
        if a.get("classify"):
            ev.update_methods()
        ev.save()
        if ev.repaired:
            repaired[a["id"]] = ev.repaired
        ad = [d for d in days if d >= a["launch"]]
        miss = [d for d in ad if state[d].get(f"{a['id']}.supply") is None]
        diff = _supply_diffs(ev, state, bounds, ad)
        rep.require(f"supply_{a['id']}", f"{a['symbol']}: totalSupply() equals mints minus burns, to the last unit, on all {len(ad)} days",
                    not diff and not miss, f"diff={diff[:3]} missing={miss[:3]}")
        hm = C.holder_mismatches(ev, end)
        bal = ev.balances(end)
        neg = [x for x, v in bal.items() if v < 0]
        rep.require(f"holders_{a['id']}", f"{a['symbol']}: {len(bal)} holder balances rebuilt from logs equal balanceOf(), and add up to supply",
                    not hm and not neg and sum(bal.values()) == C.h2i_dec(state[lcd][f"{a['id']}.supply"]), f"mismatch={hm[:3]} negative={neg[:3]}")
        first = S.utc_day(ev.rows[0][1]) if ev.rows else None
        rep.require(f"launch_{a['id']}", f"{a['symbol']}: launch date in the registry equals the first transfer", first == a["launch"], f"first={first}")

    # ================================================================ prices
    log("prices")
    closes, problems = {}, []
    for a in assets:
        if a["price"]["method"] == "yahoo_close":
            c, prob = P.update_closes(os.path.join(CACHE, f"close_{a['price']['ticker']}.json"), a["price"]["ticker"], a["launch"], lcd)
            closes[a["id"]] = c
            if prob:
                rep.skipped(f"close_{a['id']}", f"{a['symbol']}: daily close source", prob)
                problems.append(prob)
            rep.require(f"close_revised_{a['id']}", f"{a['symbol']}: past closes were not revised by the source", not (prob or "").startswith("closes changed"), prob or "")
    usdc = {d: P.feed(state[d], "USDCUSD") for d in days}
    eur = {d: P.feed(state[d], "EURUSD") for d in days}
    off = [(d, v) for d, v in usdc.items() if v is None or abs(v - 1) > 0.01]
    rep.require("usdc_peg", "Chainlink USDC/USD is within 1% of $1 on every day (basis for counting USDC at $1)", not off, str(off[:3]))
    for f in ("USDCUSD", "EURUSD"):
        age = (S.day_start_ts(S.add_days(lcd, 1)) - int(state[lcd][f"{f}.px_ts"])) / 86400
        rep.require(f"fresh_{f}", f"Chainlink {f[:3 if f[0] == 'E' else 4]}/USD was updated within {P.MAX_AGE_DAYS['fx']} days", age <= P.MAX_AGE_DAYS["fx"], f"{age:.1f} days")

    Sx, Px, V = {}, {}, {}
    unpriced, stale, moves = {}, [], []
    for a in counted:
        i = a["id"]
        ad = [d for d in days if d >= a["launch"]]
        Sx[i] = {d: C.h2i_dec(state[d][f"{i}.supply"]) / dec[i] for d in ad}
        px, age = P.price_series(a, state, ad, closes.get(i, {}))
        lim = P.MAX_AGE_DAYS.get(a["price"]["method"])
        if Sx[i][lcd] > 0 and (px[lcd] is None or (lim and (age[lcd] is None or age[lcd] > lim))):
            stale.append(f"{i}: price {px[lcd]}, age {age[lcd]}")
        Px[i] = px
        V[i] = {d: (Sx[i][d] * px[d] if px[d] is not None else (0.0 if Sx[i][d] == 0 else None)) for d in ad}
        u = [d for d in ad if V[i][d] is None]
        if u:
            unpriced[i] = [u[0], u[-1], len(u)]
        if a["category"] != "equity":
            for p, q in zip(ad, ad[1:]):
                if px[p] and px[q] and abs(px[q] / px[p] - 1) > 0.02 and Sx[i][p] > 0 and Sx[i][q] > 0:
                    moves.append((i, q, round(px[p], 5), round(px[q], 5)))
    rep.require("stale_prices", "Every counted asset has a price that is recent enough for its source", not stale, str(stale))

    # vault value read two ways: exchangeRate x supply, and totalAssets()
    worst = (0, "")
    for a in counted:
        if a["price"]["method"] == "opentrade_rate":
            s, ta, rate = (C.h2i_dec(state[lcd].get(f"{a['id']}.{k}")) for k in ("supply", "assets", "px"))
            if s:
                worst = max(worst, (abs(s * rate / 1e18 / ta - 1) * 100 if ta else 100.0, a["id"]))
    rep.require("vault_assets", "OpenTrade vaults: exchangeRate() x supply equals totalAssets() within 0.1%", worst[0] <= 0.1, f"worst {worst[1]} {worst[0]:.4f}%")

    # ================================================================ daily flow versus price
    cats, groups = list(reg["categories"]), list(reg["groups"])
    COLS = ["value", "flow", "price", "coverage", "mints", "burns", "transfers"]
    scopes = ["all"] + cats
    zero = lambda: {d: 0.0 for d in days}  # noqa: E731
    mk = {s: {**{c: zero() for c in COLS}, **{f"c_{c}": zero() for c in cats}, **{f"g_{g}": zero() for g in groups}, **{f"n_{g}": zero() for g in groups}} for s in scopes}
    token_flow = {}
    listed, redemptions = [], zero()
    resets = []
    for a in assets:
        i, ev = a["id"], evs[a["id"]]
        in_day = defaultdict(lambda: [0, 0, 0, 0])      # minted, burned, transferred, to redemption wallets (raw units)
        wallets = {w.lower() for w in a.get("redemption_wallets", [])}
        rows_by_day = defaultdict(list)
        for bl, ts, li, f, t, v, tx in ev.rows:
            d = S.utc_day(ts)
            z = in_day[d]
            if f == C.ZERO:
                z[0] += v
            elif t == C.ZERO:
                z[1] += v
            elif t in wallets:
                z[3] += v
            elif f != t:
                z[2] += v
            rows_by_day[d].append((f, t, v, tx))
        token_flow[i] = {d: (z[0] - z[1]) / dec[i] for d, z in in_day.items()}
        if not a["in_total"]:
            continue
        prev = None
        for d in days:
            if d < a["launch"]:
                continue
            s1, p1 = Sx[i][d], Px[i][d]
            s0, p0 = (Sx[i][prev], Px[i][prev]) if prev else (0.0, None)
            m, b, tr, rd = (x / dec[i] for x in in_day.get(d, (0, 0, 0, 0)))
            reset = a["price"]["method"] == "opentrade_rate" and bool(p0 and p1 and p1 / p0 < 0.995 and m and b and s0)
            if reset:
                resets.append((i, d))
            fl, pe, cov, pm, pb = M.split_day(s0, s1, p0, p1, m, b, reset)
            px_t = p1 if p1 is not None else (p0 or 0.0)
            vals = {"value": V[i][d] or 0.0, "flow": fl, "price": pe, "coverage": cov, "mints": m * pm if pm else 0.0,
                    "burns": -b * pb if pb else 0.0, "transfers": tr * px_t}
            redemptions[d] += rd * px_t
            for s in ("all", a["category"]):
                for c, x in vals.items():
                    mk[s][c][d] += x
                mk[s][f"c_{a['category']}"][d] += vals["value"]
                mk[s][f"g_{a['group']}"][d] += vals["value"]
                mk[s][f"n_{a['group']}"][d] += fl
            for f, t, v, tx in rows_by_day.get(d, []):
                if C.ZERO in (f, t):
                    pu = pm if f == C.ZERO else pb
                    x = v / dec[i]
                    if pu and x * pu >= LISTED_USD:
                        listed.append({"date": d, "id": i, "category": a["category"], "side": "mint" if f == C.ZERO else "burn",
                                       "kind": M.kind(a, f, t, ev.methods.get(tx)), "tokens": round(x, 2), "usd": r0(x * pu), "tx": tx, "address": t if f == C.ZERO else f})
            prev = d
    listed.sort(key=lambda e: (e["date"], e["usd"]), reverse=True)

    allm = mk["all"]
    tot = allm["value"]
    # ---------------------------------------------------------------- hard checks on the totals
    gap = max(abs(sum(mk[c]["value"][d] for c in cats) - tot[d]) for d in days)
    rep.require("category_total", "Category totals add up to the overall total on every day", gap < 1, f"largest gap ${gap:.4f}")
    gap = max(abs(sum(allm[f"g_{g}"][d] for g in groups) - tot[d]) for d in days)
    rep.require("issuer_total", "Issuer totals add up to the overall total on every day", gap < 1, f"largest gap ${gap:.4f}")
    gap = max(abs((tot[d] - tot[p]) - (allm["flow"][d] + allm["price"][d] + allm["coverage"][d])) for p, d in zip(days, days[1:]))
    rep.require("flow_identity", "Issuance, price change and coverage change add up to the change in value on every day", gap < 1, f"largest gap ${gap:.4f}")
    gap = max(abs(allm["mints"][d] + allm["burns"][d] - allm["flow"][d]) for d in days)
    rep.require("mint_burn_flow", "Mints minus burns equals net issuance on every day", gap < 1, f"largest gap ${gap:.4f}")
    miss = [d for d in days if d not in state or f"{counted[0]['id']}.supply" not in state[d] and d >= counted[0]["launch"]]
    rep.require("missing_days", f"No missing day from {START} to {lcd}", not miss, str(miss[:3]))
    rep.sanity_nonneg("total_value", tot)
    rep.flag_jumps("total_value", {d: v for d, v in tot.items() if v > 1e6})
    recent = [m for m in moves if m[1] >= S.add_days(lcd, -30) and (m[0], m[1]) not in resets]
    rep.require("price_moves", "No fund price moved more than 2% in one day in the last 30 days (new vault terms excluded)", not recent, str(recent[:3]))
    if [m for m in moves if m not in recent and (m[0], m[1]) not in resets]:
        rep._add("price_moves_old", "Fund price moves above 2% in one day, older than 30 days", "warn", detail=str([m for m in moves if m not in recent and (m[0], m[1]) not in resets][:6]))

    log("cross-check: DefiLlama")
    try:
        g = http_json("https://api.llama.fi/protocol/grove-finance", tries=3)["chainTvls"]["Avalanche"]
        ll = {S.utc_day(t["date"]): t["tokens"].get("JAAA") for t in g["tokensInUsd"]}
        # DefiLlama stamps a day at its start, so its value for the next date is the state at our day end.
        w = [d for d in S.day_range(S.add_days(lcd, -29), lcd) if ll.get(S.add_days(d, 1))]
        rep.compare_series("jaaa_llama", "JAAA value: contract supply x vault price vs DefiLlama's Grove adapter, last 30 days", V["JAAA"],
                           {d: ll[S.add_days(d, 1)] for d in w}, w, tol_pct=1.0, hard=False)
    except (FetchError, KeyError, TypeError) as e:
        rep.skipped("jaaa_llama", "JAAA value vs DefiLlama's Grove adapter", str(e)[:100])

    # ================================================================ per-asset table and holders
    log("holders")
    d7, d30 = S.add_days(lcd, -7), S.add_days(lcd, -30)
    bal_now = {a["id"]: evs[a["id"]].balances(end) for a in assets}
    everyone = sorted({w for b in bal_now.values() for w, v in b.items() if v > 0})
    code = C.code_kind(everyone)
    rows = []
    for a in assets:
        i, ev, b = a["id"], evs[a["id"]], bal_now[a["id"]]
        sup = C.h2i_dec(state[lcd][f"{i}.supply"]) / dec[i]
        px = Px[i][lcd] if a["in_total"] else None
        top = sorted(((w, v) for w, v in b.items() if v > 0), key=lambda x: -x[1])
        lt = [r for r in ev.rows if C.ZERO not in (r[3], r[4])]
        net = lambda n: sum(token_flow[i].get(d, 0.0) for d in S.day_range(S.add_days(lcd, -(n - 1)), lcd))  # noqa: E731,B023
        usd_net = lambda n: r0(sum(_asset_flow(a, Sx, Px, token_flow, in_total=True, d=d) for d in S.day_range(S.add_days(lcd, -(n - 1)), lcd))) if a["in_total"] else None  # noqa: E731,B023
        rows.append({
            "id": i, "symbol": a["symbol"], "name": a["name"], "issuer": a["issuer"], "category": a["category"], "contract": a["contract"],
            "in_total": a["in_total"], "verification": a["verification"], "supply": round(sup, 6), "price": None if px is None else round(px, 6),
            "value": r0(V[i][lcd]) if a["in_total"] else None, "active": bool(a["in_total"] and (V[i][lcd] or 0) >= SMALL_USD),
            "net_7d_tokens": round(net(7), 4), "net_30d_tokens": round(net(30), 4), "net_7d_usd": usd_net(7), "net_30d_usd": usd_net(30),
            "holders": len(top), "top1": _r(M.top_share(b, 1)), "top5": _r(M.top_share(b, 5)), "top10": _r(M.top_share(b, 10)),
            "last_transfer": S.utc_day(lt[-1][1]) if lt else None, "launch": a["launch"], "mechanics": a["mechanics"], "price_basis": a["price"]["basis"],
            "contract_held_pct": _r(sum(v for w, v in top if code[w] == "contract") / sum(v for _, v in top) * 100) if top else None,
            "top_holders": [{"address": w, "pct": _r(v / sum(x for _, x in top) * 100), "kind": code[w], "label": (labels.get(w) or {}).get("label"),
                             "source": (labels.get(w) or {}).get("source")} for w, v in top[:10]]})
    rows.sort(key=lambda r: -(r["value"] or 0))
    act = [r for r in rows if r["active"]]

    def holder_set(day):
        out = set()
        for a in counted:
            i, p = a["id"], Px[a["id"]].get(day)
            if p:
                out |= {w for w, v in evs[i].balances(bounds[day]).items() if v / dec[i] * p >= 1}
        return out
    H = {d: holder_set(d) for d in (lcd, d7, d30)}
    n_active = {d: sum(1 for a in counted if (V[a["id"]].get(d) or 0) >= SMALL_USD) for d in (lcd, d7, d30)}
    share1 = {d: max((V[a["id"]].get(d) or 0) for a in counted) / tot[d] * 100 for d in (lcd, d7, d30)}

    # ================================================================ concentration history
    conc = {f"top{n}": {} for n in (1, 3, 5)}
    for d in days:
        v = sorted(((V[a["id"]].get(d) or 0.0) for a in counted), reverse=True)
        for n in (1, 3, 5):
            conc[f"top{n}"][d] = sum(v[:n]) / tot[d] * 100 if tot[d] > 1e6 else None

    # ================================================================ BUIDL
    bu = next(a for a in assets if a["id"] == "BUIDL")
    bdays = S.day_range(bu["launch"], lcd)
    bk = {k: {d: 0.0 for d in bdays} for k in M.KINDS}
    for bl, ts, li, f, t, v, tx in evs["BUIDL"].rows:
        k = M.kind(bu, f, t, evs["BUIDL"].methods.get(tx))
        if k != "transfer":
            bk[k][S.utc_day(ts)] += v / 1e6 * (-1 if t == C.ZERO else 1)
    run, hist, ri, ER = defaultdict(int), {}, 0, evs["BUIDL"].rows
    for d in bdays:
        while ri < len(ER) and ER[ri][0] <= bounds[d]:
            run[ER[ri][3]] -= ER[ri][5]
            run[ER[ri][4]] += ER[ri][5]
            ri += 1
        live = {w: v for w, v in run.items() if w != C.ZERO and v > 0}
        hist[d] = (M.top_share(live, 1), M.top_share(live, 3), len(live))
    gap = max(abs(sum(bk[k][d] for k in bk) - (Sx["BUIDL"][d] - Sx["BUIDL"].get(S.add_days(d, -1), 0.0))) for d in bdays)
    rep.require("buidl_kinds", "BUIDL: mints and burns by type add up to the daily supply change", gap < 0.01, f"largest gap {gap:.6f}")
    # Batch payouts are called likely income only while they behave like it: the same rate for every large holder.
    rate = _payout_rate(evs["BUIDL"], S.day_start_ts(d30))
    rep.require("buidl_payout_rate", "BUIDL: batch payouts of the last 30 days run at 1% to 8% a year (basis for the label 'likely income')",
                rate is not None and 1 <= rate <= 8, f"{rate}")
    out = {}
    out["buidl"] = {**S.to_columns({"supply": Sx["BUIDL"], **bk, "top1": {d: h[0] for d, h in hist.items()}, "top3": {d: h[1] for d, h in hist.items()},
                                    "holders": {d: float(h[2]) for d, h in hist.items()}}, bdays), "payout_rate_pct": rate}

    # ================================================================ usage
    udays = S.day_range(S.add_days(lcd, -29), lcd)
    urows = []
    t30 = S.day_start_ts(udays[0])
    for a in counted:
        r = next(x for x in rows if x["id"] == a["id"])
        if not r["active"]:
            continue
        w = {x.lower() for x in a.get("redemption_wallets", [])}
        ev30 = [e for e in evs[a["id"]].rows if e[1] >= t30]
        plain = [e for e in ev30 if C.ZERO not in (e[3], e[4]) and e[4] not in w and e[3] != e[4]]
        px = {d: Px[a["id"]].get(d) or 0 for d in udays}
        urows.append({"id": a["id"], "symbol": a["symbol"], "transfers": len(plain), "transfers_usd": r0(sum(e[5] / dec[a["id"]] * px[S.utc_day(e[1])] for e in plain)),
                      "redemption_usd": r0(sum(e[5] / dec[a["id"]] * px[S.utc_day(e[1])] for e in ev30 if e[4] in w)),
                      "active_addresses": len({x for e in plain for x in (e[3], e[4])}), "contract_held_pct": r["contract_held_pct"],
                      "contract_label": next((h["label"] for h in r["top_holders"] if h["kind"] == "contract" and h["label"]), None)})
    urows.sort(key=lambda u: -next(r["value"] for r in rows if r["id"] == u["id"]))
    held_c = sum((r["value"] or 0) * (r["contract_held_pct"] or 0) / 100 for r in act)
    grove = sum((r["value"] or 0) * h["pct"] / 100 for r in act for h in r["top_holders"] if h["label"] == "Grove ALM proxy")
    out["usage"] = {**S.to_columns({"transfers": allm["transfers"], "to_redemption": redemptions}, days), "window": [udays[0], lcd], "rows": urows,
                    "contract_held_pct": _r(held_c / tot[lcd] * 100), "grove_held_pct": _r(grove / tot[lcd] * 100),
                    "snapshot_start": _snapshot(lcd, held_c, tot[lcd] - held_c)}

    # ================================================================ outputs
    ref = reg["reference"]
    cov = sum(ref["matched_usd"].values()) / ref["distributed_total_usd"] * 100
    cov_x = sum(ref["matched_usd"].values()) / (ref["distributed_total_usd"] - ref["azx1_usd"]) * 100
    out["market"] = {s: S.to_columns({k: {d: round(v) + 0.0 for d, v in col.items()} for k, col in mk[s].items()}, days) for s in scopes}
    for s in scopes:                                    # whole dollars, stored as integers
        for k in mk[s]:
            out["market"][s][k] = [int(x) for x in out["market"][s][k]]
    out["assets"] = {"as_of": lcd, "rows": rows}
    out["events"] = {"min_usd": LISTED_USD, "kinds": M.KINDS, "rows": listed}
    out["concentration"] = S.to_columns(conc, days)
    cut90 = S.add_days(lcd, -89)
    out["arrivals"] = {"since": cut90, "rows": [{"symbol": r["symbol"], "name": r["name"], "issuer": r["issuer"], "launch": r["launch"], "supply": r["supply"], "value": r["value"], "contract": r["contract"]}
                                                 for r in sorted(rows, key=lambda r: r["launch"], reverse=True) if r["launch"] >= cut90], "announcements": reg["announcements"]}
    win = lambda col, n, sh=0: sum(col[d] for d in S.day_range(S.add_days(lcd, -(n - 1) - sh), S.add_days(lcd, -sh)))  # noqa: E731
    peak = max(days, key=lambda d: tot[d])
    A = {r["id"]: r for r in rows}
    big = rows[0], rows[1]
    fl30 = {a["id"]: A[a["id"]]["net_30d_usd"] for a in counted}
    ft = max(fl30, key=lambda i: abs(fl30[i] or 0))
    fnum = {"day": lcd, "value": tot[lcd], "value_30d": tot[d30], "change_30d_pct": S.pct_change(tot[lcd], tot[d30]), "peak": tot[peak], "peak_day": peak,
            "flow_30d": win(allm["flow"], 30), "price_30d": win(allm["price"], 30), "flow_top_name": A[ft]["symbol"], "flow_top": fl30[ft],
            "top2_names": f"{big[0]['symbol']} and {big[1]['symbol']}", "top2_pct": (big[0]["value"] + big[1]["value"]) / tot[lcd] * 100,
            "top_asset": big[0]["symbol"], "top1_holder_pct": big[0]["top1"], "second_asset": big[1]["symbol"], "second_holder_pct": big[1]["top1"],
            "top_asset_holders": big[0]["holders"], "second_asset_holders": big[1]["holders"],
            "transfers_30d": win(allm["transfers"], 30), "to_redemption_30d": win(redemptions, 30)}
    out["findings"] = {"as_of": lcd, "numbers": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in fnum.items()}, "rows": M.findings(fnum)}
    pc = lambda a_, b_: _r(S.pct_change(a_, b_))  # noqa: E731
    out["kpis"] = {
        "value": {"value": r0(tot[lcd]), "d7": pc(tot[lcd], tot[d7]), "d30": pc(tot[lcd], tot[d30])},
        "net_issuance_30d": {"value": r0(win(allm["flow"], 30)), "w7": r0(win(allm["flow"], 7)), "prev": r0(win(allm["flow"], 30, 30))},
        "assets": {"value": n_active[lcd], "d7": n_active[lcd] - n_active[d7], "d30": n_active[lcd] - n_active[d30], "tracked": len(assets)},
        "holders": {"value": len(H[lcd]), "d7": len(H[lcd]) - len(H[d7]), "d30": len(H[lcd]) - len(H[d30])},
        "largest_share": {"value": _r(share1[lcd]), "name": big[0]["symbol"], "d7": _r(share1[lcd] - share1[d7]), "d30": _r(share1[lcd] - share1[d30])},
        "transfers_30d": {"value": r0(win(allm["transfers"], 30)), "w7": r0(win(allm["transfers"], 7)), "prev": r0(win(allm["transfers"], 30, 30))}}
    out["meta"] = {"generated_at": now.isoformat(timespec="seconds").replace("+00:00", "Z"), "last_complete_day": lcd, "start": START, "end_block": end,
                   "coverage": {"date": ref["date"], "pct": round(cov, 1), "pct_without_azx1": round(cov_x, 1), "source": ref["source"], "assets": len(ref["matched_usd"])},
                   "unpriced_days": unpriced, "term_resets": resets, "repaired_blocks": repaired, "price_notes": problems}
    return out, rep


def _r(x, n=2):
    return None if x is None else round(x, n)


def _text(b):
    if not b:
        return None
    if len(b) == 32:
        return b.rstrip(b"\0").decode("utf-8", "replace")
    n = int.from_bytes(b[32:64], "big")
    return b[64:64 + n].decode("utf-8", "replace")


def _supply_diffs(ev, state, bounds, days):
    """Days where the contract's supply differs from mints minus burns. One pass over the events."""
    out, s, i, R = [], 0, 0, ev.rows
    for d in days:
        while i < len(R) and R[i][0] <= bounds[d]:
            s += (R[i][5] if R[i][3] == C.ZERO else 0) - (R[i][5] if R[i][4] == C.ZERO else 0)
            i += 1
        c = C.h2i_dec(state[d].get(f"{ev.asset['id']}.supply"))
        if c != s:
            out.append((d, c, s))
    return out


def _asset_flow(a, Sx, Px, token_flow, in_total, d):
    """Net issuance of one asset on one day in USD, by the same rule as the total."""
    i, p = a["id"], S.add_days(d, -1)
    if d < a["launch"]:
        return 0.0
    s0, p0 = Sx[i].get(p, 0.0), Px[i].get(p)
    fl, _, _, _, _ = M.split_day(s0, Sx[i][d], p0, Px[i][d], 0, 0)
    return fl


def _payout_rate(ev, since_ts):
    """Yearly rate (%) of batch payouts: all tokens paid out over the window, over the average supply, scaled to a year."""
    run, paid, base, n, day = 0, 0, 0, 0, None
    for bl, ts, li, f, t, v, tx in ev.rows:
        if f == C.ZERO and ts >= since_ts and ev.methods.get(tx) in M.DISTRIBUTION:
            paid += v
        d = S.utc_day(ts)
        if ts >= since_ts and d != day:
            base += run
            n += 1
            day = d
        run += (v if f == C.ZERO else 0) - (v if t == C.ZERO else 0)
    span = (ev.rows[-1][1] - since_ts) / 86400 if ev.rows else 0
    return round(paid / (base / n) / span * 365 * 100, 3) if n and base and span > 5 else None


def _snapshot(day, contract_usd, wallet_usd):
    """Contract-held value has no reliable history, so one row a day is archived from the first run on."""
    p = os.path.join(DATA, "snapshots.csv")
    rows = {}
    if os.path.exists(p):
        with open(p, newline="") as f:
            rows = {r["date"]: r for r in csv.DictReader(f)}
    rows[day] = {"date": day, "contract_held_usd": round(contract_usd), "wallet_held_usd": round(wallet_usd)}
    _snapshot.pending = (p, [rows[d] for d in sorted(rows)])
    return min(rows)


def publish(out, rep):
    """Write to a staging folder, then move each file into /data. Called only when validation passed."""
    stage = os.path.join(DATA, ".staging")
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage)
    for name in FILES:
        with open(os.path.join(stage, f"{name}.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump(out[name], f, separators=(",", ":"), allow_nan=False)
    with open(os.path.join(stage, "validation.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(rep.as_dict(), f, indent=1, allow_nan=False)
    p, rows = _snapshot.pending
    with open(os.path.join(stage, os.path.basename(p)), "w", newline="") as f:
        w = csv.DictWriter(f, SNAP, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    for name in os.listdir(stage):
        os.replace(os.path.join(stage, name), os.path.join(DATA, name))
    os.rmdir(stage)


def write_health(status, rep, err=None):
    p, prev = os.path.join(DATA, "health.json"), {}
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            prev = json.load(f)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    h = {"status": status, "checked_at": now, "last_success": now if status == "ok" else prev.get("last_success"),
         "failed_checks": [c for c in (rep.checks if rep else []) if c["status"] == "fail"],
         "warnings": sum(1 for c in (rep.checks if rep else []) if c["status"] == "warn"), "error": err}
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        json.dump(h, f, indent=1)


def main():
    t = time.time()
    os.makedirs(os.path.join(CACHE, "events"), exist_ok=True)
    rep = None
    fp = os.path.join(DATA, "validation_failed.json")
    try:
        out, rep = build()
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        write_health("error", rep, f"{type(e).__name__}: {e}"[:300])
        return 1
    rep.print()
    if rep.failed():
        log("validation failed: keeping the last good data")
        with open(fp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(rep.as_dict(), f, indent=1)
        write_health("failed", rep)
        return 2
    publish(out, rep)
    if os.path.exists(fp):
        os.remove(fp)
    write_health("ok", rep)
    log(f"ok in {time.time() - t:.0f}s, data through {out['meta']['last_complete_day']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
