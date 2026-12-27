"""Import positive test-to-source observations from pytest-cov contexts."""

import json
import os
import re
import stat
from collections import defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from pathlib import Path

from .model import Comparison, Snapshot

MAX_COVERAGE_BYTES = 32 * 1024**2
MAX_EVIDENCE_BYTES = 16 * 1024**2
MAX_OBSERVATIONS = 250_000
MAX_EVIDENCE_SHARDS = 64
_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_PYTEST_PHASES = {"setup", "run", "teardown"}


class EvidenceError(Exception):
    """Coverage evidence was unreadable, invalid, or from a different baseline."""


@dataclass(frozen=True)
class Evidence:
    base: str
    files: dict[str, tuple[str, ...]]


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate object key")
        result[key] = value
    return result


def _reject_constant(token: str) -> None:
    raise ValueError(f"invalid JSON constant: {token}")


def _document(path: Path, limit: int, label: str) -> dict:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise EvidenceError(f"{label} must be a regular file")
            if info.st_size > limit:
                raise EvidenceError(f"{label} exceeds its {limit // 1024**2} MiB size limit")
            raw = stream.read(limit + 1)
    except OSError as error:
        raise EvidenceError(f"cannot read {label}: {error.strerror}") from error
    if len(raw) > limit:
        raise EvidenceError(f"{label} exceeds its {limit // 1024**2} MiB size limit")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                           parse_constant=_reject_constant)
    except (ValueError, RecursionError) as error:
        raise EvidenceError(f"{label} is not valid UTF-8 JSON") from error
    if not isinstance(value, dict):
        raise EvidenceError(f"{label} must contain one JSON object")
    return value


def _python_path(path: object) -> bool:
    return (
        isinstance(path, str)
        and path.endswith(".py")
        and "\0" not in path
        and "\\" not in path
        and not re.match(r"^[A-Za-z]:", path)
        and all(part not in ("", ".", "..") for part in path.split("/"))
    )


def _coverage_path(path: str) -> str | None:
    candidate = path.replace("\\", "/").removeprefix("./")
    return candidate if _python_path(candidate) else None


def _tracked(snapshot: Snapshot, path: str) -> bool:
    entry = snapshot.entries.get(path)
    return entry is not None and entry.regular


def _test_context(context: str) -> str | None:
    node_id, _, phase = context.rpartition("|")
    if phase not in _PYTEST_PHASES:
        return None
    file, separator, item = node_id.partition("::")
    return _coverage_path(file) if separator and item else None


def import_coverage(path: Path, comparison: Comparison, tests: Collection[str]) -> Evidence:
    """Convert coverage.py JSON produced at the base revision to a compact artifact."""
    base = comparison.before
    if not _COMMIT.fullmatch(base.label):
        raise EvidenceError("coverage evidence requires a Git baseline commit")
    data = _document(path, MAX_COVERAGE_BYTES, "coverage report")
    metadata = data.get("meta")
    if not isinstance(metadata, dict) or metadata.get("show_contexts") is not True:
        raise EvidenceError("coverage report has no contexts; export with coverage json --show-contexts")
    files = data.get("files")
    if not isinstance(files, dict):
        raise EvidenceError("coverage report has no files object")

    known_tests = {test for test in tests if _tracked(base, test)}
    observations = defaultdict(set)
    count = 0
    for raw_file, file_data in files.items():
        source = _coverage_path(raw_file)
        if source is None or not _tracked(base, source):
            continue
        contexts = file_data.get("contexts") if isinstance(file_data, dict) else None
        if not isinstance(contexts, dict):
            raise EvidenceError("tracked coverage file must contain a contexts object")
        source_tests = observations[source]
        for line_contexts in contexts.values():
            if not isinstance(line_contexts, list) or not all(
                isinstance(context, str) for context in line_contexts
            ):
                raise EvidenceError("coverage line contexts must contain lists of strings")
            for context in line_contexts:
                test = _test_context(context)
                if test is not None and test in known_tests and test not in source_tests:
                    count += 1
                    if count > MAX_OBSERVATIONS:
                        raise EvidenceError("coverage report exceeds the test observation limit")
                    source_tests.add(test)

    if not count:
        raise EvidenceError("no tracked pytest test contexts found; collect with pytest --cov-context=test")
    return Evidence(base.label, {
        source: tuple(sorted(tests)) for source, tests in observations.items() if tests
    })


