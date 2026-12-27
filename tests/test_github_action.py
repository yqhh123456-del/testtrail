import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import test_git_cli
from scripts.github_action import _summary
from testtrail.evidence import MAX_EVIDENCE_SHARDS
from testtrail.model import Result


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_git_cli.GitTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.root = self.fixture.repo
        self.fixture.put("src/pier/rates.py", "fee = 3\n")
        self.head = self.fixture.commit("rate update")

    def action(self, **options):
        env = dict(test_git_cli.ENV, GITHUB_WORKSPACE=str(self.root), RUNNER_TEMP=str(self.root),
                   GITHUB_OUTPUT=str(self.root / "outputs"),
                   GITHUB_STEP_SUMMARY=str(self.root / "summary"),
                   TESTTRAIL_BASE=self.fixture.base, TESTTRAIL_HEAD=self.head)
        env.update(options)
        return subprocess.run(
            [sys.executable, "-I", "-B", str(test_git_cli.PROJECT / "scripts/github_action.py")],
            cwd=self.root, env=env, capture_output=True, text=True, timeout=15, check=False,
        )

    def test_action_writes_summary_and_machine_outputs(self):
        run = self.action()
        self.assertEqual(run.returncode, 0, run.stderr)
        outputs = dict(line.split("=", 1) for line in (self.root / "outputs").read_text().splitlines())
        self.assertEqual(outputs["decision"], "selected")
        self.assertEqual(outputs["traced"], "1")
        report = json.loads(Path(outputs["report"]).read_text())
        self.assertEqual(report["selected_tests"], ["tests/test_rates.py"])
        self.assertIn("**Decision: SELECTED**", (self.root / "summary").read_text())

    def test_action_rejects_path_outside_checkout_workspace(self):
        run = self.action(TESTTRAIL_REPOSITORY="..")
        self.assertEqual(run.returncode, 2)
        self.assertIn("inside GITHUB_WORKSPACE", run.stderr)
        self.assertFalse((self.root / "outputs").exists())

    def test_evidence_adds_test_to_composite_action_outputs(self):
        evidence = {
            "schema_version": 1,
            "base": self.fixture.base,
            "files": {"src/pier/rates.py": ["tests/test_other.py"]},
        }
        (self.root / "trail.json").write_text(json.dumps(evidence), encoding="utf-8")
        run = self.action(TESTTRAIL_EVIDENCE="trail.json")
        self.assertEqual(run.returncode, 0, run.stderr)
        outputs = dict(line.split("=", 1) for line in (self.root / "outputs").read_text().splitlines())
        self.assertEqual(outputs["traced"], "2")
        report = json.loads(Path(outputs["report"]).read_text())
        self.assertEqual(report["selected_tests"], ["tests/test_other.py", "tests/test_rates.py"])
        self.assertIn("Observed on base", (self.root / "summary").read_text())

    def test_summary_falls_back_to_counts_on_large_reports(self):
        changed = tuple(f"docs/{number}-name.md" for number in range(100))
        result = Result("a", "b", "full", changed, (), ("test_one.py",), (), ("known gap",))
        with patch("scripts.github_action.SUMMARY_BYTES", 256):
            summary = _summary(result)
        self.assertLess(len(summary.encode("utf-8")), 256)
        self.assertIn("**Decision: FULL**", summary)
        self.assertIn("JSON output file", summary)

    def test_input_remains_data_and_cannot_launch_commands(self):
        run = self.action(TESTTRAIL_BASE="HEAD; touch marker")
        self.assertEqual(run.returncode, 2)
        self.assertNotIn("Traceback", run.stderr)
        self.assertFalse((self.root / "marker").exists())

    def test_portable_checkout_roots_and_patterns_with_unicode(self):
        self.fixture.put("components/billing/fees.py", "fee = 1\n")
        self.fixture.put("checks/check_账单.py", "import fees\n")
        self.fixture.put("docs/价格.md", "unused by Python\n")
        base = self.fixture.commit("add portable layout")
        self.fixture.put("components/billing/fees.py", "fee = 2\n")
        self.fixture.put("docs/价格.md", "updated documentation\n")
        head = self.fixture.commit("edit both inputs")
        checkout = self.root / "packages" / "商店"
        self.fixture.git("clone", self.root.as_uri(), str(checkout))
        run = self.action(
            TESTTRAIL_REPOSITORY="packages\\商店", TESTTRAIL_BASE=base, TESTTRAIL_HEAD=head,
            TESTTRAIL_ROOTS="\ncomponents\\billing\r\nsrc\n",
            TESTTRAIL_TEST_GLOBS="checks\\check_*.py\n",
            TESTTRAIL_IGNORE="\ndocs\\*.md\n",
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        outputs = dict(line.split("=", 1) for line in (self.root / "outputs").read_text().splitlines())
        report = json.loads(Path(outputs["report"]).read_text())
        self.assertEqual(report["selected_tests"], ["checks/check_账单.py"])
        self.assertEqual(report["ignored_paths"], ["docs/价格.md"])

    def test_multiple_evidence_artifacts_support_portable_paths(self):
        for name, path in (("第一", "tests/test_other.py"), ("second", "tests/test_rates.py")):
            self.fixture.put(f"data/{name}.json", json.dumps({
                "schema_version": 1, "base": self.fixture.base,
                "files": {"src/pier/rates.py": [path]},
            }))
        run = self.action(TESTTRAIL_EVIDENCE="data\\第一.json\r\n\ndata\\second.json\n")
        self.assertEqual(run.returncode, 0, run.stderr)
        outputs = dict(line.split("=", 1) for line in (self.root / "outputs").read_text().splitlines())
        traces = json.loads(Path(outputs["report"]).read_text())["traced_tests"]
        self.assertEqual({trace["test"]: trace["observed_paths"] for trace in traces}, {
            "tests/test_other.py": ["src/pier/rates.py"],
            "tests/test_rates.py": ["src/pier/rates.py"],
        })
        self.fixture.put("data/stale.json", json.dumps({
            "schema_version": 1, "base": self.head, "files": {},
        }))
        run = self.action(TESTTRAIL_EVIDENCE="data\\第一.json\ndata\\stale.json")
        self.assertEqual(run.returncode, 2)
        self.assertIn("does not match merge baseline", run.stderr)

    def test_evidence_shard_limit_precedes_file_reads(self):
        paths = "\n".join("absent.json" for _ in range(MAX_EVIDENCE_SHARDS + 1))
        run = self.action(TESTTRAIL_EVIDENCE=paths)
        self.assertEqual(run.returncode, 2)
        self.assertIn(f"cannot merge more than {MAX_EVIDENCE_SHARDS}", run.stderr)

    @unittest.skipIf(os.name == "nt", "symlink creation can require privileges on Windows")
    def test_checkout_and_evidence_symlinks_cannot_leave_boundaries(self):
        outside = self.root.parent
        (self.root / "linked-checkout").symlink_to(outside, target_is_directory=True)
        (self.root / "linked.json").symlink_to(outside / "not-in-checkout.json")
        checkout = self.action(TESTTRAIL_REPOSITORY="linked-checkout")
        self.assertEqual(checkout.returncode, 2)
        self.assertIn("inside GITHUB_WORKSPACE", checkout.stderr)
        evidence = self.action(TESTTRAIL_EVIDENCE="linked.json")
        self.assertEqual(evidence.returncode, 2)
        self.assertIn("evidence must be inside the repository", evidence.stderr)
        self.assertFalse((self.root / "outputs").exists())

    def test_absolute_or_foreign_input_has_an_actionable_error(self):
        for options, label in (
            ({"TESTTRAIL_REPOSITORY": "Z:\\foreign\\checkout"}, "GITHUB_WORKSPACE"),
            ({"TESTTRAIL_EVIDENCE": "Z:\\foreign\\trail.json"}, "evidence"),
            ({"TESTTRAIL_ROOTS": "/absolute/source"}, "import roots"),
            ({"TESTTRAIL_TEST_GLOBS": "..\\outside\\check_*.py"}, "test globs"),
            ({"TESTTRAIL_IGNORE": "Z:\\foreign\\*.md"}, "ignore globs"),
        ):
            with self.subTest(options=options):
                run = self.action(**options)
                self.assertEqual(run.returncode, 2)
                self.assertIn(label, run.stderr)
                self.assertNotIn("Traceback", run.stderr)

    def test_shallow_checkout_advises_how_to_restore_missing_base(self):
        checkout = self.root / "shallow"
        self.fixture.git("clone", "--depth=1", self.root.as_uri(), str(checkout))
        run = self.action(TESTTRAIL_REPOSITORY="shallow", TESTTRAIL_HEAD="HEAD")
        self.assertEqual(run.returncode, 2)
        self.assertIn("checkout is shallow", run.stderr)
        self.assertIn("fetch-depth: 0 on actions/checkout", run.stderr)
        self.assertFalse((self.root / "outputs").exists())

    def test_summary_does_not_consume_lines_after_crossing_the_budget(self):
        result = Result("a", "b", "full", (), (), (), (), ())

        def oversized(_):
            yield "价" * 100
            raise AssertionError("summary should stop consuming lines after crossing the byte limit")

        with patch("scripts.github_action.SUMMARY_BYTES", 256), patch(
            "scripts.github_action.iter_markdown_lines", side_effect=oversized
        ):
            summary = _summary(result)
        self.assertIn("JSON output file", summary)
