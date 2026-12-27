import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from testtrail import git
from testtrail.analysis import analyze

PROJECT = Path(__file__).resolve().parents[1]
GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "Local Fixture",
    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "Local Fixture",
    "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_TERMINAL_PROMPT": "0",
}


class GitRobustnessTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix=".verified-git-", dir=PROJECT)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.repo = self.folder / "repository"
        self.repo.mkdir()
        self.command(self.repo, "init", "-q", "--initial-branch=trunk", "--template=")
        self.put("src/prices.py", "value = 1\n")
        self.put("tests/test_prices.py", "import prices\n")
        self.base = self.commit("base")

    def command(self, repo, *args):
        return subprocess.run(
            ["git", "-C", str(repo), *args], env=GIT_ENV, capture_output=True,
            timeout=15, check=True,
        ).stdout

    def git(self, *args):
        return self.command(self.repo, *args).decode().strip()

    def put(self, path, source):
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(source, encoding="utf-8")

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def update_prices(self):
        self.put("src/prices.py", "value = 2\n")
        return self.commit("update prices")

    def test_linked_worktree_uses_explicit_checkout_and_keeps_git_environment_local(self):
        head = self.update_prices()
        destination = self.folder / "linked worktree"
        self.git("worktree", "add", "-q", "--detach", str(destination), head)
        inherited = {
            "GIT_DIR": str(self.folder / "not-a-repository"),
            "GIT_COMMON_DIR": str(self.folder / "not-a-common-dir"),
            "GIT_WORK_TREE": str(self.folder),
            "GIT_OBJECT_DIRECTORY": str(self.folder / "not-an-object-dir"),
            "GIT_INDEX_FILE": str(self.folder / "not-an-index"),
        }
        with patch.dict(os.environ, inherited):
            worktree = destination / "tests"
            self.assertEqual(git.repo_root(worktree), destination.resolve())
            comparison = git.read_comparison(worktree, self.base, "HEAD", False)
        self.assertEqual(comparison.after.label, head)
        self.assertEqual(analyze(comparison).selected, ("tests/test_prices.py",))
        self.assertFalse((self.folder / "not-an-index").exists())

    @unittest.skipIf(os.name == "nt", "Windows filenames cannot contain linefeeds")
    def test_checkout_path_trailing_newline_is_preserved(self):
        destination = self.folder / "linked\n"
        self.git("worktree", "add", "-q", "--detach", str(destination), self.base)
        self.assertEqual(git.repo_root(destination), destination.resolve())

    def test_shallow_branch_comparison_has_actionable_merge_base_error(self):
        self.git("switch", "-q", "-c", "feature")
        self.update_prices()
        self.git("switch", "-q", "trunk")
        self.put("README.md", "an edit on trunk\n")
        self.commit("trunk edit")
        clone = self.folder / "shallow"
        self.command(self.folder, "clone", "-q", "--depth=1", "--no-single-branch",
                     self.repo.as_uri(), str(clone))
        with self.assertRaisesRegex(git.GitError, "shallow checkout.*Fetch more history"):
            git.read_comparison(clone, "trunk", "origin/feature", True)
        comparison = git.read_comparison(clone, "trunk", "origin/feature", False)
        self.assertEqual(analyze(comparison).decision, "full")

    def test_disconnected_histories_can_still_be_compared_directly(self):
        self.git("switch", "-q", "--orphan", "separate")
        self.put("src/other.py", "value = 3\n")
        head = self.commit("separate history")
        with self.assertRaisesRegex(git.GitError, r"no common ancestor\. Omit --merge-base"):
            git.read_comparison(self.repo, self.base, head, True)
        comparison = git.read_comparison(self.repo, self.base, head, False)
        self.assertEqual(comparison.after.label, head)
        self.assertEqual(set(comparison.after.entries), {"src/other.py"})

    def test_crisscross_histories_require_an_explicit_base(self):
        tree = self.git("rev-parse", "HEAD^{tree}")
        left = self.git("commit-tree", tree, "-p", self.base, "-m", "left")
        right = self.git("commit-tree", tree, "-p", self.base, "-m", "right")
        first = self.git("commit-tree", tree, "-p", left, "-p", right, "-m", "first merge")
        second = self.git("commit-tree", tree, "-p", right, "-p", left, "-m", "second merge")
        with self.assertRaisesRegex(git.GitError, r"multiple merge bases\. Supply an explicit base"):
            git.read_comparison(self.repo, first, second, True)

    def test_docs_only_change_in_partial_clone_never_needs_blob_contents(self):
        self.put("README.md", "docs only\n")
        head = self.commit("docs")
        clone = self.partial_clone()
        before = set((clone / ".git/objects/pack").iterdir())
        comparison = git.read_comparison(clone, self.base, head, False)
        self.assertEqual(comparison.blobs, {})
        self.assertEqual(analyze(comparison, ignore=("README.md",)).decision, "none")
        self.assertEqual(set((clone / ".git/objects/pack").iterdir()), before)

    def test_missing_partial_clone_sources_require_local_blobs_without_hydrating_clone(self):
        head = self.update_prices()
        clone = self.partial_clone()
        before = set((clone / ".git/objects/pack").iterdir())
        with self.assertRaisesRegex(git.GitError, "Python blobs are missing locally"):
            git.read_comparison(clone, self.base, head, False)
        self.assertEqual(set((clone / ".git/objects/pack").iterdir()), before)

    def partial_clone(self):
        self.git("config", "uploadpack.allowFilter", "true")
        clone = self.folder / "partial"
        self.command(self.folder, "clone", "-q", "--no-checkout", "--filter=blob:none",
                     self.repo.as_uri(), str(clone))
        return clone

    def test_gitlinks_are_compared_as_paths_and_never_opened(self):
        head = self.update_prices()
        self.git("update-index", "--add", "--cacheinfo", f"160000,{self.base},vendor/engine")
        self.git("commit", "-q", "-m", "pin submodule")
        comparison = git.read_comparison(self.repo, head, "HEAD", False)
        self.assertEqual(comparison.after.entries["vendor/engine"].mode, "160000")
        self.assertEqual(comparison.blobs, {})
        self.assertIn("vendor/engine: non-Python input changed", analyze(comparison).reasons)

    @unittest.skipIf(os.name == "nt", "creating symlinks may require Windows privileges")
    def test_python_symlink_never_resolves_to_the_worktree_target(self):
        (self.repo / "tests/test_link.py").symlink_to("test_prices.py")
        head = self.commit("add symlink")
        comparison = git.read_comparison(self.repo, self.base, head, False)
        entry = comparison.after.entries["tests/test_link.py"]
        self.assertEqual(entry.mode, "120000")
        self.assertNotIn(entry.oid, comparison.blobs)
        self.assertEqual(analyze(comparison).decision, "full")

    def test_scanning_limits_prioritize_changed_sources_and_keep_size_identity(self):
        head = self.update_prices()
        with patch.object(git, "MAX_BATCH_BYTES", len("value = 1\n") * 2):
            comparison = git.read_comparison(self.repo, self.base, head, False)
        self.assertEqual(set(comparison.blobs.values()), {b"value = 1\n", b"value = 2\n"})
        unchanged = "tests/test_prices.py"
        self.assertEqual(comparison.before.entries[unchanged], comparison.after.entries[unchanged])
        self.assertEqual(comparison.after.entries[unchanged].size, len("import prices\n"))
        self.assertEqual(analyze(comparison).decision, "full")

    def test_blob_batches_are_bounded_by_payload_and_deduplicate_identical_sources(self):
        self.put("tests/test_second.py", "import prices\n")
        head = self.update_prices()
        with patch.object(git, "MAX_READ_BYTES", 16), patch.object(
            git, "_requests", wraps=git._requests
        ) as requests:
            comparison = git.read_comparison(self.repo, self.base, head, False)
        batch_sizes = [
            sum(len(comparison.blobs[oid]) for oid in call.args[2])
            for call in requests.call_args_list if call.args[1] == "--batch"
        ]
        self.assertEqual(batch_sizes, [10, 10, 14])
        self.assertEqual(len(comparison.blobs), 3)

    def test_annotated_tags_are_peeled_to_the_commit(self):
        self.git("tag", "-a", "baseline", "-m", "baseline", self.base)
        head = self.update_prices()
        comparison = git.read_comparison(self.repo, "baseline", head, False)
        self.assertEqual(comparison.before.label, self.base)
        self.assertEqual(comparison.after.label, head)

    def test_replace_refs_cannot_substitute_analyzed_commit_trees(self):
        head = self.update_prices()
        self.git("replace", self.base, head)
        comparison = git.read_comparison(self.repo, self.base, head, False)
        result = analyze(comparison)
        self.assertEqual(result.changed, ("src/prices.py",))
        self.assertEqual(result.selected, ("tests/test_prices.py",))

    def test_sparse_worktree_only_needs_git_objects_for_planning(self):
        head = self.update_prices()
        self.git("sparse-checkout", "set", "--cone", "tests")
        self.assertFalse((self.repo / "src/prices.py").exists())
        comparison = git.read_comparison(self.repo, self.base, head, False)
        self.assertEqual(analyze(comparison).selected, ("tests/test_prices.py",))

    def test_sha256_object_format_when_installed_git_supports_it(self):
        alternate = self.folder / "sha256"
        alternate.mkdir()
        try:
            self.command(alternate, "init", "-q", "--object-format=sha256", "--template=")
        except subprocess.CalledProcessError:
            self.skipTest("installed Git does not support SHA-256 repositories")
        self.repo = alternate
        self.put("src/prices.py", "value = 1\n")
        self.put("tests/test_prices.py", "import prices\n")
        self.base = self.commit("sha256 base")
        head = self.update_prices()
        comparison = git.read_comparison(self.repo, self.base, head, False)
        self.assertEqual(len(comparison.after.label), 64)
        self.assertEqual(analyze(comparison).selected, ("tests/test_prices.py",))
