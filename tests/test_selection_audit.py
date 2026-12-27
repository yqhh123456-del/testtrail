import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_git_cli import ENV, PROJECT


class SelectionAuditTests(unittest.TestCase):
    def audit(self, *options, env=ENV):
        return subprocess.run(
            [sys.executable, "-B", str(PROJECT / "scripts" / "selection_audit.py"), *options],
            cwd=PROJECT, env=env, capture_output=True, text=True, check=False, timeout=40,
        )

    def test_checks_actual_unittest_failures_and_clean_fallback(self):
        result = self.audit()
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        report = json.loads(result.stdout)
        self.assertEqual(report["schema_version"], 1)
        self.assertTrue(report["passed"])
        scenarios = report["scenarios"]
        self.assertEqual(scenarios["source_and_indirect_fixture"]["selected_paths"],
                         ["tests/checkout/test_quote.py", "tests/test_rate.py"])
        self.assertEqual(scenarios["fixture_only"]["selected_paths"], ["tests/checkout/test_quote.py"])
        self.assertEqual(scenarios["added_test"]["changed_outcomes"], [
            {"test": "tests.test_added.NewTest.test_feature_present", "base": None, "head": "pass"},
        ])
        reexports = scenarios["package_reexports"]
        self.assertEqual(reexports["selected_paths"], [
            "tests/test_discount_builtin.py", "tests/test_discount_direct.py",
            "tests/test_discount_star.py",
        ])
        self.assertEqual(reexports["missed_paths"], [])
        self.assertTrue(all(change["head"] == "fail" for change in reexports["changed_outcomes"]))
        fallback = scenarios["non_python_input"]
        self.assertEqual(fallback["decision"], "full")
        self.assertEqual(fallback["changed_outcomes"], [
            {"test": "tests.test_settings.Settings.test_default_plan", "base": "pass", "head": "fail"},
        ])
        self.assertEqual(fallback["missed_paths"], [])

    def test_missing_executable_has_a_usage_error(self):
        result = self.audit("--testtrail", str(PROJECT / "missing-testtrail"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("must name an executable file", result.stderr)

    @unittest.skipIf(os.name == "nt", "this fixture is a POSIX shebang executable")
    def test_installed_executable_with_spaces_receives_arguments_from_the_sandbox(self):
        with tempfile.TemporaryDirectory(prefix=".verified-installed-audit-", dir=PROJECT) as folder:
            executable = Path(folder) / "installed testtrail"
            log_path = Path(folder) / "observed.jsonl"
            executable.write_text(
                "#!/usr/bin/env python3\n"
                "import json, os, sys\n"
                "assert 'PYTHONPATH' not in os.environ\n"
                f"with open({str(log_path)!r}, 'a', encoding='utf-8') as log:\n"
                "    log.write(json.dumps([os.getcwd(), sys.argv[1:]]) + '\\n')\n"
                f"os.chdir({str(PROJECT)!r})\n"
                f"os.execv({sys.executable!r}, "
                f"[{sys.executable!r}, '-B', '-m', 'testtrail', *sys.argv[1:]])\n",
                encoding="utf-8",
            )
            executable.chmod(0o700)
            result = self.audit("--testtrail", str(executable), env=dict(ENV, PYTHONPATH=str(PROJECT)))
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            scenarios = json.loads(result.stdout)["scenarios"]
            invocations = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(invocations), len(scenarios))
            for cwd, argv in invocations:
                self.assertTrue(Path(cwd).name.startswith(".verified-selection-"))
                self.assertEqual(argv, ["--repo", cwd, "--base", argv[3], "--format", "json"])
