"""Exercise coverage, reporting, and execution across real Git revisions."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

from test_git_cli import ENV, PROJECT


RATES = "src/pier/rates.py"
STATIC = "tests/test_static.py"
RUNTIME = "tests/test_runtime flow.py"
UNRELATED = "tests/test_unrelated.py"

# Collect real line events from the small fixture and emit coverage.py's context shape.
COLLECT = """
import json
import runpy
import sys
from pathlib import Path

source = Path("src/pier/rates.py").resolve()
contexts = {}
for test_path in sys.argv[1:]:
    for name, function in runpy.run_path(test_path).items():
        if not name.startswith("test_"):
            continue
        context = f"{test_path}::{name}|run"

        def observe(frame, event, arg):
            if event == "line" and Path(frame.f_code.co_filename).resolve() == source:
                contexts.setdefault(str(frame.f_lineno), set()).add(context)
            return observe

        sys.settrace(observe)
        try:
            function()
        finally:
            sys.settrace(None)
print(json.dumps({
    "meta": {"show_contexts": True},
    "files": {"src/pier/rates.py": {
        "contexts": {line: sorted(hits) for line, hits in contexts.items()}
    }},
}))
"""

# Stand in for pytest's process boundary without installing an optional dependency.
PYTEST = """
import json
import os
import sys
from pathlib import Path

with Path(os.environ["TESTTRAIL_RUN_LOG"]).open("a", encoding="utf-8") as log:
    log.write(json.dumps([os.getcwd(), sys.argv[1:], os.environ["PYTHONDONTWRITEBYTECODE"]]) + "\\n")
arguments = sys.argv[1:]
for argument in arguments:
    if argument.startswith("--junitxml="):
        artifact = Path(argument.split("=", 1)[1])
        artifact.write_text('<testsuite name="pytest-fixture" tests="2"/>', encoding="utf-8")
