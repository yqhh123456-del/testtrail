"""Audit static test selection against a generated repository's unittest results."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
ENV = {
    **{key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
    "GIT_AUTHOR_NAME": "Testtrail audit",
    "GIT_AUTHOR_EMAIL": "audit@example.invalid",
    "GIT_COMMITTER_NAME": "Testtrail audit",
    "GIT_COMMITTER_EMAIL": "audit@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "PYTHONDONTWRITEBYTECODE": "1",
}
# Report outcomes without parsing runner text or relying on pytest.
COLLECT = '''
import json
import unittest

class Outcomes(unittest.TestResult):
    def __init__(self):
        super().__init__()
        self.status = {}

    def addSuccess(self, test):
        self.status[test.id()] = "pass"

    def addFailure(self, test, error):
        self.status[test.id()] = "fail"

    def addError(self, test, error):
        super().addError(test, error)

suite = unittest.defaultTestLoader.discover("tests", top_level_dir=".")
result = Outcomes()
suite.run(result)
if result.errors or len(result.status) != result.testsRun:
    raise SystemExit("unexpected unittest error or unsupported outcome in the audit fixture")
print(json.dumps(result.status, sort_keys=True))
'''

BASELINE = {
    "pricing.py": "def rate():\n    return 10\n",
    "settings.txt": "standard\n",
    "shop/__init__.py": "__all__ = ['discount']\n",
    "shop/discount.py": "amount = 5\n",
    "tests/test_discount_direct.py": (
        "import unittest\nfrom shop import discount\n\n"
        "class DirectDiscount(unittest.TestCase):\n"
        "    def test_amount(self):\n"
        "        self.assertEqual(discount.amount, 5)\n"
    ),
    "tests/test_discount_builtin.py": (
        "import unittest\n"
        "shop = __import__('shop', fromlist=['discount'])\n\n"
        "class BuiltinDiscount(unittest.TestCase):\n"
        "    def test_amount(self):\n"
        "        self.assertEqual(shop.discount.amount, 5)\n"
    ),
    "tests/test_discount_star.py": (
        "import unittest\nfrom shop import *\n\n"
        "class StarDiscount(unittest.TestCase):\n"
        "    def test_amount(self):\n"
        "        self.assertEqual(discount.amount, 5)\n"
    ),
    "tests/__init__.py": "",
    "tests/checkout/__init__.py": "",
    "tests/checkout/fixture.py": "from pricing import rate\n\ndef quote():\n    return rate() + 2\n",
    "tests/checkout/test_quote.py": (
        "import unittest\nfrom .fixture import quote\n\n"
        "class Quotes(unittest.TestCase):\n"
        "    def test_includes_fee(self):\n"
        "        self.assertEqual(quote(), 12)\n"
    ),
    "tests/test_rate.py": (
        "import unittest\nfrom pricing import rate\n\n"
        "class Pricing(unittest.TestCase):\n"
        "    def test_default_rate(self):\n"
        "        self.assertEqual(rate(), 10)\n"
    ),
    "tests/test_settings.py": (
        "import unittest\nfrom pathlib import Path\n\n"
        "class Settings(unittest.TestCase):\n"
        "    def test_default_plan(self):\n"
        "        self.assertEqual(Path('settings.txt').read_text().strip(), 'standard')\n"
    ),
    "tests/test_unrelated.py": (
        "import unittest\n\nclass Unrelated(unittest.TestCase):\n"
        "    def test_constant(self):\n"
        "        self.assertEqual('record'.upper(), 'RECORD')\n"
    ),
}

# Each case starts from the same commit so the impact under test stays isolated.
SCENARIOS = {
    "no_change": ("none", {}, ()),
    "source_and_indirect_fixture": (
        "selected", {"pricing.py": "def rate():\n    return 11\n"},
        ("tests/checkout/test_quote.py", "tests/test_rate.py"),
    ),
    "fixture_only": (
        "selected", {"tests/checkout/fixture.py": BASELINE["tests/checkout/fixture.py"].replace("+ 2", "+ 3")},
        ("tests/checkout/test_quote.py",),
    ),
    "added_test": ("selected", {
        "tests/test_added.py": (
            "import unittest\n\nclass NewTest(unittest.TestCase):\n"
            "    def test_feature_present(self):\n"
            "        self.assertTrue('feature'.startswith('fea'))\n"
        )
    }, ("tests/test_added.py",)),
    "package_reexports": (
        "selected", {"shop/discount.py": "amount = 6\n"},
        ("tests/test_discount_builtin.py", "tests/test_discount_direct.py",
         "tests/test_discount_star.py"),
    ),
    "non_python_input": ("full", {"settings.txt": "express\n"}, ("tests/test_settings.py",)),
}


def _command(cwd: Path, *args: str, env: dict[str, str] = ENV) -> str:
    return subprocess.run(
        args, cwd=cwd, env=env, capture_output=True, check=True,
        encoding="utf-8", errors="backslashreplace", timeout=20,
    ).stdout.strip()


def _write(repo: Path, files: dict[str, str]) -> None:
    for name, source in files.items():
        destination = repo / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(source, encoding="utf-8")


def _commit(repo: Path, label: str) -> None:
    _command(repo, "git", "add", "-A")
    _command(repo, "git", "commit", "-qm", label)


def _outcomes(repo: Path) -> dict[str, str]:
    return json.loads(_command(repo, sys.executable, "-B", "-c", COLLECT))


def _test_path(test: str) -> str:
    return test.rsplit(".", 2)[0].replace(".", "/") + ".py"


def _case(
    repo: Path, base: str, baseline: dict[str, str],
    decision: str, expected_paths: tuple[str, ...], testtrail: Path | None,
) -> dict:
    args = ("--repo", str(repo), "--base", base, "--format", "json")
    if testtrail is None:
        output = _command(PROJECT, sys.executable, "-B", "-m", "testtrail", *args)
    else:
        env = {key: value for key, value in ENV.items() if key not in {"PYTHONPATH", "PYTHONHOME"}}
        output = _command(repo, str(testtrail), *args, env=env)
    report = json.loads(output)
    head = _outcomes(repo)
    changed = sorted(test for test in head if head[test] != baseline.get(test))
    observed = {_test_path(test) for test in changed}
    selected = set(report["selected_tests"])
    missing = observed - selected
    additional = selected - observed
    expected_selection = {_test_path(test) for test in head} if decision == "full" else observed
    return {
        "decision": report["decision"],
        "expected_decision": decision,
        "expected_changed_test_paths": expected_paths,
        "changed_outcomes": [
            {"test": test, "base": baseline.get(test), "head": head[test]} for test in changed
        ],
        "selected_paths": sorted(selected),
        "missed_paths": sorted(missing),
        "additional_paths": sorted(additional),
        "passed": report["decision"] == decision and observed == set(expected_paths)
                  and selected == expected_selection,
    }


def run_audit(testtrail: Path | None = None) -> dict:
    cases = {}
    with tempfile.TemporaryDirectory(prefix=".verified-selection-", dir=PROJECT) as folder:
        repo = Path(folder)
        _command(repo, "git", "init", "-q", "--template=")
        _write(repo, BASELINE)
        _commit(repo, "baseline")
        base = _command(repo, "git", "rev-parse", "HEAD")
        baseline = _outcomes(repo)
        if len(baseline) != 7 or set(baseline.values()) != {"pass"}:
            raise ValueError("expected seven passing baseline tests")
        for name, (decision, edits, expected_paths) in SCENARIOS.items():
            _command(repo, "git", "switch", "-q", "--detach", base)
            if edits:
                _write(repo, edits)
                _commit(repo, name)
            cases[name] = _case(repo, base, baseline, decision, expected_paths, testtrail)
    return {"schema_version": 1, "passed": all(case["passed"] for case in cases.values()),
            "scenarios": cases}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Compare Testtrail's selections with observed unittest outcomes in a temporary Git repository.",
        epilog="Prints JSON with schema_version, an overall passed flag, and named scenarios "
               "with decisions, changed outcomes, selected, missed, and additional paths. "
               "Exit status 0 means all scenarios pass. Status 1 means a mismatch. "
               "Status 2 means the audit could not run.",
    )
    parser.add_argument("--testtrail", metavar="COMMAND_PATH", type=Path,
                        help="run an already-installed Testtrail executable instead of this checkout")
    args = parser.parse_args()
    executable = args.testtrail
    if executable is not None:
        executable = executable.absolute()
        if (not executable.is_file() or not os.access(executable, os.X_OK)
                or (os.name == "nt" and executable.suffix.lower() != ".exe")):
            parser.error("--testtrail must name an executable file (a .exe on Windows)")
    try:
        report = run_audit(executable)
    except subprocess.CalledProcessError as error:
        print(f"selection audit: subprocess failed: {error.stderr.strip() or error}", file=sys.stderr)
        return 2
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"selection audit: {error}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
