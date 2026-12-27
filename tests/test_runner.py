import json
import os
import subprocess
import sys
import tempfile
import unittest
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from testtrail.model import Impact, Result
from testtrail.runner import RunnerError, plan_pytest, run_pytest


PROJECT = Path(__file__).resolve().parents[1]


class RunnerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix=".verified-runner-", dir=PROJECT)
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.repo = self.folder / "checkout"
        self.repo.mkdir()
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                        GIT_TERMINAL_PROMPT="0",
                        GIT_AUTHOR_NAME="Local Fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
                        GIT_COMMITTER_NAME="Local Fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid")
        self.git("init", "-q", "--template=")
        (self.repo / "tests").mkdir()
        (self.repo / "tests/test_a.py").write_text("pass\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "baseline")
        self.head = self.git("rev-parse", "HEAD")

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=self.env,
            capture_output=True, text=True, check=True, timeout=10,
        ).stdout.strip()

    def report(self, decision="selected", paths=("tests/test_a.py",), *, head=None, tests=None):
        impacts = tuple(Impact(path, (path,), "head") for path in paths)
        return Result(base=self.head, head=head or self.head, decision=decision, changed=paths,
                      ignored=(), tests=paths if tests is None else tests, impacts=impacts, reasons=())

    def test_selected_plan_resolves_root_and_uses_literal_argv(self):
        paths = ("-k test weird.py", "tests/test_a.py")
        plan = plan_pytest(self.report(paths=paths), self.repo / "tests")
        self.assertEqual(plan.repo, self.repo)
        self.assertEqual(plan.head, self.head)
        self.assertEqual(plan.commands[0].phase, "focused")
        self.assertEqual(plan.commands[0].argv, (
            sys.executable, "-m", "pytest", "--", "./-k test weird.py", "./tests/test_a.py",
        ))

    def test_full_and_no_changes_plans(self):
        full = plan_pytest(self.report("full"), self.repo, full_after=True)
        self.assertEqual(tuple(command.phase for command in full.commands), ("full",))
        self.assertEqual(full.commands[0].argv, (sys.executable, "-m", "pytest"))
        none = plan_pytest(self.report("none", ()), self.repo)
        with patch("testtrail.runner._verify_checkout") as verify:
            self.assertEqual(run_pytest(none), 0)
            verify.assert_not_called()

        explicit_full = plan_pytest(self.report("none", ()), self.repo, full_after=True)
        self.assertEqual(explicit_full.commands, full.commands)

    @unittest.skipIf(sys.platform == "win32", "Windows paths cannot contain colons")
    def test_node_id_like_filename_uses_full_discovery(self):
        plan = plan_pytest(self.report(paths=("test_a::b.py",)), self.repo)
        self.assertEqual(tuple(command.phase for command in plan.commands), ("full",))
        self.assertIn("::", plan.reason)

    def test_large_argument_list_falls_back_to_full(self):
        with patch("testtrail.runner._fits_argv", side_effect=lambda command: command.phase == "full"):
            plan = plan_pytest(self.report(), self.repo, pytest_args=("-q",))
        self.assertEqual(tuple(command.phase for command in plan.commands), ("full",))
        self.assertEqual(plan.commands[0].argv[-1], "-q")
        self.assertIn("argument limit", plan.reason)

    def test_full_argv_budget_and_reserved_tokens_are_checked(self):
        for args in (("",), ("--",), ("x\0y",)):
            with self.subTest(args=args), self.assertRaisesRegex(RunnerError, "--pytest-arg"):
                plan_pytest(self.report(), self.repo, pytest_args=args)
        with patch("testtrail.runner._fits_argv", return_value=False):
            for decision in ("selected", "full", "none"):
                with self.subTest(decision=decision):
                    with self.assertRaisesRegex(RunnerError, "full pytest command exceeds"):
                        plan_pytest(self.report(decision), self.repo, full_after=True, pytest_args=("-q",))

    def test_rejects_bad_reports_and_non_repository_paths(self):
        invalid = (
            (self.report(head="demo-head"), self.repo, "Git commit"),
            (self.report("unknown"), self.repo, "unknown pytest decision"),
            (self.report(paths=()), self.repo, "missing or unknown tests"),
            (self.report(tests=()), self.repo, "missing or unknown tests"),
            (self.report(), self.repo / "missing", "git rev-parse failed"),
            (self.report(paths=("/test_a.py",)), self.repo, "repository-relative Python test"),
            (self.report(paths=("outside/../test_a.py",)), self.repo, "repository-relative Python test"),
            (self.report(paths=("tests//test_a.py",)), self.repo, "repository-relative Python test"),
            (self.report(paths=("tests/test_a.txt",)), self.repo, "repository-relative Python test"),
            (self.report(paths=("tests/a\0.py",)), self.repo, "repository-relative Python test"),
        )
        for report, path, error in invalid:
            with self.subTest(error=error, path=path, report=report):
                with self.assertRaisesRegex(RunnerError, error):
                    plan_pytest(report, path)

    def test_stale_or_dirty_checkout_never_reaches_pytest(self):
        plan = plan_pytest(self.report(), self.repo)
        with patch("testtrail.runner.metadata.distribution") as verify_package:
            file = self.repo / "tests/test_a.py"
            file.write_text("assert False\n")
            with self.assertRaisesRegex(RunnerError, "Found unstaged 'tests/test_a.py'"):
                run_pytest(plan)
            self.git("add", "-A")
            with self.assertRaisesRegex(RunnerError, "Found staged 'tests/test_a.py'"):
                run_pytest(plan)
            self.git("commit", "-qm", "new head")
            with self.assertRaisesRegex(RunnerError, "analyzed head is not checked out"):
                run_pytest(plan)
            verify_package.assert_not_called()

    def test_rejects_untracked_files_and_assume_unchanged_index(self):
        plan = plan_pytest(self.report(), self.repo)
        untracked = self.repo / "helper.py"
        untracked.write_text("pass\n")
        with self.assertRaisesRegex(RunnerError, "Found untracked 'helper.py'"):
            run_pytest(plan)
        untracked.unlink()
        for flag in ("assume-unchanged", "skip-worktree"):
            with self.subTest(flag=flag):
                self.git("update-index", f"--{flag}", "tests/test_a.py")
                with self.assertRaisesRegex(RunnerError, flag):
                    run_pytest(plan)
                self.git("update-index", f"--no-{flag}", "tests/test_a.py")

    @unittest.skipIf(sys.platform == "win32", "Windows paths cannot contain newlines")
    def test_dirty_diagnostics_escape_renames_and_bound_the_preview(self):
        plan = plan_pytest(self.report(), self.repo)
        self.git("mv", "tests/test_a.py", "tests/test_new\nname.py")
        for number in range(4):
            (self.repo / f"untracked-{number}").touch()
        with self.assertRaises(RunnerError) as caught:
            run_pytest(plan)
        message = str(caught.exception)
        self.assertIn("Found staged 'tests/test_a.py' -> 'tests/test_new\\nname.py'", message)
        self.assertIn("and more", message)
        self.assertNotIn("\n", message)

    def test_rejects_focused_paths_absent_from_git_index(self):
        plan = plan_pytest(self.report(paths=("test_missing.py",)), self.repo)
        with self.assertRaisesRegex(RunnerError, "selected test is not a tracked regular file"):
            run_pytest(plan)

    def test_missing_pytest_has_actionable_error(self):
        plan = plan_pytest(self.report(), self.repo)
        with patch("testtrail.runner.metadata.distribution",
                   side_effect=metadata.PackageNotFoundError("pytest")):
            with self.assertRaisesRegex(RunnerError, "pytest is not installed"):
                run_pytest(plan)

    def test_full_after_continues_after_test_failure_and_preserves_status(self):
        plan = plan_pytest(self.report(), self.repo, full_after=True)
        with patch("testtrail.runner._verify_checkout") as verify, patch(
            "testtrail.runner.metadata.distribution"
        ), patch("testtrail.runner.subprocess.run") as launch:
            for code in (1, 5):
                with self.subTest(code=code):
                    verify.reset_mock()
                    launch.reset_mock()
                    launch.side_effect = [SimpleNamespace(returncode=code), SimpleNamespace(returncode=0)]
                    self.assertEqual(run_pytest(plan), code)
                    self.assertEqual(verify.call_count, 2)
                    self.assertEqual([call.args[0] for call in launch.call_args_list],
                                     [command.argv for command in plan.commands])

    def test_full_after_stops_on_interrupt_internal_usage_or_unexpected_errors(self):
        plan = plan_pytest(self.report(), self.repo, full_after=True)
        with patch("testtrail.runner._verify_checkout"), patch(
            "testtrail.runner.metadata.distribution"
        ), patch("testtrail.runner.subprocess.run") as launch:
            for return_code, expected in ((2, 2), (3, 3), (4, 4), (17, 17), (-15, 143)):
                with self.subTest(return_code=return_code):
                    launch.reset_mock()
                    launch.return_value.returncode = return_code
                    self.assertEqual(run_pytest(plan), expected)
                    launch.assert_called_once()

    def test_real_child_process_receives_exact_path_and_repo_cwd(self):
        name = "-test weird 名.py"
        (self.repo / name).write_text("pass\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "add test with an option-like name")
        head = self.git("rev-parse", "HEAD")
        options = ("-k", "names with spaces; echo ignored")
        plan = plan_pytest(self.report(paths=(name,), head=head), self.repo,
                           full_after=True, pytest_args=options)
        # A stand-in module proves argv and cwd without fetching optional pytest.
        fake_site = self.folder / "fake_site"
        fake_site.mkdir()
        (fake_site / "pytest.py").write_text(
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "assert os.environ['PYTHONDONTWRITEBYTECODE'] == '1'\n"
            "with Path(os.environ['TESTTRAIL_RUN_LOG']).open('a') as log:\n"
            "    log.write(json.dumps([os.getcwd(), sys.argv[1:]]) + '\\n')\n",
            encoding="utf-8",
        )
        log = self.folder / "run.json"
        with patch.dict(os.environ, {"PYTHONPATH": str(fake_site), "TESTTRAIL_RUN_LOG": str(log)}):
            with patch("testtrail.runner.metadata.distribution"):
                self.assertEqual(run_pytest(plan), 0)
        self.assertEqual([json.loads(line) for line in log.read_text().splitlines()], [
            [str(self.repo), [*options, "--", f"./{name}"]],
            [str(self.repo), list(options)],
        ])


if __name__ == "__main__":
    unittest.main()
