"""Small coding tasks with a hidden check: (prompt, files, hidden test).

The hidden test is copied in only after the agent has finished.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Task:
    name: str
    prompt: str
    files: dict[str, str]
    hidden: str


# 1. Find and fix a bug from a failing test.
_CART = '''"""A shopping cart. Prices are whole cents."""

from shop.discounts import discount_for
from shop.tax import with_tax


class Cart:
    def __init__(self, country="TH"):
        self.country = country
        self.items = []

    def add(self, name, cents, count=1):
        if count < 1:
            raise ValueError("count must be at least 1")
        self.items.append((name, cents, count))

    def subtotal(self):
        return sum(cents * count for _, cents, count in self.items)

    def total(self):
        before = self.subtotal()
        return with_tax(before - discount_for(before), self.country)
'''
_DISCOUNTS = '''"""Discounts by order size.

From 100.00 the customer gets 5% off, from 500.00 it is 10%.
A discount is rounded down to whole cents.
"""

STEPS = [(10_000, 5), (50_000, 10)]


def discount_for(cents):
    percent = 0
    for start, off in STEPS:
        if cents > start:
            percent = off
    return round(cents * percent / 100)
'''
_TAX = '''RATES = {"TH": 7, "DE": 19, "US": 0}


def with_tax(cents, country):
    return cents + cents * RATES[country] // 100
'''
_CART_TEST = '''import unittest

from shop.cart import Cart


class CartTest(unittest.TestCase):
    def test_small_order(self):
        c = Cart("US")
        c.add("pen", 250, 2)
        self.assertEqual(c.total(), 500)

    def test_discount_starts_at_100(self):
        c = Cart("US")
        c.add("lamp", 10_000)
        self.assertEqual(c.total(), 9_500)


if __name__ == "__main__":
    unittest.main()
'''
_CART_HIDDEN = '''import unittest

from shop.cart import Cart
from shop.discounts import discount_for


class Hidden(unittest.TestCase):
    def test_edges(self):
        self.assertEqual([discount_for(c) for c in (9_999, 10_000, 49_999, 50_000)], [0, 500, 2_499, 5_000])

    def test_rounds_down(self):
        self.assertEqual(discount_for(10_019), 500)
        self.assertEqual(discount_for(10_030), 501)

    def test_with_tax(self):
        c = Cart("DE")
        c.add("desk", 50_000)
        self.assertEqual(c.total(), 53_550)
'''

BUGFIX = Task(
    "bugfix",
    "A test fails (run: python3 -m unittest). Fix the cause in the shop package so that the code does what its documentation says. "
    "Don't change the tests.",
    {"shop/__init__.py": "", "shop/cart.py": _CART, "shop/discounts.py": _DISCOUNTS, "shop/tax.py": _TAX, "test_cart.py": _CART_TEST},
    _CART_HIDDEN)


# 2. The same change in many files.
def _module(name: str, key: str) -> str:
    return f'''"""The {name} part."""

from app.config import load_cfg


def {name}_setting(path):
    cfg = load_cfg(path)
    return cfg.get("{key}")


def {name}_enabled(path):
    """True unless load_cfg finds {key} switched off."""
    return load_cfg(path).get("{key}") != "off"
'''


_PARTS = {"mail": "mail_host", "queue": "queue_url", "cache": "cache_dir", "search": "search_index", "billing": "billing_plan"}
_CONFIG = '''"""Reads key=value files."""


def load_cfg(path):
    out = {}
    with open(path) as f:
        for line in f:
            if "=" in line:
                key, value = line.split("=", 1)
                out[key.strip()] = value.strip()
    return out
'''
_RENAME_TEST = '''import tempfile
import unittest

from app import mail


class MailTest(unittest.TestCase):
    def test_setting(self):
        with tempfile.NamedTemporaryFile("w", suffix=".cfg") as f:
            f.write("mail_host = example\\n")
            f.flush()
            self.assertEqual(mail.mail_setting(f.name), "example")
'''
_RENAME_HIDDEN = '''import importlib
import pathlib
import tempfile
import unittest

from app.config import load_settings


class Hidden(unittest.TestCase):
    def file(self, text):
        f = tempfile.NamedTemporaryFile("w", suffix=".cfg", delete=False)
        f.write(text)
        f.close()
        return f.name

    def test_old_name_is_gone(self):
        here = pathlib.Path(__file__).parent
        files = [*here.glob("app/*.py"), here / "README.md"]
        self.assertEqual([f.name for f in files if "load_cfg" in f.read_text()], [])

    def test_strict(self):
        bad = self.file("a = 1\\nnonsense\\n")
        self.assertEqual(load_settings(bad), {"a": "1"})
        with self.assertRaises(ValueError):
            load_settings(bad, strict=True)
        self.assertEqual(load_settings(self.file("a = 1\\n\\n"), strict=True), {"a": "1"})

    def test_parts(self):
        for part, key in PARTS.items():
            m = importlib.import_module(f"app.{part}")
            self.assertEqual(getattr(m, f"{part}_setting")(self.file(f"{key} = off\\n")), "off")
            self.assertFalse(getattr(m, f"{part}_enabled")(self.file(f"{key} = off\\n")))
'''

RENAME = Task(
    "rename",
    "Rename load_cfg to load_settings everywhere in this project, documentation and docstrings included. Also give it an optional "
    "argument strict=False: with strict=True, a line that is not blank and has no = raises ValueError. Run the tests at the end "
    "(python3 -m unittest).",
    {"app/__init__.py": "", "app/config.py": _CONFIG, **{f"app/{n}.py": _module(n, k) for n, k in _PARTS.items()},
     "README.md": "# App\n\nSettings are read with `load_cfg(path)` from `app/config.py`.\n", "test_app.py": _RENAME_TEST},
    _RENAME_HIDDEN + f"\n\nPARTS = {_PARTS!r}\n")


# 3. Add something to a long file.
def _report(n: int) -> str:
    return f'''
def report_{n:02d}(rows):
    """Report {n}: the sum and the largest of column {n % 5}."""
    values = [row[{n % 5}] for row in rows]
    total = sum(values)
    largest = max(values, default=0)
    return {{"name": "report_{n:02d}", "total": total, "largest": largest}}
'''


_REPORTS = '''"""Reports over rows of five numbers.