def read_evidence(path: Path) -> Evidence:
    data = _document(path, MAX_EVIDENCE_BYTES, "evidence artifact")
    version = data.get("schema_version")
    if type(version) is not int or version != 1:
        raise EvidenceError("unsupported evidence schema version; expected 1")
    base, files = data.get("base"), data.get("files")
    if not isinstance(base, str) or not _COMMIT.fullmatch(base):
        raise EvidenceError("evidence baseline must be a full lowercase Git commit ID")
    if not isinstance(files, dict):
        raise EvidenceError("evidence artifact has no files object")
    observations = {}
    count = 0
    for source, tests in files.items():
        if not _python_path(source) or not isinstance(tests, list) or not tests or not all(
            _python_path(test) for test in tests
        ):
            raise EvidenceError("evidence paths must be repository-relative Python files")
        count += len(tests)
        if count > MAX_OBSERVATIONS:
            raise EvidenceError("evidence artifact exceeds the test observation limit")
        observations[source] = tuple(sorted(set(tests)))
    return Evidence(base, observations)


def render_evidence(evidence: Evidence) -> str:
    raw = json.dumps({"schema_version": 1, "base": evidence.base, "files": evidence.files},
                     ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n"
    if len(raw) > MAX_EVIDENCE_BYTES:
        raise EvidenceError("serialized evidence artifact exceeds its size limit")
    return raw


def merge_evidence(shards: Iterable[Evidence]) -> Evidence:
    """Union observations from shards collected at the same Git baseline."""
    base = None
    observations: dict[str, set[str]] = {}
    count = 0
    size = 0
    for index, shard in enumerate(shards, start=1):
        if index > MAX_EVIDENCE_SHARDS:
            raise EvidenceError(f"cannot merge more than {MAX_EVIDENCE_SHARDS} evidence artifacts")
        if base is None:
            base = shard.base
            if not _COMMIT.fullmatch(base):
                raise EvidenceError("evidence baseline must be a full lowercase Git commit ID")
            size = len(render_evidence(Evidence(base, {})))
        elif shard.base != base:
            raise EvidenceError(f"evidence baseline {shard.base} does not match merge baseline {base}")
        for source, tests in shard.files.items():
            if not tests:
                continue
            if source not in observations:
                # The compact JSON entry adds a quoted key, a colon, brackets, and possibly a comma.
                size += len(json.dumps(source, ensure_ascii=True)) + 3 + bool(observations)
                observations[source] = set()
            source_tests = observations[source]
            for test in tests:
                if test in source_tests:
                    continue
                count += 1
                if count > MAX_OBSERVATIONS:
                    raise EvidenceError("merged evidence exceeds the test observation limit")
                size += len(json.dumps(test, ensure_ascii=True)) + bool(source_tests)
                if size > MAX_EVIDENCE_BYTES:
                    raise EvidenceError("merged evidence exceeds the artifact size limit")
                source_tests.add(test)

    if base is None:
        raise EvidenceError("merge needs at least one evidence artifact")
    return Evidence(base, {source: tuple(sorted(tests)) for source, tests in sorted(observations.items())})


def trace_evidence(
    evidence: Evidence, comparison: Comparison, sources: Collection[str], surviving: Collection[str],
) -> dict[str, tuple[str, ...]]:
    """Return surviving tests and changed source paths observed at the base."""
    if evidence.base != comparison.before.label:
        raise EvidenceError(
            f"evidence baseline {evidence.base} does not match comparison base {comparison.before.label}"
        )
    traces = defaultdict(set)
    for source in set(sources) & evidence.files.keys():
        if not _tracked(comparison.before, source):
            continue
        for test in evidence.files[source]:
            if test in surviving and _tracked(comparison.before, test) and _tracked(comparison.after, test):
                traces[test].add(source)
    return {test: tuple(sorted(traces[test])) for test in sorted(traces)}
