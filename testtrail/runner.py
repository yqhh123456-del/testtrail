"""Plan and optionally run pytest against the checkout analyzed by Testtrail."""

import errno
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path, PurePosixPath

from .git import GitError, _commit, _run, repo_root
from .model import Result


class RunnerError(Exception):
    """A pytest command could not be planned or started safely."""


@dataclass(frozen=True)
class PytestCommand:
    phase: str
    tests: tuple[str, ...] = ()
    pytest_args: tuple[str, ...] = ()

    @property
    def argv(self) -> tuple[str, ...]:
        command = (sys.executable, "-m", "pytest", *self.pytest_args)
        return (*command, "--", *(f"./{path}" for path in self.tests)) if self.tests else command


@dataclass(frozen=True)
class PytestPlan:
    repo: Path
    head: str
    commands: tuple[PytestCommand, ...]
    reason: str | None = None


def _validate_head(head: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", head):
        raise RunnerError("pytest requires a report from a real Git commit")


def _validate_path(path: str) -> None:
    relative = PurePosixPath(path)
    if (relative.is_absolute() or relative.as_posix() != path or ".." in relative.parts
            or not path.endswith(".py") or "\0" in path):
        raise RunnerError(f"invalid repository-relative Python test path: {path!r}")
    if os.name == "nt" and ("\\" in path or ":" in path):
        raise RunnerError(f"test path cannot be addressed on Windows: {path!r}")


def _fits_argv(command: PytestCommand) -> bool:
    if os.name == "nt":
        # CreateProcess counts UTF-16 code units, including the terminating NUL.
        chars = len(subprocess.list2cmdline(command.argv).encode("utf-16-le")) // 2 + 1
        return chars < 32_767
    try:
        limit = os.sysconf("SC_ARG_MAX")
    except (AttributeError, ValueError, OSError):
        limit = 131_072
    if limit <= 0:
        limit = 131_072
    sizes = [len(os.fsencode(arg)) + 1 for arg in command.argv]
    if sys.platform == "linux" and max(sizes) > 32 * os.sysconf("SC_PAGESIZE"):
        return False
    args_size = sum(sizes) + 8 * len(sizes)
    env_size = sum(len(os.fsencode(key)) + len(os.fsencode(value)) + 10
                   for key, value in os.environ.items())
    return args_size + env_size + 4096 < limit


def _validate_args(pytest_args: tuple[str, ...]) -> None:
    for token in pytest_args:
        if not token or token == "--" or "\0" in token:
            raise RunnerError(
                "--pytest-arg needs a nonempty pytest token without NUL. "
                "Testtrail adds the '--' separator for focused tests."
            )


def plan_pytest(
    result: Result, repo: Path, *, full_after: bool = False, pytest_args: tuple[str, ...] = (),
) -> PytestPlan:
    """Build an argv-only execution plan without running the target repository."""
    _validate_head(result.head)
    _validate_args(pytest_args)
    try:
        root = repo_root(repo)
    except GitError as error:
        raise RunnerError(str(error)) from error

    full = PytestCommand("full", pytest_args=pytest_args)
    reason = None
    if result.decision == "full" or (result.decision == "none" and full_after):
        commands = (full,)
    elif result.decision == "none":
        commands = ()
    elif result.decision == "selected":
        paths = tuple(dict.fromkeys(result.selected))
        if not paths or not set(paths) <= set(result.tests):
            raise RunnerError("selected decision contains missing or unknown tests")
        for path in paths:
            _validate_path(path)
        focused = PytestCommand("focused", paths, pytest_args)
        if any("::" in path for path in paths):
            # pytest interprets :: as a node-ID separator even with positional-only arguments.
            reason = "pytest cannot address a selected filename containing '::' directly"
        elif not _fits_argv(focused):
            reason = "the focused pytest arguments exceed the process argument limit"
        if reason:
            commands = (full,)
        else:
            commands = (focused, full) if full_after else (focused,)
    else:
        raise RunnerError(f"unknown pytest decision: {result.decision!r}")
    if full in commands and not _fits_argv(full):
        raise RunnerError("the full pytest command exceeds the process argument limit. "
                          "Reduce the forwarded --pytest-arg tokens.")
    return PytestPlan(root, result.head, commands, reason)


def _status_paths(status: bytes) -> str:
    def display(path: bytes) -> str:
        name = os.fsdecode(path)
        return repr(name[:180] + "…" if len(name) > 180 else name)

    records = iter(status.split(b"\0", 7))
    changes = []
    for record in records:
        if not record:
            break
        if len(changes) == 3:
            changes.append("and more")
            break
        index, worktree = record[:2].decode("ascii")
        code = index + worktree
        path = display(record[3:])
        if index in "RC" or worktree in "RC":
            # Porcelain v1 with -z puts the destination before the source.
            path = f"{display(next(records))} -> {path}"
        if code == "??":
            kind = "untracked"
        elif code in {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}:
            kind = "unmerged"
        elif index != " " and worktree != " ":
            kind = "staged and unstaged"
        else:
            kind = "staged" if index != " " else "unstaged"
        changes.append(f"{kind} {path}")
    return ", ".join(changes)


def _verify_checkout(plan: PytestPlan, command: PytestCommand) -> None:
    if command.phase not in {"focused", "full"} or (command.phase == "focused") != bool(command.tests):
        raise RunnerError("invalid pytest command in the execution plan")
    _validate_args(command.pytest_args)
    for path in command.tests:
        _validate_path(path)
        if "::" in path:
            raise RunnerError(f"pytest cannot address this test file directly: {path!r}")

    if _commit(plan.repo, "HEAD") != plan.head:
        raise RunnerError("the analyzed head is not checked out; analyze the current HEAD to run pytest")
    status = _run(plan.repo, "-c", "core.fsmonitor=false", "status", "--porcelain=v1",
                  "-z", "--untracked-files=normal", "--ignore-submodules=none")
    if status:
        raise RunnerError(
            "pytest needs a clean worktree at the analyzed head, including no unignored untracked files. "
            f"Found {_status_paths(status)}."
        )

    index = _run(plan.repo, "ls-files", "-v", "--stage", "-z")
    selected = {os.fsencode(path) for path in command.tests}
    found = set()
    for record in index.split(b"\0"):
        if not record:
            continue
        header, _, path = record.partition(b"\t")
        flag, mode, _, stage = header.split()
        if flag == b"S" or flag.islower():
            raise RunnerError(
                f"pytest cannot verify skip-worktree or assume-unchanged path: {os.fsdecode(path)!r}"
            )
        if path in selected and mode in {b"100644", b"100755"} and stage == b"0":
            found.add(path)
    if selected != found:
        missing = os.fsdecode(min(selected - found))
        raise RunnerError(f"selected test is not a tracked regular file: {missing!r}")


def run_pytest(plan: PytestPlan) -> int:
    """Run the planned stages and return the first nonzero pytest exit status."""
    if not plan.commands:
        return 0
    _validate_head(plan.head)
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    status = 0
    for index, command in enumerate(plan.commands):
        try:
            _verify_checkout(plan, command)
            if index == 0:
                metadata.distribution("pytest")
            completed = subprocess.run(command.argv, cwd=plan.repo, env=env, check=False)
        except metadata.PackageNotFoundError as error:
            raise RunnerError(
                "pytest is not installed in this Python environment; install pytest to run the plan"
            ) from error
        except GitError as error:
            raise RunnerError(str(error)) from error
        except KeyboardInterrupt:
            return 130
        except OSError as error:
            if error.errno == errno.E2BIG or getattr(error, "winerror", None) == 206:
                raise RunnerError("pytest arguments exceed the process limit. "
                                  "Reduce the forwarded --pytest-arg tokens or run pytest directly.") from error
            raise RunnerError(f"could not start pytest: {error}") from error
        code = completed.returncode
        status = status or (128 - code if code < 0 else code)
        if code not in {0, 1, 5}:
            break
    return status