Use: python3 reports.py NAME FILE
"""

import csv
import sys


def read_rows(path):
    with open(path, newline="") as f:
        return [[int(v) for v in row] for row in csv.reader(f)]
''' + "".join(_report(n) for n in range(60)) + '''

REPORTS = {name: f for name, f in list(globals().items()) if name.startswith("report_")}


def as_text(result):
    return "\\n".join(f"{key}: {value}" for key, value in result.items())


def main(argv):
    if len(argv) != 2 or argv[0] not in REPORTS:
        print("use: reports.py NAME FILE", file=sys.stderr)
        return 2
    print(as_text(REPORTS[argv[0]](read_rows(argv[1]))))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''
_FEATURE_HIDDEN = '''import json
import subprocess
import sys
import tempfile
import unittest


def run(*args):
    return subprocess.run([sys.executable, "reports.py", *args], capture_output=True, text=True)


class Hidden(unittest.TestCase):
    def setUp(self):
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as f:
            f.write("1,2,3,4,5\\n6,7,8,9,10\\n")
        self.path = f.name

    def test_text_stays(self):
        self.assertEqual(run("report_07", self.path).stdout, "name: report_07\\ntotal: 11\\nlargest: 8\\nsmallest: 3\\n")

    def test_json(self):
        r = run("--json", "report_07", self.path)
        self.assertEqual(json.loads(r.stdout), {"name": "report_07", "total": 11, "largest": 8, "smallest": 3})

    def test_only_report_07_has_smallest(self):
        self.assertNotIn("smallest", json.loads(run("--json", "report_12", self.path).stdout))

    def test_wrong_use(self):
        self.assertEqual(run("--json").returncode, 2)
        self.assertEqual(run("nope", self.path).returncode, 2)
'''

FEATURE = Task(
    "feature",
    "In reports.py: make report_07 also return the smallest value, as \"smallest\" after \"largest\" (0 if there are no rows). "
    "And add a --json option, given before NAME, that prints the result as JSON instead of text. Without it the output format stays "
    "as it is. Keep exit code 2 for wrong use, and update the usage text. Try it out before you finish.",
    {"reports.py": _REPORTS, "sample.csv": "1,2,3,4,5\n6,7,8,9,10\n"},
    _FEATURE_HIDDEN)

TASKS = (BUGFIX, RENAME, FEATURE)

# What a correct solution looks like, to test the hidden checks themselves.
SOLUTIONS = {
    "bugfix": [("shop/discounts.py", "cents > start", "cents >= start"),
               ("shop/discounts.py", "round(cents * percent / 100)", "cents * percent // 100")],
    "rename": [*((f, "load_cfg", "load_settings") for f in ("README.md", "app/config.py", *(f"app/{n}.py" for n in _PARTS))),
               ("app/config.py", "(path):", "(path, strict=False):"),
               ("app/config.py", "= value.strip()\n", "= value.strip()\n            elif strict and line.strip():\n"
                                                      "                raise ValueError(line)\n")],
    "feature": [("reports.py", '"name": "report_07", "total": total, "largest": largest',
                 '"name": "report_07", "total": total, "largest": largest, "smallest": min(values, default=0)'),
                ("reports.py", "import csv\n", "import csv\nimport json\n"),
                ("reports.py", "def main(argv):\n", 'def main(argv):\n    js = argv[:1] == ["--json"]\n    argv = argv[js:]\n'),
                ("reports.py", "print(as_text(", "print((json.dumps if js else as_text)(")],
}