key = "TESTTRAIL_FOCUSED_EXIT" if "--" in arguments else "TESTTRAIL_FULL_EXIT"
raise SystemExit(int(os.environ.get(key, "0")))
"""


class ReleaseIntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix=".verified-release-", dir=PROJECT)
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.repo = self.folder / "checkout"
        self.repo.mkdir()
        self.git("init", "-q", "--initial-branch=trunk", "--template=")
        self.put(RATES, "def fee():\n    return 10\n")
        self.put(STATIC, "from pier.rates import fee\n\ndef test_static():\n    assert fee() > 0\n")
        self.put(RUNTIME,
                 'import runpy\n\ndef test_runtime():\n'
                 '    assert runpy.run_path("src/pier/rates.py")["fee"]() > 0\n')
        self.put(UNRELATED, "def test_unrelated():\n    assert True\n")
        self.base = self.commit("base")
        collected = subprocess.run(
            [sys.executable, "-B", "-c", COLLECT, STATIC, RUNTIME],
            cwd=self.repo, env=dict(ENV, PYTHONPATH=str(self.repo / "src")),
            capture_output=True, text=True, check=True, timeout=15,
        )
        self.coverage = self.folder / "coverage.json"
        self.coverage.write_text(collected.stdout, encoding="utf-8")
        captured = self.success("--base", self.base, "--capture-coverage", str(self.coverage))
        self.evidence = self.folder / "evidence.json"
        self.evidence.write_text(captured, encoding="utf-8")
        self.put(RATES, "def fee():\n    return 11\n")
        self.head = self.commit("change rate")

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=ENV, capture_output=True, text=True,
            check=True, timeout=15,
        ).stdout.strip()

    def put(self, path, source):
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(source, encoding="utf-8")

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def cli(self, *args, env=ENV):
        return subprocess.run(
            [sys.executable, "-B", "-m", "testtrail", "--repo", str(self.repo), *args],
            cwd=PROJECT, env=env, capture_output=True, text=True, timeout=15, check=False,
        )

    def success(self, *args):
        process = self.cli(*args)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stderr, "")
        return process.stdout

    def assert_cli_error(self, process, message):
        self.assertEqual(process.returncode, 2, process.stderr)
        self.assertEqual(process.stdout, "")
        self.assertIn(message, process.stderr)
        self.assertNotIn("Traceback", process.stderr)

    def evidence_args(self):
        return ("--base", self.base, "--evidence", str(self.evidence))

    def fake_pytest_environment(self):
        site = self.folder / "optional-dependency"
        site.mkdir()
        (site / "pytest.py").write_text(PYTEST, encoding="utf-8")
        info = site / "pytest-99.0.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(
            "Metadata-Version: 2.1\nName: pytest\nVersion: 99.0\n", encoding="utf-8"
        )
        log = self.folder / "pytest-runs.jsonl"
        return dict(ENV, PYTHONPATH=str(site), TESTTRAIL_RUN_LOG=str(log)), log

    def test_runtime_evidence_adds_a_test_across_all_report_formats(self):
        artifact = json.loads(self.evidence.read_text(encoding="utf-8"))
        self.assertEqual(artifact, {
            "schema_version": 1, "base": self.base, "files": {RATES: [RUNTIME, STATIC]},
        })
        static_only = json.loads(self.success("--base", self.base, "--format", "json"))
        self.assertEqual(static_only["selected_tests"], [STATIC])
        report = json.loads(self.success(*self.evidence_args(), "--format", "json"))
        self.assertEqual(report, {
            "schema_version": 1, "base": self.base, "head": self.head, "decision": "selected",
            "changed_paths": [RATES], "ignored_paths": [],
            "discovered_tests": [RUNTIME, STATIC, UNRELATED],
            "selected_tests": [RUNTIME, STATIC], "reasons": [],
            "evidence": {"base": self.base, "matched_observations": 2},
            "traced_tests": [
                {"test": STATIC, "trail": [RATES, STATIC], "revision": "head",
                 "observed_paths": [RATES]},
                {"test": RUNTIME, "trail": [], "revision": "base", "observed_paths": [RATES]},
            ],
        })
        card = self.success(*self.evidence_args())
        self.assertIn("1 file changed  →  2/3 test files traced", card)
        self.assertIn(f"  {STATIC}\n    rates.py → test_static.py\n    observed on base: {RATES}", card)
        self.assertIn(f"  {RUNTIME}  [base]\n    observed on base: {RATES}", card)
        markdown = self.success(*self.evidence_args(), "--format", "markdown")
        self.assertIn("**Decision: SELECTED** · 1 changed · 2/3 test files traced", markdown)
        self.assertIn(f"- ` {RATES} ` → ` {STATIC} ` · head", markdown)
        self.assertIn(f"- ` {RUNTIME} `\n  - Observed on base: ` {RATES} `", markdown)

    def test_evidence_does_not_clear_full_suite_triggers(self):
        self.put("pyproject.toml", '[tool.pytest.ini_options]\naddopts = "-q"\n')
        full_head = self.commit("change runner configuration")
        report = json.loads(self.success(*self.evidence_args(), "--format", "json"))
        self.assertEqual(report["decision"], "full")
        self.assertEqual(report["selected_tests"], [RUNTIME, STATIC, UNRELATED])
        self.assertEqual(report["reasons"], ["pyproject.toml: non-Python input changed"])
        self.assertEqual({trace["test"] for trace in report["traced_tests"]}, {STATIC, RUNTIME})
        plan = json.loads(self.success(*self.evidence_args(), "--pytest-plan", "--full-after"))
        self.assertEqual(plan["head"], full_head)
        self.assertEqual(plan["decision"], "full")
        self.assertEqual(plan["analysis_reasons"], report["reasons"])
        self.assertEqual(plan["commands"], [
            {"phase": "full", "argv": [sys.executable, "-m", "pytest"]},
        ])

    def test_ci_shards_merge_deterministically_and_preserve_full_suite(self):
        raw = json.loads(self.coverage.read_text(encoding="utf-8"))
        contexts = raw["files"][RATES]["contexts"]
        shards = []
        for name, test_path in (("one", STATIC), ("two", RUNTIME)):
            raw["files"][RATES]["contexts"] = {
                line: [context for context in hits if context.startswith(f"{test_path}::")]
                for line, hits in contexts.items()
            }
            coverage = self.folder / f"coverage {name}.json"
            coverage.write_text(json.dumps(raw), encoding="utf-8")
            shard = self.folder / f"evidence {name}.json"
            shard.write_text(
                self.success("--base", self.base, "--capture-coverage", str(coverage)),
                encoding="utf-8",
            )
            shards.append(shard)

        def merge(*inputs):
            return subprocess.run(
                [sys.executable, "-B", "-m", "testtrail",
                 *(f"--merge-evidence={path}" for path in inputs)],
                cwd=self.folder, env=dict(ENV, PYTHONPATH=str(PROJECT), PATH=""),
                capture_output=True, text=True, timeout=15, check=False,
            )

        merged = merge(*shards, shards[0])
        self.assertEqual(merged.returncode, 0, merged.stderr)
        self.assertEqual(merged.stdout, merge(*reversed(shards)).stdout)
        self.assertEqual(merged.stdout, self.evidence.read_text(encoding="utf-8"))
        merged_file = self.folder / "merged.json"
        merged_file.write_text(merged.stdout, encoding="utf-8")
        foreign = json.loads(merged.stdout)
        foreign["base"] = self.head
        foreign_file = self.folder / "foreign.json"
        foreign_file.write_text(json.dumps(foreign), encoding="utf-8")
        mismatch = merge(shards[0], foreign_file)
        self.assertEqual(mismatch.returncode, 2)
        self.assertEqual(mismatch.stdout, "")
        self.assertIn(self.base, mismatch.stderr)
        self.assertIn(self.head, mismatch.stderr)

        repeated = tuple(f"--evidence={path}" for path in shards)
        report_args = ("--base", self.base, "--format", "json")
        report = json.loads(self.success(*report_args, *repeated))
        self.assertEqual(report["selected_tests"], [RUNTIME, STATIC])
        self.assertEqual(report["evidence"], {"base": self.base, "matched_observations": 2})
        self.assertEqual(report, json.loads(self.success(*report_args, "--evidence", str(merged_file))))

        self.put("settings.toml", "active = true\n")
        self.commit("change non-Python input")
        full = json.loads(self.success(*report_args, *repeated))
        self.assertEqual(full["decision"], "full")
        self.assertEqual(full["selected_tests"], [RUNTIME, STATIC, UNRELATED])
        self.assertIn("settings.toml: non-Python input changed", full["reasons"])
        self.assertEqual(full["evidence"], report["evidence"])

    def test_stale_evidence_and_missing_coverage_contexts_are_actionable(self):
        self.assert_cli_error(
            self.cli("--base", self.head, "--evidence", str(self.evidence), "--format", "json"),
            f"evidence baseline {self.base} does not match comparison base {self.head}",
        )
        self.coverage.write_text('{"meta":{"show_contexts":false},"files":{}}', encoding="utf-8")
        self.assert_cli_error(
            self.cli("--base", self.base, "--capture-coverage", str(self.coverage)),
            "coverage json --show-contexts",
        )
        self.assert_cli_error(
            self.cli("--base", self.base, "--full-after"), "requires --run-pytest or --pytest-plan"
        )

    def test_pytest_plan_matches_real_focused_and_full_child_processes(self):
        env, log = self.fake_pytest_environment()
        options = ("-q", "-k", "shipping and not slow")
        forwarded = tuple(f"--pytest-arg={option}" for option in options)
        plan_process = self.cli(
            *self.evidence_args(), "--pytest-plan", "--full-after", *forwarded, env=env
        )
        self.assertEqual(plan_process.returncode, 0, plan_process.stderr)
        self.assertFalse(log.exists())
        plan = json.loads(plan_process.stdout)
        focused = ["--", f"./{RUNTIME}", f"./{STATIC}"]
        self.assertEqual(plan, {
            "schema_version": 1, "decision": "selected", "head": self.head, "cwd": str(self.repo),
            "reason": None, "analysis_reasons": [],
            "commands": [
                {"phase": "focused", "argv": [sys.executable, "-m", "pytest", *options, *focused]},
                {"phase": "full", "argv": [sys.executable, "-m", "pytest", *options]},
            ],
        })
        run = self.cli(
            *self.evidence_args(), "--run-pytest", "--full-after", *forwarded,
            env=dict(env, TESTTRAIL_FOCUSED_EXIT="1"),
        )
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertEqual(run.stderr, "")
        self.assertEqual(
            [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()],
            [[str(self.repo), [*options, *focused], "1"], [str(self.repo), list(options), "1"]],
        )
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_junit_artifact_can_be_consumed_from_an_evidence_backed_run(self):
        env, log = self.fake_pytest_environment()
        artifact = self.folder / "junit from runner.xml"
        option = f"--junitxml={artifact}"
        run = self.cli(*self.evidence_args(), "--run-pytest", f"--pytest-arg={option}", env=env)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(ElementTree.parse(artifact).getroot().attrib["tests"], "2")
        records = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(records, [[str(self.repo), [option, "--", f"./{RUNTIME}", f"./{STATIC}"], "1"]])
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_report_mode_rejects_discarded_pytest_arguments(self):
        self.assert_cli_error(
            self.cli("--base", self.base, "--pytest-arg=-q", "--format", "json"),
            "--pytest-arg requires --run-pytest or --pytest-plan",
        )

    def test_runner_stops_before_full_on_pytest_usage_error(self):
        env, log = self.fake_pytest_environment()
        run = self.cli(
            *self.evidence_args(), "--run-pytest", "--full-after", "--pytest-arg=--bad-option",
            env=dict(env, TESTTRAIL_FOCUSED_EXIT="4"),
        )
        self.assertEqual(run.returncode, 4, run.stderr)
        self.assertEqual(len(log.read_text(encoding="utf-8").splitlines()), 1)

    def test_runner_rejects_forwarding_its_owned_separator(self):
        self.assert_cli_error(
            self.cli("--base", self.base, "--pytest-plan", "--pytest-arg=--"),
            "adds the '--' separator",
        )

    def test_run_guards_keep_dirty_and_stale_checkouts_from_executing(self):
        env, log = self.fake_pytest_environment()
        self.put(RATES, "def fee():\n    return 12\n")
        self.assert_cli_error(
            self.cli(*self.evidence_args(), "--run-pytest", env=env),
            f"Found unstaged {RATES!r}",
        )
        self.assertFalse(log.exists())
        self.commit("new head")
        self.assert_cli_error(
            self.cli(*self.evidence_args(), "--head", self.head, "--run-pytest", env=env),
            "the analyzed head is not checked out",
        )
        self.assertFalse(log.exists())
