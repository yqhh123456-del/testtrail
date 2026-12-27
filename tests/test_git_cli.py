import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from testtrail import __version__
from testtrail.analysis import analyze
from testtrail.git import MAX_FILE_BYTES, GitError, read_comparison

PROJECT = Path(__file__).resolve().parents[1]
ENV = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", GIT_TERMINAL_PROMPT="0",
           GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, NO_COLOR="1",
           GIT_AUTHOR_NAME="Local Fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
           GIT_COMMITTER_NAME="Local Fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid")


def cli(*args):
    return subprocess.run(
        [sys.executable, "-B", "-m", "testtrail", *args],
        cwd=PROJECT, env=ENV, capture_output=True, text=True, timeout=15, check=False,
    )


class CliTests(unittest.TestCase):
    def test_offline_demo_runs_and_matches_readme(self):
        run = cli("--demo")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stderr, "")
        self.assertIn("1 file changed  →  4/14 test files traced", run.stdout)
        self.assertIn("rates.py → quote.py → conftest.py → test_returns.py", run.stdout)
        readme = (PROJECT / "README.md").read_text(encoding="utf-8")
        self.assertEqual(run.stdout, readme.split("```text\n", 1)[1].split("```", 1)[0])

    def test_json_schema_and_markdown_have_same_decision(self):
        run = cli("--demo", "--format", "json")
        self.assertEqual(run.returncode, 0, run.stderr)
        data = json.loads(run.stdout)
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["decision"], "selected")
        self.assertEqual(len(data["selected_tests"]), 4)
        self.assertEqual(len(data["discovered_tests"]), 14)
        self.assertEqual(data["changed_paths"], ["src/pier/rates.py"])
        markdown = cli("--demo", "--format", "markdown")
        self.assertEqual(markdown.returncode, 0, markdown.stderr)
        self.assertIn("**Decision: SELECTED**", markdown.stdout)
        self.assertIn("tests/checkout/conftest.py", markdown.stdout)

    def test_invalid_roots_demo_options_and_missing_mode_show_usage(self):
        for args in ((), ("--demo", "--head", "HEAD"), ("--demo", "--root", "../outside"),
                     ("--demo", "--root", "/absolute"), ("--demo", "\x1b[2J")):
            with self.subTest(args=args):
                run = cli(*args)
                self.assertEqual(run.returncode, 2)
                self.assertIn("usage:", run.stderr)
                self.assertNotIn("Traceback", run.stderr)
                self.assertNotIn("\x1b", run.stderr)

    def test_version_does_not_require_a_repository(self):
        run = cli("--version")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, f"testtrail {__version__}\n")


class GitTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix=".verified-git-", dir=PROJECT)
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name)
        self.git("init", "-q", "--initial-branch=trunk", "--template=")
        self.put("src/pier/rates.py", "fee = 1\n")
        self.put("tests/test_rates.py", "from pier import rates\n")
        self.put("tests/test_other.py", "pass\n")
        self.base = self.commit("base")

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=ENV, capture_output=True, text=True,
            timeout=10, check=True,
        ).stdout.strip()

    def put(self, path, source):
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(source, encoding="utf-8")

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def test_end_to_end_uses_committed_blobs_without_importing_them(self):
        self.put("src/pier/rates.py", 'raise RuntimeError("target must not execute")\nfee = 2\n')
        head = self.commit("edit rates")
        self.put("src/pier/rates.py", "def unchecked_worktree_edit(??\n")
        before_run = self.git("status", "--porcelain")
        run = cli("--repo", str(self.repo / "tests"), "--base", self.base, "--format", "json")
        self.assertEqual(run.returncode, 0, run.stderr)
        data = json.loads(run.stdout)
        self.assertEqual(data["head"], head)
        self.assertEqual(data["base"], self.base)
        self.assertEqual(data["decision"], "selected")
        self.assertEqual(data["selected_tests"], ["tests/test_rates.py"])
        self.assertEqual(before_run, self.git("status", "--porcelain"))

    def test_merge_base_ignores_changes_only_present_on_target_branch(self):
        self.git("switch", "-q", "-c", "feature")
        self.put("src/pier/rates.py", "fee = 2\n")
        head = self.commit("feature")
        self.git("switch", "-q", "trunk")
        self.put("settings.toml", "limit = 3\n")
        trunk = self.commit("trunk only")
        direct = analyze(read_comparison(self.repo, trunk, head, False))
        self.assertEqual(direct.decision, "full")
        self.assertIn("settings.toml", direct.changed)
        fork = analyze(read_comparison(self.repo, trunk, head, True))
        self.assertEqual(fork.base, self.base)
        self.assertEqual(fork.decision, "selected")
        self.assertEqual(fork.changed, ("src/pier/rates.py",))

    def test_move_keeps_old_import_evidence(self):
        self.git("mv", "src/pier/rates.py", "src/pier/price.py")
        self.put("tests/test_price.py", "import pier.price\n")
        self.commit("move rates and add price tests")
        result = analyze(read_comparison(self.repo, self.base, "HEAD", False))
        self.assertEqual(result.decision, "selected")
        self.assertEqual(result.selected, ("tests/test_price.py", "tests/test_rates.py"))
        self.assertEqual(next(impact for impact in result.impacts if impact.revision == "base").trail,
                         ("src/pier/rates.py", "tests/test_rates.py"))

    def test_invalid_ref_is_a_readable_cli_error(self):
        run = cli("--repo", str(self.repo), "--base", "not-a-ref")
        self.assertEqual(run.returncode, 2)
        self.assertIn("testtrail: git rev-parse failed:", run.stderr)
        self.assertNotIn("Traceback", run.stderr)
        self.assertEqual(run.stdout, "")
        with self.assertRaises(GitError):
            read_comparison(self.repo, "--help", "HEAD", False)

    @unittest.skipIf(sys.platform == "win32", "fixture uses POSIX control characters in filenames")
    def test_unusual_paths_round_trip_as_data_without_terminal_injection(self):
        path = "tests/test_价\t`|\n\x1b.py"
        self.put(path, "pass\n")
        self.commit("add unusual path")
        args = ("--repo", str(self.repo), "--base", self.base)
        card = cli(*args)
        self.assertEqual(card.returncode, 0, card.stderr)
        self.assertIn("价\\t`|\\n\\x1b.py", card.stdout)
        self.assertNotIn("\x1b", card.stdout)
        data = json.loads(cli(*args, "--format", "json").stdout)
        self.assertEqual(data["selected_tests"], [path])
        markdown = cli(*args, "--format", "markdown")
        self.assertIn("`` tests/test_价\\t`|\\n\\x1b.py ``", markdown.stdout)

    def test_big_python_blob_fails_open_to_full_suite(self):
        self.put("src/pier/rates.py", "#" + "x" * MAX_FILE_BYTES)
        self.commit("large generated module")
        comparison = read_comparison(self.repo, self.base, "HEAD", False)
        entry = comparison.after.entries["src/pier/rates.py"]
        self.assertNotIn(entry.oid, comparison.blobs)
        result = analyze(comparison)
        self.assertEqual(result.decision, "full")
        self.assertIn("src/pier/rates.py: Python source exceeds the scan budget", result.reasons)
