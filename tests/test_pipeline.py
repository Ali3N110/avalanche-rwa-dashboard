"""Unit tests for the calculations. No network access."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from rwa import chain as C, model as M, prices as P, series as S  # noqa: E402
from rwa.build import _supply_diffs  # noqa: E402
from rwa.validate import Report, diff_pct  # noqa: E402

A, B, W = "0x" + "a" * 40, "0x" + "b" * 40, "0x" + "c" * 40


def log(block, idx, frm, to, value, tx):
    t = lambda a: "0x" + "0" * 24 + a[2:]  # noqa: E731
    return {"topics": [C.TRANSFER, t(frm), t(to)], "blockNumber": hex(block), "timeStamp": hex(1_797_552_000 + block), "logIndex": "0x" if idx == 0 else hex(idx),
            "data": "0x" + C.word(value), "transactionHash": tx}


class Abi(unittest.TestCase):
    def test_multicall_layout(self):
        data = C.encode_multicall([(A, "0x18160ddd"), (B, "0x70a08231" + C.addr_word(W))])
        self.assertTrue(data.startswith("0x82ad56cb"))
        self.assertEqual((len(data) - 10) % 64, 0)
        body = data[10:]
        self.assertEqual(int(body[64:128], 16), 2)                      # two calls
        first = 128 + int(body[128:192], 16) * 2
        self.assertEqual("0x" + body[first:first + 64][-40:], A)
        self.assertEqual(int(body[first + 64:first + 128], 16), 1)      # allowFailure

    def test_decode_failure_is_none(self):
        ok = C.word(1) + C.word(64) + C.word(32) + C.word(7)
        bad = C.word(0) + C.word(64) + C.word(0)
        h = "0x" + C.word(32) + C.word(2) + C.word(64) + C.word(64 + len(ok) // 2) + ok + bad
        r = C.decode_multicall(h)
        self.assertEqual(C.first_uint(r[0]), 7)
        self.assertIsNone(r[1])

    def test_hex_zero_from_routescan(self):
        self.assertEqual(C.h2i("0x"), 0)
        self.assertEqual(C.h2i("0xff"), 255)


class Ledger(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "x.json")
        self.ev = C.Events(self.path, {"id": "X", "contract": A})
        self.ev.add_logs([log(10, 0, C.ZERO, A, 1000, "0x1"), log(20, 1, A, B, 400, "0x2"), log(30, 0, B, C.ZERO, 100, "0x3")])

    def tearDown(self):
        self.dir.cleanup()

    def test_supply_and_balances(self):
        self.assertEqual([self.ev.supply_at(b) for b in (9, 10, 29, 30)], [0, 1000, 1000, 900])
        self.assertEqual(self.ev.balances(30), {A: 600, B: 300})
        self.assertEqual(sum(self.ev.balances(30).values()), self.ev.supply_at(30))

    def test_duplicates_are_ignored(self):
        self.assertEqual(self.ev.add_logs([log(20, 1, A, B, 400, "0x2")]), 0)
        self.assertEqual(self.ev.supply_at(99), 900)

    def test_other_events_are_ignored(self):
        x = log(40, 0, C.ZERO, A, 5, "0x4")
        x["topics"][0] = "0x" + "1" * 64
        self.assertEqual(self.ev.add_logs([x]), 0)

    def test_round_trip(self):
        self.ev.methods = {"0x1": "0x88854f22"}
        self.ev.to_block = 30
        self.ev.save()
        again = C.Events(self.path, {"id": "X", "contract": A})
        self.assertEqual((again.rows, again.to_block, again.methods), (self.ev.rows, 30, self.ev.methods))

    def test_supply_diffs_finds_a_missing_log(self):
        st = {"d1": {"X.supply": "1000"}, "d2": {"X.supply": "950"}}
        self.assertEqual(_supply_diffs(self.ev, st, {"d1": 15, "d2": 35}, ["d1", "d2"]), [("d2", 950, 900)])

    def test_first_bad_block(self):
        self.assertEqual(C._first_bad(0, 1000, lambda b: b >= 637), 637)


class Kinds(unittest.TestCase):
    SEC = {"classify": "securitize", "redemption_wallets": [W.upper().replace("0X", "0x")]}

    def test_proven_types(self):
        self.assertEqual(M.kind(self.SEC, C.ZERO, A, "0x88854f22"), "issued")
        self.assertEqual(M.kind(self.SEC, C.ZERO, A, "0xb28d07c3"), "distribution")
        self.assertEqual(M.kind(self.SEC, C.ZERO, A, "0x6dffc391"), "bridge_in")
        self.assertEqual(M.kind(self.SEC, A, C.ZERO, "0x06fc6687"), "bridge_out")
        self.assertEqual(M.kind(self.SEC, W, C.ZERO, "0x15f570dc"), "redeemed")

    def test_a_burn_is_not_a_redemption_by_default(self):
        self.assertEqual(M.kind(self.SEC, A, C.ZERO, "0x15f570dc"), "burn")
        self.assertEqual(M.kind({}, A, C.ZERO, None), "burn")
        self.assertEqual(M.kind({}, C.ZERO, A, "0x88854f22"), "mint")
        self.assertEqual(M.kind({}, A, B, None), "transfer")


class FlowVersusPrice(unittest.TestCase):
    def check(self, s0, s1, p0, p1, m=0, b=0, reset=False):
        f, p, c, pm, pb = M.split_day(s0, s1, p0, p1, m, b, reset)
        dv = s1 * (p1 or 0) - s0 * (p0 or 0)
        self.assertAlmostEqual(f + p + c, dv, places=6)
        if pm is not None:
            self.assertAlmostEqual(m * pm - b * pb, f, places=6)
        return f, p, c

    def test_pure_price(self):
        self.assertEqual(self.check(100, 100, 1.0, 1.1)[0], 0)

    def test_pure_flow(self):
        self.assertEqual(self.check(100, 160, 2.0, 2.0, m=80, b=20), (120.0, 0.0, 0.0))

    def test_both(self):
        f, p, c = self.check(100, 50, 2.0, 3.0, b=50)
        self.assertEqual((f, p, c), (-100.0, 50.0, 0.0))

    def test_first_mint_has_no_price_effect(self):
        self.assertEqual(self.check(0, 10, None, 5.0, m=10), (50.0, 0.0, 0.0))

    def test_a_new_price_source_is_not_issuance(self):
        self.assertEqual(self.check(10, 10, None, 5.0), (0.0, 0.0, 50.0))

    def test_vault_term_restart(self):
        # 100 shares redeemed at 1.02, 102 new shares issued at 1.00: no value was gained or lost
        f, p, c = self.check(100, 102, 1.02, 1.0, m=102, b=100, reset=True)
        self.assertAlmostEqual(f, 0)
        self.assertAlmostEqual(p, 0)


class Prices(unittest.TestCase):
    def test_weekend_carry_and_age(self):
        c = {"2026-12-18": 5.5}
        self.assertEqual(P.carry(c, "2026-12-20"), (5.5, 2))
        self.assertEqual(P.carry(c, "2026-12-17"), (None, None))

    def test_vault_price_units(self):
        a = {"id": "J", "price": {"method": "centrifuge_vault"}}
        px, _ = P.price_series(a, {"2026-12-21": {"J.px": "1061800", "J.px_ts": "1797800000"}}, ["2026-12-21"], {})
        self.assertEqual(px["2026-12-21"], 1.0618)

    def test_euro_vault_uses_fx(self):
        a = {"id": "E", "price": {"method": "opentrade_rate", "currency": "EUR"}}
        px, _ = P.price_series(a, {"d": {"E.px": str(2 * 10 ** 18), "EURUSD.px": "110000000"}}, ["d"], {})
        self.assertAlmostEqual(px["d"], 2.2)

    def test_missing_price_stays_missing(self):
        a = {"id": "H", "price": {"method": "chainlink", "feed_decimals": 8}}
        self.assertIsNone(P.price_series(a, {"d": {"H.px": None, "H.px_ts": None}}, ["d"], {})[0]["d"])


class Findings(unittest.TestCase):
    BASE = dict(day="2026-12-21", value=700e6, value_30d=800e6, change_30d_pct=-12.5, peak=1e9, peak_day="2026-07-16", flow_30d=-95e6, price_30d=-5e6, flow_top_name="BUIDL",
                flow_top=-40e6, top2_names="BUIDL and JAAA", top2_pct=80, top_asset="BUIDL", top1_holder_pct=85, second_asset="JAAA", second_holder_pct=100, top_asset_holders=6, second_asset_holders=3, transfers_30d=2e6, to_redemption_30d=4e7)

    def test_direction_follows_numbers(self):
        down = M.findings(self.BASE)
        self.assertIn("fell 12.5%", down[0]["title"])
        self.assertIn("Burns exceeded mints by $95.0M", down[1]["title"])
        up = M.findings({**self.BASE, "change_30d_pct": 9.0, "flow_30d": 6e7, "price_30d": 1e6, "flow_top": 5e7})
        self.assertIn("rose 9.0%", up[0]["title"])
        self.assertIn("Mints exceeded burns", up[1]["title"])
        self.assertIn("+$50.0M", up[1]["text"])
        self.assertIn("nearly unchanged", M.findings({**self.BASE, "change_30d_pct": 0.1})[0]["title"])

    def test_largest_holder_is_never_rounded_up_to_all(self):
        self.assertIn("nearly all of JAAA", M.findings(self.BASE)[2]["text"])
        self.assertIn("one holds all of JAAA", M.findings({**self.BASE, "second_asset_holders": 1})[2]["text"])

    def test_small_amounts_keep_their_digits(self):
        self.assertIn("$1,614 moved", M.findings({**self.BASE, "transfers_30d": 1614.08})[3]["title"])

    def test_no_causes_and_no_dashes(self):
        txt = json.dumps(M.findings(self.BASE), ensure_ascii=False)
        for w in ("because", "due to", "driven", "investors", "\u2014", "\u2013"):
            self.assertNotIn(w, txt)


class SeriesAndReport(unittest.TestCase):
    def test_last_complete_day(self):
        self.assertEqual(S.last_complete_day(datetime(2026, 12, 22, 0, 0, 1, tzinfo=timezone.utc)), "2026-12-21")

    def test_diff(self):
        self.assertEqual(diff_pct(100, 99), 1.0)

    def test_top_share(self):
        self.assertEqual(M.top_share({"a": 60, "b": 30, "c": 10}, 2), 90)
        self.assertIsNone(M.top_share({}, 1))

    def test_hard_fail_blocks(self):
        r = Report("2026-12-21")
        r.skipped("a", "a", "x")
        self.assertFalse(r.failed())
        r.require("b", "b", False)
        self.assertTrue(r.failed())

    def test_recent_jump_fails_old_one_warns(self):
        r = Report("2026-12-21")
        r.flag_jumps("x", {"2026-12-19": 10, "2026-12-20": 1000})
        self.assertTrue(r.failed())
        r = Report("2026-12-21")
        r.flag_jumps("x", {"2026-01-19": 10, "2026-01-20": 1000})
        self.assertFalse(r.failed())


class Registry(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(ROOT, "data", "registry.json"), encoding="utf-8") as f:
            self.r = json.load(f)

    def test_fields(self):
        need = {"id", "name", "issuer", "platform", "category", "group", "contract", "symbol", "decimals", "price", "address_source", "verification", "in_total", "launch", "mechanics"}
        for a in self.r["assets"]:
            self.assertEqual(need - set(a), set(), a["id"])
            self.assertRegex(a["contract"], r"^0x[0-9a-fA-F]{40}$")
            self.assertTrue(a["address_source"].startswith("https://"))
            self.assertIn(a["verification"], ("issuer", "onchain_link"))
            if a["in_total"]:
                self.assertIn(a["category"], self.r["categories"])
                self.assertIn(a["group"], self.r["groups"])
                self.assertNotEqual(a["price"]["method"], "none")
                self.assertTrue(a["price"].get("source"))

    def test_no_duplicates_and_no_excluded_asset_in_totals(self):
        c = [a["contract"].lower() for a in self.r["assets"]]
        self.assertEqual(len(c), len(set(c)))
        out = {x["contract"].lower() for x in self.r["excluded"] if x["contract"]}
        self.assertEqual(out & {a["contract"].lower() for a in self.r["assets"] if a["in_total"]}, set())

    def test_labels_have_sources(self):
        for x in self.r["labels"]:
            self.assertTrue(x["source"].startswith("https://"))


if __name__ == "__main__":
    unittest.main()
