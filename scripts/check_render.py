"""Open the site in headless Chrome and confirm every chart draws, in several ranges, grains and categories.

Serves the repo on localhost, loads index.html with ?render=all (no lazy loading) for each
view, and reads the rendered DOM. Fails if any chart card shows an error or never draws.
No dependencies beyond Python and a Chrome/Chromium/Edge binary.

Usage: python scripts/check_render.py [--browser PATH]
"""
import argparse
import concurrent.futures
import functools
import http.server
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VIEWS = [("daily, 1Y", "grain=d&range=365"), ("weekly, 1Y", "grain=w&range=365"), ("daily, all", "grain=d&range=0"),
         ("monthly, all", "grain=m&range=0"), ("daily, 7D", "grain=d&range=7"), ("treasuries, 90D", "grain=d&range=90&cat=treasury"),
         ("credit, 30D", "grain=d&range=30&cat=credit"), ("vaults, all", "grain=w&range=0&cat=vault"), ("equities, 1Y", "grain=d&range=365&cat=equity")]
CANDIDATES = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge",
              r"C:\Program Files\Google\Chrome\Application\chrome.exe",
              r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
              r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]


def find_browser(explicit):
    for c in ([explicit] if explicit else []) + CANDIDATES:
        p = shutil.which(c) or (c if os.path.isfile(c) else None)
        if p:
            return p
    sys.exit("no Chrome/Chromium/Edge found; pass --browser")


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def dump(browser, url):
    with tempfile.TemporaryDirectory() as prof:
        r = subprocess.run([browser, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run",
                            f"--user-data-dir={prof}", "--window-size=1280,900",
                            "--virtual-time-budget=30000", "--dump-dom", url],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    return r.stdout


# Non-chart blocks that must be filled from the data.
BLOCKS = [(i, rf'id="{i}"[^>]*>\s*<{t} class="{c}') for i, t, c in (
    ("findings", "article", "finding"), ("kpis", "div", "kpi"), ("bridge", "div", "card"), ("events-table", "div", "card"), ("buidl-holders", "div", "card"),
    ("holder-table", "div", "card"), ("asset-table", "div", "card"), ("usage-table", "div", "card"), ("new-table", "div", "card"),
    ("registry-table", "details", "card"), ("excluded-table", "details", "card"), ("checks", "details", "card"))]


def check(dom):
    cards = re.findall(r'<article class="card[^"]*" id="c-(\w+)">(.*?)</article>', dom, re.S)
    drawn, nodata, failed, stuck = [], [], [], []
    for cid, html in cards:
        if "chart-error" in html:
            failed.append(cid)
        elif 'class="uplot' in html:
            drawn.append(cid)
        elif "No data in this range" in html:
            nodata.append(cid)
        else:
            stuck.append(cid)
    return cards, drawn, nodata, failed, stuck


def judge(name, dom):
    cards, drawn, nodata, failed, stuck = check(dom)
    empty = [b for b, pat in BLOCKS if not re.search(pat, dom, re.S)]
    leaks = re.findall(r">[^<]*\b(?:NaN|undefined|Infinity)\b[^<]*<", re.sub(r"<script.*?</script>", "", dom, flags=re.S))
    ok = bool(cards) and not failed and not stuck and not empty and not leaks
    parts = [("no data in range", nodata), ("ERROR", failed), ("never drew", stuck), ("empty blocks", empty), ("broken values", leaks[:3])]
    return ok, f"{'PASS' if ok else 'FAIL'}  {name:16} {len(drawn)}/{len(cards)} drawn" + "".join(f", {t}: {', '.join(x)}" for t, x in parts if x)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--browser")
    args = ap.parse_args()
    browser = find_browser(args.browser)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=ROOT))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port, bad = srv.server_address[1], False
    try:
        def view(v):
            return v[0], dump(browser, f"http://127.0.0.1:{port}/?render=all&{v[1]}")
        with concurrent.futures.ThreadPoolExecutor(3) as ex:
            pages = list(ex.map(view, VIEWS))
        for v, (name, dom) in zip(VIEWS, pages):
            ok, msg = judge(name, dom)
            if not ok:                      # a loaded machine can cut a page short; a real fault fails again alone
                print(msg + "  (trying again alone)")
                ok, msg = judge(*view(v))
            bad |= not ok
            print(msg)
    finally:
        srv.shutdown()
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
