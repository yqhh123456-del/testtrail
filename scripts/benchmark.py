"""Benchmark Testtrail against two commits in an isolated, synthetic Git repository."""

import argparse
import json
import os
import statistics
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

PROJECT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(PROJECT))

from testtrail.analysis import analyze
from testtrail.git import GitError, read_comparison


def _git(repo: Path, *args: str) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="",
        GIT_TERMINAL_PROMPT="0", GIT_AUTHOR_NAME="Testtrail benchmark",
        GIT_AUTHOR_EMAIL="benchmark@example.invalid", GIT_COMMITTER_NAME="Testtrail benchmark",
        GIT_COMMITTER_EMAIL="benchmark@example.invalid",
    )
    completed = subprocess.run(
        ["git", "-C", str(repo), *args], env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120, check=False,
    )
    if completed.returncode:
        details = completed.stderr.decode("utf-8", "backslashreplace").strip()
        raise RuntimeError(f"git {args[0]} failed: {details}")
    return completed.stdout.decode("ascii").strip()


def _build_fixture(repo: Path, tests: int, traced: int, assets: int) -> tuple[str, str]:
    _git(repo, "init", "-q", "--initial-branch=benchmark", "--template=")
    sources = repo / "src/inventory"
    sources.mkdir(parents=True)
    (repo / "tests").mkdir()
    for index in range(tests):
        name = f"module_{index:06d}"
        imported = "from .module_000000 import value as default_value\n" if 0 < index < traced else ""
        (sources / f"{name}.py").write_text(f"{imported}value = {index}\n", encoding="utf-8")
        (repo / "tests" / f"test_{index:06d}.py").write_text(
            f"from inventory import {name}\n", encoding="utf-8"
        )
    for offset in range(0, assets, 128):
        group = repo / "assets" / str(offset // 128)
        group.mkdir(parents=True)
        for index in range(offset, min(offset + 128, assets)):
            (group / f"payload-{index:06d}.txt").write_text(f"Asset {index}\n", encoding="utf-8")
    _git(repo, "add", "--all")
    _git(repo, "commit", "-qm", "create synthetic inventory")
    base = _git(repo, "rev-parse", "HEAD")
    (sources / "module_000000.py").write_text("value = -1\n", encoding="utf-8")
    _git(repo, "add", "src/inventory/module_000000.py")
    _git(repo, "commit", "-qm", "change shared inventory default")
    head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "repack", "-adq")
    return base, head


def _run_benchmark(tests: int, traced: int, assets: int, runs: int) -> dict:
    expected = {f"tests/test_{index:06d}.py" for index in range(traced)}
    samples = []
    with TemporaryDirectory(prefix=".verified-benchmark-", dir=PROJECT) as folder:
        repo = Path(folder)
        base, head = _build_fixture(repo, tests, traced, assets)
        for _ in range(runs):
            start = perf_counter()
            comparison = read_comparison(repo, base, head, False)
            loaded = perf_counter()
            result = analyze(comparison)
            finished = perf_counter()
            if result.decision != "selected" or set(result.selected) != expected:
                raise RuntimeError(
                    f"expected {traced} specific tests, got a {result.decision} decision "
                    f"with {len(result.selected)} selected"
                )
            tracked = len(comparison.after.entries)
            if len(result.tests) != tests or tracked != 2 * tests + assets:
                raise RuntimeError("benchmark fixture produced unexpected tracked or test file counts")
            samples.append({
                "git_load_seconds": loaded - start,
                "analysis_seconds": finished - loaded,
                "total_seconds": finished - start,
            })
    return {
        "tracked_paths": tracked,
        "python_paths": 2 * tests,
        "non_python_paths": assets,
        "discovered_test_files": tests,
        "traced_test_files": traced,
        "runs": samples,
        "median_seconds": {
            name: statistics.median(sample[name] for sample in samples) for name in samples[0]
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tests", type=int, default=1_000, help="number of Python source/test pairs")
    parser.add_argument("--assets", type=int, default=1_000, help="number of tracked non-Python files")
    parser.add_argument("--traced", type=int, help="tests affected by the change (default: up to 25)")
    parser.add_argument("--runs", type=int, default=1, help="number of timings after building the fixture")
    parser.add_argument("--format", choices=["text", "json"], default="text")
    args = parser.parse_args(argv)
    traced = args.traced if args.traced is not None else min(25, args.tests)
    if args.tests < 1 or not 1 <= traced <= args.tests or args.assets < 0 or args.runs < 1:
        parser.error("require positive tests and runs, 1 <= traced <= tests, and nonnegative assets")

    try:
        result = _run_benchmark(args.tests, traced, args.assets, args.runs)
    except KeyboardInterrupt:
        return 130
    except (GitError, OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        print(f"Benchmark failed: {error}", file=sys.stderr)
        return 1
    if args.format == "json":
        print(json.dumps(result, indent=2))
    else:
        times = result["median_seconds"]
        print(
            f"{result['tracked_paths']:,} tracked paths "
            f"({result['python_paths']:,} Python) · {traced:,}/{args.tests:,} tests traced\n"
            f"Median over {args.runs} run(s) · Git load {times['git_load_seconds']:.3f}s "
            f"· analysis {times['analysis_seconds']:.3f}s · total {times['total_seconds']:.3f}s"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
