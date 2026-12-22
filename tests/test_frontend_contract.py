"""Every column a chart reads must exist in the published JSON, for every category, and every chart must be on the page."""
import json
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
SPEC_START = re.compile(r"^\s{4}(\w+): \{ file: '(\w+)'", re.M)


def read(*p):
    with open(os.path.join(ROOT, *p), encoding="utf-8") as f:
        return f.read()


def chart_specs():
    src = read("assets", "app.js")
    body = src[src.index("const SPECS"):]
    starts = list(SPEC_START.finditer(body))
    out = {}
    for i, m in enumerate(starts):
        block = body[m.start(): starts[i + 1].start() if i + 1 < len(starts) else len(body)].split("\n  };", 1)[0]
        out[m.group(1)] = {"file": m.group(2), "scoped": "scoped: true" in block, "keys": set(re.findall(r"\bk: '(\w+)'", block))}
    return out


class FrontendContract(unittest.TestCase):
    def test_specs_parsed(self):
        self.assertEqual(len(chart_specs()), 9)

    def test_every_chart_column_exists(self):
        problems = []
        scopes = re.findall(r'<option value="(\w+)"', read("index.html"))
        for cid, s in chart_specs().items():
            f = json.loads(read("data", s["file"] + ".json"))
            for name, block in ([(c, f.get(c)) for c in scopes] if s["scoped"] else [("", f)]):
                if not block or "dates" not in block:
                    problems.append(f"{cid}: no '{name or 'dates'}' in {s['file']}.json")
                    continue
                for k in s["keys"]:
                    if k not in block:
                        problems.append(f"{cid}: column '{k}' missing in {s['file']}.json {name}")
                    elif len(block[k]) != len(block["dates"]):
                        problems.append(f"{cid}: column '{k}' has the wrong length")
        self.assertEqual(problems, [])

    def test_page_places_every_chart(self):
        placed = [c for g in re.findall(r'data-charts="([^"]+)"', read("index.html")) for c in g.split(",")]
        self.assertEqual(sorted(placed), sorted(chart_specs()))

    def test_categories_match_registry(self):
        reg = json.loads(read("data", "registry.json"))
        opts = dict(re.findall(r'<option value="(\w+)">([^<]+)<', read("index.html")))
        opts.pop("all")
        self.assertEqual(opts, reg["categories"])
        groups = dict(re.findall(r"k: 'g_(\w+)', label: '([^']+)'", read("assets", "app.js")))
        self.assertEqual(groups, reg["groups"])

    def test_no_long_dashes_or_secrets(self):
        for p in (("index.html",), ("assets", "app.js"), ("README.md",), ("data", "registry.json"), ("data", "findings.json"), ("data", "validation.json")):
            t = read(*p)
            self.assertNotRegex(t, "[\u2013\u2014]", p)
            self.assertNotRegex(t, r"(?i)(api[_-]?key|secret|bearer)\s*[:=]\s*['\"][A-Za-z0-9]{12,}", p)

    def test_kpis_match_series(self):
        k, m = json.loads(read("data", "kpis.json")), json.loads(read("data", "market.json"))["all"]
        self.assertAlmostEqual(k["value"]["value"], m["value"][-1], delta=2)
        self.assertAlmostEqual(k["net_issuance_30d"]["value"], sum(m["flow"][-30:]), delta=40)
        self.assertAlmostEqual(k["transfers_30d"]["value"], sum(m["transfers"][-30:]), delta=40)


if __name__ == "__main__":
    unittest.main()
