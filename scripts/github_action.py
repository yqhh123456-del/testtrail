"""Publish a read-only Testtrail analysis to GitHub Actions."""

import os
import sys
import tempfile
from contextlib import suppress
from pathlib import Path, PurePosixPath, PureWindowsPath

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from testtrail.analysis import analyze
from testtrail.evidence import MAX_EVIDENCE_SHARDS, EvidenceError, merge_evidence, read_evidence
from testtrail.git import GitError, _run, read_comparison, repo_root
from testtrail.graph import DEFAULT_ROOTS
from testtrail.model import Result
from testtrail.report import iter_markdown_lines, printable, render_json


SUMMARY_BYTES = 768 * 1024


def _summary(result: Result) -> str:
    lines = []
    size = 0
    for line in iter_markdown_lines(result):
        size += len(line.encode("utf-8")) + 1
        if size > SUMMARY_BYTES:
            break
        lines.append(line)
    else:
        return "\n".join(lines).rstrip() + "\n"
    return (
        f"# Testtrail\n\n**Decision: {result.decision.upper()}** · {len(result.changed)} changed"
        f" · {len(result.impacts)}/{len(result.tests)} test files traced\n\n"
        "The complete report is available in this action's JSON output file.\n"
    )


def _portable(value: str) -> str:
    return value.replace("\\", "/")


def _lines(name: str, label: str) -> tuple[str, ...]:
    values = []
    for line in os.environ.get(name, "").splitlines():
        if not line.strip():
            continue
        value = _portable(line.strip())
        path = PurePosixPath(value)
        if path.is_absolute() or PureWindowsPath(value).drive or ".." in path.parts:
            raise ValueError(f"{label} must use repository-relative paths: {value!r}")
        values.append(value)
    return tuple(values)


def _repository() -> Path:
    workspace = Path(os.environ["GITHUB_WORKSPACE"]).resolve()
    original = os.environ.get("TESTTRAIL_REPOSITORY", ".")
    value = _portable(original)
    windows = PureWindowsPath(value)
    if (windows.drive and (os.name != "nt" or not windows.is_absolute())
            or (os.name != "nt" and original.startswith("\\"))):
        raise ValueError("repository has a foreign or drive-relative path. "
                         "Use a path inside GITHUB_WORKSPACE.")
    repo = (workspace / value).resolve()
    if not repo.is_relative_to(workspace):
        raise ValueError("repository must be inside GITHUB_WORKSPACE")
    root = repo_root(repo).resolve()
    if not root.is_relative_to(workspace):
        raise ValueError("Git repository root must be inside GITHUB_WORKSPACE")
    return root


def _read_artifact(repo: Path, path: str):
    source = (repo / path).resolve()
    if not source.is_relative_to(repo):
        raise ValueError(f"evidence must be inside the repository: {path!r}")
    return read_evidence(source)


def _read_comparison(repo: Path, base: str, head: str, merge_base: bool):
    try:
        return read_comparison(repo, base, head, merge_base)
    except GitError as error:
        if str(error).startswith("git rev-parse failed:"):
            shallow = _run(repo, "rev-parse", "--is-shallow-repository").strip() == b"true"
            if shallow:
                raise GitError(f"{error} The checkout is shallow. "
                               "Set fetch-depth: 0 on actions/checkout.") from error
        raise


def main() -> int:
    report = None
    try:
        base = os.environ.get("TESTTRAIL_BASE")
        if not base:
            raise ValueError("base must identify a Git commit")
        merge_base = os.environ.get("TESTTRAIL_MERGE_BASE", "true").lower()
        if merge_base not in {"true", "false"}:
            raise ValueError("merge-base must be true or false")
        roots = DEFAULT_ROOTS + _lines("TESTTRAIL_ROOTS", "import roots")
        repo = _repository()
        paths = _lines("TESTTRAIL_EVIDENCE", "evidence")
        if len(paths) > MAX_EVIDENCE_SHARDS:
            raise EvidenceError(f"cannot merge more than {MAX_EVIDENCE_SHARDS} evidence artifacts")
        evidence = merge_evidence(_read_artifact(repo, path) for path in paths) if paths else None
        comparison = _read_comparison(
            repo, base, os.environ.get("TESTTRAIL_HEAD", "HEAD"), merge_base == "true"
        )
        result = analyze(
            comparison, roots=roots, test_patterns=_lines("TESTTRAIL_TEST_GLOBS", "test globs"),
            ignore=_lines("TESTTRAIL_IGNORE", "ignore globs"), evidence=evidence,
        )
        directory = Path(os.environ["RUNNER_TEMP"]).resolve()
        if any(character in str(directory) for character in "\r\n"):
            raise ValueError("the runner temp directory contains a line break")
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", prefix="testtrail-", suffix=".json",
            dir=directory, delete=False,
        ) as stream:
            report = Path(stream.name)
            stream.write(render_json(result))
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            summary.write(_summary(result))
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            output.write(f"decision={result.decision}\ntraced={len(result.impacts)}\nreport={report}\n")
        print(f"Testtrail: {result.decision} ({len(result.impacts)} tests traced)")
        return 0
    except (EvidenceError, GitError, KeyError, ValueError, OSError) as error:
        if report is not None:
            with suppress(OSError):
                report.unlink(missing_ok=True)
        print(f"Testtrail: {printable(str(error))}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
