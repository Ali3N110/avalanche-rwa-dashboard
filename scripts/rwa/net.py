"""HTTP and JSON-RPC helpers: timeouts, retries with exponential backoff, a per-host rate limit, no third-party deps."""
import json
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

UA = "Mozilla/5.0 (compatible; avalanche-rwa-dashboard; +https://github.com/Ali3N110/avalanche-rwa-dashboard)"
RETRY_STATUS = {403, 408, 425, 429, 500, 502, 503, 504, 520, 522, 524}
RPC = "https://api.avax.network/ext/bc/C/rpc"
GAP = {"api.routescan.io": 0.26, "api.avax.network": 0.35}   # seconds between requests, per host
_lock, _next = threading.Lock(), {}


class FetchError(RuntimeError):
    pass


def _pace(url):
    host = urllib.parse.urlsplit(url).netloc
    gap = GAP.get(host, 0.2)
    with _lock:
        at = max(time.time(), _next.get(host, 0.0))
        _next[host] = at + gap
    time.sleep(max(0.0, at - time.time()))


def _cool(url, seconds):
    host = urllib.parse.urlsplit(url).netloc
    with _lock:
        _next[host] = max(_next.get(host, 0.0), time.time() + seconds)


def http_json(url, body=None, tries=10, timeout=90, base_delay=1.5):
    """GET (or POST when body is given) and parse JSON. Retries network errors and retryable statuses."""
    data = json.dumps(body).encode() if body is not None else None
    h = {"User-Agent": UA, "Accept": "application/json"}
    if data is not None:
        h["Content-Type"] = "application/json"
    last = None
    for attempt in range(tries):
        _pace(url)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=h), timeout=timeout) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code == 429:
                ra = e.headers.get("Retry-After") or ""
                wait = int(ra) if ra.isdigit() else 30
                if wait > 120:           # a long block: stop asking at once, the next run continues from the cache
                    raise FetchError(f"{url.split('?')[0]}: rate limited, retry after {wait} s") from None
                _cool(url, wait)         # the whole host cools down, not only this thread
                continue
            if e.code not in RETRY_STATUS:
                break
        except Exception as e:  # noqa: BLE001 (network, timeout, bad JSON)
            last = f"{type(e).__name__}: {e}"
        time.sleep(min(30, base_delay * (2 ** attempt)) + random.random())
    raise FetchError(f"{url.split('?')[0]}: {last}")


def rpc(method, params, tries=5):
    """One JSON-RPC call. An error reply is retried, then raised. It is never read as an empty result."""
    err = None
    for attempt in range(tries):
        j = http_json(RPC, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        if "error" not in j:
            return j["result"]
        err = j["error"]
        time.sleep(1.5 * (attempt + 1))
    raise FetchError(f"{method}: {err}")


def rpc_batch(calls, size=30):
    """[(method, params)] -> results in order. Any error inside a batch falls back to a single, retried call."""
    out = []
    for i in range(0, len(calls), size):
        part = calls[i:i + size]
        r = http_json(RPC, [{"jsonrpc": "2.0", "id": k, "method": m, "params": p} for k, (m, p) in enumerate(part)])
        got = {x["id"]: x for x in r} if isinstance(r, list) else {}
        for k, (m, p) in enumerate(part):
            x = got.get(k)
            out.append(x["result"] if x and x.get("result") is not None else rpc(m, p))
    return out
