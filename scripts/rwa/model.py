"""Pure calculations: event types, flow versus price, concentration and the wording of findings. No network access."""
from .chain import ZERO

# What a mint or burn is, judged only by the function the transaction called and by official wallets.
# Function names come from the public signature database; the bridge and redemption addresses from Securitize's feed.
ISSUE = {"0x39fadcec", "0x88854f22", "0x712d5fa2", "0xb6c35e18"}   # bulkRegisterAndIssuance, issueTokens, issueTokensCustom, executePreApprovedTransaction
DISTRIBUTION = {"0xb28d07c3"}                                       # bulkIssuance
BRIDGE_IN = {"0xa60eb4c8", "0x6dffc391"}                            # deliver, receiveMessage
BRIDGE_OUT = {"0x06fc6687"}                                         # bridgeDSTokens
KINDS = {
    "issued": "Issued", "distribution": "Batch payout (likely income)", "bridge_in": "Bridged in",
    "redeemed": "Redeemed (official redemption wallet)", "bridge_out": "Bridged out",
    "mint": "Mint, type not proven", "burn": "Burn, reason not proven",
}


def kind(asset, frm, to, method):
    sec = asset.get("classify") == "securitize"
    if frm == ZERO:
        if sec and method in ISSUE:
            return "issued"
        if sec and method in DISTRIBUTION:
            return "distribution"
        if sec and method in BRIDGE_IN:
            return "bridge_in"
        return "mint"
    if to == ZERO:
        if sec and method in BRIDGE_OUT:
            return "bridge_out"
        if frm in {w.lower() for w in asset.get("redemption_wallets", [])}:
            return "redeemed"
        return "burn"
    return "transfer"


def split_day(s0, s1, p0, p1, minted, burned, term_reset=False):
    """One asset, one day. Returns (flow, price, coverage, price used for mints, price used for burns).

    flow + price + coverage always equals the change in USD value.
      flow      tokens added or removed, at the previous day's price
      price     tokens held at the end of the day times the price move
      coverage  the asset gained or lost its price source, so its value entered or left the total
    """
    v0 = s0 * p0 if p0 is not None else 0.0
    v1 = s1 * p1 if p1 is not None else 0.0
    if s0 == 0 and p1 is not None:            # nothing was outstanding, so there is no price effect
        return v1, 0.0, 0.0, p1, p1
    if p0 is None or p1 is None:
        if s0 == 0 and s1 == 0:
            return 0.0, 0.0, 0.0, None, None
        return 0.0, 0.0, v1 - v0, None, None
    if term_reset:                            # old term redeemed at its own rate, new term issued at the new one
        flow = minted * p1 - burned * p0
        return flow, v1 - v0 - flow, 0.0, p1, p0
    return (s1 - s0) * p0, s1 * (p1 - p0), 0.0, p0, p0


def top_share(balances, n):
    """Share (%) of the n largest positive balances."""
    v = sorted((x for x in balances.values() if x > 0), reverse=True)
    t = sum(v)
    return sum(v[:n]) / t * 100 if t else None


def usd(x):
    a = abs(x)
    s = f"${a / 1e9:.2f}B" if a >= 1e9 else f"${a / 1e6:.1f}M" if a >= 1e6 else f"${a / 1e3:.0f}K" if a >= 1e4 else f"${a:,.0f}"
    return s


def share(pct):
    return "less than 0.1%" if pct < 0.1 else f"{pct:.1f}%"


def held(pct, holders):
    """Largest holder in words. 100% only when it is the single holder, never because of rounding."""
    return "all" if holders == 1 else "nearly all" if pct >= 99.5 else f"{pct:.0f}%"


def moved(pct, flat=0.5):
    """Direction word that always follows the number."""
    if pct is None:
        return "changed"
    return "was nearly unchanged" if abs(pct) < flat else ("rose" if pct > 0 else "fell")


def findings(k):
    """Four sentences built only from numbers. They describe changes and never give a cause."""
    out = []
    p = k["change_30d_pct"]
    head = (f"The total was nearly unchanged over 30 days, at {usd(k['value'])}." if abs(p) < 0.5 else
            f"The total {moved(p)} {abs(p):.1f}% in 30 days, from {usd(k['value_30d'])} to {usd(k['value'])}.")
    gap = (k["value"] / k["peak"] - 1) * 100
    out.append({"id": "size", "title": head, "text": ("This is the highest day on record." if k["peak_day"] == k["day"] else
               f"It is {abs(gap):.0f}% below the highest day on record, {usd(k['peak'])} on {k['peak_day']}.")})
    f, e = k["flow_30d"], k["price_30d"]
    out.append({"id": "flow", "title": (f"Mints exceeded burns by {usd(f)} in 30 days." if f > 0 else f"Burns exceeded mints by {usd(f)} in 30 days."),
                "text": f"Price changes {'added' if e >= 0 else 'removed'} {usd(e)}. " + (
                    "Most of the change came from tokens issued or burned, not from prices." if abs(f) > abs(e) else "Most of the change came from prices, not from tokens issued or burned.")
                + (f" {k['flow_top_name']} had the largest net move, {'+' if k['flow_top'] > 0 else '-'}{usd(k['flow_top'])}." if k.get("flow_top_name") else "")})
    out.append({"id": "concentration", "title": f"{k['top2_names']} are {k['top2_pct']:.0f}% of the total.",
                "text": f"One address holds {held(k['top1_holder_pct'], k['top_asset_holders'])} of {k['top_asset']} and one holds {held(k['second_holder_pct'], k['second_asset_holders'])} of {k['second_asset']}. An address can stand for many clients."})
    out.append({"id": "usage", "title": f"{usd(k['transfers_30d'])} moved between holders in 30 days.",
                "text": f"That is {share(k['transfers_30d'] / k['value'] * 100)} of the total value. Mints, burns and transfers to official redemption wallets are not included. "
                        f"Another {usd(k['to_redemption_30d'])} went to redemption wallets."})
    return out
