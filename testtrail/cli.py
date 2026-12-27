"""Command-line interface for the test impact report."""

import argparse
import json
import os
import sys
from pathlib import Path, PurePosixPath

from . import __version__
from .analysis import analyze
from .demo import demo_comparison
from .evidence import (
    MAX_EVIDENCE_SHARDS, Evidence, EvidenceError, import_coverage, merge_evidence, read_evidence,
    render_evidence,
)
from .git import GitError, read_comparison
from .graph import DEFAULT_ROOTS, discover_tests
from .report import printable, render_card, render_json, render_markdown
from .runner import RunnerError, plan_pytest, run_pytest


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        super().error(printable(message))


def _parser() -> Parser:
    parser = Parser(prog="testtrail", description="Trace a Python Git diff to the tests it can reach.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true", help="compare the two bundled snapshots")
    mode.add_argument("--base", metavar="REF", help="baseline commit, branch, or tag")
    mode.add_argument("--merge-evidence", action="append", type=Path, metavar="FILE",
                      help="merge evidence artifacts from the same baseline (repeat)")
    parser.add_argument("--head", metavar="REF", help="target commit (default: HEAD)")
    parser.add_argument("--merge-base", action="store_true", help="start at the common ancestor")
    parser.add_argument("--repo", type=Path, help="path inside the local Git checkout (default: cwd)")
    parser.add_argument("--root", action="append", default=[], metavar="PATH",
                        help="add a repo-relative Python import root (repeatable)")
    parser.add_argument("--test-glob", action="append", default=[], metavar="GLOB",
                        help="add a repo-relative pattern for Python test files")
    parser.add_argument("--ignore", action="append", default=[], metavar="GLOB",
                        help="ignore matching changed non-Python regular files (repeatable)")
    parser.add_argument("--evidence", action="append", default=[], type=Path, metavar="FILE",
                        help="add baseline coverage evidence (repeat)")
    parser.add_argument("--full-after", action="store_true", help="follow focused pytest with the full suite")
    parser.add_argument("--pytest-arg", action="append", default=[], metavar="TOKEN",
                        help="forward one token to pytest (repeat, for example --pytest-arg=-q)")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--format", choices=["card", "markdown", "json"], help="report format (default: card)")
    output.add_argument("--capture-coverage", type=Path, metavar="FILE",
                        help="convert coverage.py JSON from --base to a reusable evidence artifact")
    output.add_argument("--pytest-plan", action="store_true", help="print the pytest commands as JSON")
    output.add_argument("--run-pytest", action="store_true", help="run pytest from a clean checkout at --head")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _validate(parser: Parser, args: argparse.Namespace) -> tuple[str, ...]:
    if args.merge_evidence and any((
        args.head is not None, args.repo is not None, args.merge_base, args.root, args.test_glob,
        args.ignore, args.evidence, args.full_after, args.pytest_arg, args.format,
        args.capture_coverage, args.pytest_plan, args.run_pytest,
    )):
        parser.error("--merge-evidence accepts only evidence artifact inputs")
    if args.demo and any((
        args.head is not None, args.repo is not None, args.merge_base, args.evidence,
        args.capture_coverage, args.pytest_plan, args.run_pytest,
    )):
        parser.error("--demo supports report output only; use --base for Git or pytest operations")
    if args.full_after and not (args.pytest_plan or args.run_pytest):
        parser.error("--full-after requires --run-pytest or --pytest-plan")
    if args.pytest_arg and not (args.pytest_plan or args.run_pytest):
        parser.error("--pytest-arg requires --run-pytest or --pytest-plan")
    if args.capture_coverage and any((
        args.head is not None, args.merge_base, args.evidence, args.root, args.ignore,
    )):
        parser.error("--capture-coverage uses one revision; specify --base and optional --test-glob")
    roots = list(DEFAULT_ROOTS)
    for value in args.root:
        root = PurePosixPath(value)
        if not value or root.is_absolute() or ".." in root.parts or "\\" in value:
            parser.error("--root needs a repository-relative path like packages/billing/src")
        roots.append(str(root))
    return tuple(dict.fromkeys(roots))


def _output(text: str) -> None:
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(errors="backslashreplace")
        sys.stdout.write(text)
        sys.stdout.flush()
    except BrokenPipeError:
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())


def _load_evidence(paths: list[Path]) -> Evidence:
    if len(paths) > MAX_EVIDENCE_SHARDS:
        raise EvidenceError(f"at most {MAX_EVIDENCE_SHARDS} evidence artifacts can be combined")

    def artifacts():
        for path in paths:
            try:
                yield read_evidence(path)
            except EvidenceError as error:
                raise EvidenceError(f"{path}: {error}") from error

    return merge_evidence(artifacts())


def _report(args: argparse.Namespace, roots: tuple[str, ...]) -> int:
    if args.merge_evidence:
        _output(render_evidence(_load_evidence(args.merge_evidence)))
        return 0

    repo = args.repo or Path.cwd()
    patterns = tuple(args.test_glob)
    if args.capture_coverage:
        baseline = read_comparison(repo, args.base, args.base, False)
        evidence = import_coverage(args.capture_coverage, baseline, discover_tests(baseline.before, patterns))
        _output(render_evidence(evidence))
        return 0

    comparison = demo_comparison() if args.demo else read_comparison(
        repo, args.base, args.head if args.head is not None else "HEAD", args.merge_base
    )
    result = analyze(
        comparison, roots=roots, test_patterns=patterns, ignore=tuple(args.ignore),
        evidence=_load_evidence(args.evidence) if args.evidence else None,
    )
    if args.pytest_plan or args.run_pytest:
        plan = plan_pytest(
            result, repo, full_after=args.full_after, pytest_args=tuple(args.pytest_arg)
        )
        if args.pytest_plan:
            _output(json.dumps({
                "schema_version": 1, "decision": result.decision, "head": plan.head,
                "cwd": str(plan.repo), "reason": plan.reason, "analysis_reasons": result.reasons,
                "commands": [
                    {"phase": command.phase, "argv": command.argv} for command in plan.commands
                ],
            }, indent=2) + "\n")
        else:
            if plan.reason:
                print(f"testtrail: {printable(plan.reason)}; running full pytest", file=sys.stderr)
            return run_pytest(plan)
    elif args.format == "json":
        _output(render_json(result))
    elif args.format == "markdown":
        _output(render_markdown(result))
    else:
        color = sys.stdout.isatty() and not os.getenv("NO_COLOR") and os.getenv("TERM") != "dumb"
        _output(render_card(result, color))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    roots = _validate(parser, args)
    try:
        return _report(args, roots)
    except (GitError, EvidenceError, RunnerError) as error:
        print(f"testtrail: {printable(str(error))}", file=sys.stderr)
        return 2
