# Tokenized Assets on Avalanche

Daily data for verified tokenized funds, credit and stocks on the Avalanche C-Chain: issuance, burns, price effect, holder concentration and onchain use.

Live: https://ali3n110.github.io/avalanche-rwa-dashboard/

The question behind it: is this market growing, and how much of it rests on a few funds and a few holders?

A static page on GitHub Pages and a daily GitHub Action that reads the chain, checks every number and publishes JSON. No backend and no API keys.

## What it shows

| Section | Content |
|---|---|
| Overview | Four findings written from the numbers, six KPIs with 7D and 30D changes |
| Flows and price | The change in value split into net issuance and price |
| Market size | Total value, by category and by issuer |
| Mints and burns | Daily mints and burns, and the largest events with transaction links |
| BlackRock BUIDL | Supply, mints and burns by type, holder concentration |
| Concentration | Share of the largest 1, 3 and 5 assets, and of the largest 1, 5 and 10 holders of each asset |
| Assets | Sortable, searchable table |
| Onchain use | Transfers without mints and burns, active addresses, share held by contracts |
| New | Tokens first minted in the last 90 days, and announcements without a token |

## Registry

`data/registry.json` holds every asset: name, issuer, platform, category, contract, decimals, price method, launch date, source of the address and verification status.

- An address is accepted only from the issuer, its docs, an official feed, or a link proven onchain. A token search is never enough.
- `issuer`: the issuer or its platform publishes the address.
- `onchain_link`: OpenTrade does not list the vault in its docs, but the same factory contract created it and a vault the docs do list. The page marks these.
- `in_total: false`: the address is verified but there is no usable price, so the asset is shown in tokens and left out of every USD total (ACRED, AZX1, Etherfuse bonds).
- `excluded`: what is not counted, and why.

To add an asset, add one entry to `assets`. The next run reads its full history by itself. `launch` must be the day of its first transfer; a check compares the two.

## Definitions

- **Value**: supply times price at the last block of each UTC day. The unfinished day is never shown.
- **Net issuance**: change in tokens times the previous day's price.
- **Price change**: tokens held at the end of the day times the price move.
- **Coverage change**: value that enters the total because a price source starts. It is not issuance.
- **Burn**: tokens removed from the C-Chain. It is called a redemption only when the tokens were burned from the redemption wallet that the issuer's platform publishes. Other burns can be bridge moves or fund operations.
- **Holder address**: an address with at least $1 of a counted asset. It is not an investor. One custodian address can stand for many clients.
- Stablecoins, wrappers (sBUIDL, deJAAA and similar) and assets on separate Avalanche L1s are not counted.

## Sources

| Data | Source |
|---|---|
| Supply, balances, vault prices | Avalanche C-Chain public RPC |
| Transfer events | Routescan logs API, with missing blocks filled from the RPC |
| JAAA, JTRSY, HYB price | Centrifuge vault contracts |
| HINC price, EUR/USD, USDC/USD | Chainlink feeds on Avalanche |
| OpenTrade vault price | `exchangeRate()` on each vault, set by the issuer |
| BUIDL, VBILL, BENJI, WTGXX price | $1.00, as stated by each fund |
| SECZ price | NYSE close from Yahoo Finance, an unofficial source |
| Cross-check | DefiLlama (Grove Finance) |
| Coverage | rwa.xyz, read by hand on the date shown. It is not scraped or polled |

## Checks

Every run writes `data/validation.json` and `data/health.json`. If a hard check fails, nothing is published, the run fails and the page shows the last good data as stale.

- Supply by two paths, exact to the last unit on every day: `totalSupply()` against all mints minus all burns.
- Every holder balance rebuilt from events against `balanceOf()`, and their sum against supply.
- Decimals, symbol and launch date against the registry.
- Categories and issuers add up to the total. Issuance, price and coverage add up to the change in value. Mints minus burns equals net issuance.
- No missing day, no negative value, no stale price, no 10x move, no fund price move above 2% in a day in the last 30 days.
- OpenTrade: exchange rate times supply against `totalAssets()`.
- USDC within 1% of $1 on every day.

`scripts/verify_headlines.py` recomputes all KPIs with separate code: a different block index, single contract calls and a different Routescan endpoint. Add `--live` to compare with the public page.

## Gap with rwa.xyz

Compared by hand on 2026-12-22, before launch. The figures here are for the end of 2026-12-21 UTC.

| Step | USD, millions |
|---|---|
| Total here | 748.6 |
| Counted here, not matched to a row on rwa.xyz (XTRADEFLOW, XEMMF) | -14.0 |
| Price and timing differences, nearly all SECZ (NYSE close here) | -1.9 |
| **The same 13 assets on rwa.xyz** | **732.7** |
| AZX1, which rests on the issuer's own offering price | +335.5 |
| OpenTrade DeFi and liquidity vaults | +54.1 |
| No Avalanche address found in an official source (GACLO-1, AoABTd, SKHC, PARAVII, nOPAL, VOLTx, TFND) | +57.4 |
| Republic Note, no reliable price | +9.9 |
| SIERRA, already counted through its vault tokens | +5.1 |
| Other small rows | +4.8 |
| **Total on rwa.xyz** | **1,199.6** |

Steps are rounded. Two other public figures could not be rebuilt. Alea Research's $930M has no category large enough to hold AZX1 at its rwa.xyz value. Avalanche's "over $1.5B" names no data source.

## Limits

- Coverage is partial. Assets without a verified address or price are missing on purpose, and the page states the share covered.
- The composition of several OpenTrade vaults is known only from their names or from third parties.
- Batch payouts of BUIDL are labelled "likely income". The contract does not say so; the label rests on their even rate and is tested on every run.
- Reasons for burns outside the redemption wallet are not published onchain.
- An unlabelled address stays unlabelled. Names are used only with a source.
- The share held by contracts has no reliable history. `data/snapshots.csv` records it daily from the first run.

## Run it

```
python -m unittest discover -s tests
python scripts/build_data.py          # exit 0 ok, 1 error, 2 validation failed
python scripts/verify_headlines.py
python scripts/check_render.py        # draws every chart in headless Chrome or Edge
python -m http.server                 # then open http://localhost:8000
```

Python 3.10+ standard library only. Charts use [uPlot](https://github.com/leeoniya/uPlot) (MIT, vendored).

Built by [Ali3N](https://x.com/0x_Ali3N). Not affiliated with any issuer. Not financial advice. MIT license.
