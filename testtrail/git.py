"""Read Git object data without checking out or importing project code."""

import os
import re
import subprocess
from io import BytesIO
from pathlib import Path

from .model import Comparison, Snapshot, TreeEntry

MAX_FILE_BYTES = 1024**2
MAX_BATCH_BYTES = 64 * 1024**2
MAX_READ_BYTES = 8 * 1024**2
MAX_READ_OBJECTS = 8_192
OID = re.compile(rb"[0-9a-f]{40}|[0-9a-f]{64}")
LOCATION_ENV = {
    "GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_NAMESPACE",
    "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_SHALLOW_FILE",
    "GIT_GRAFT_FILE", "GIT_QUARANTINE_PATH", "GIT_IMPLICIT_WORK_TREE", "GIT_PREFIX",
}


class GitError(Exception):
    """Git was unavailable or could not read the requested snapshots."""

    def __init__(self, message: str, returncode: int | None = None):
        super().__init__(message)
        self.returncode = returncode


def _run(repo: Path, *args: str, stdin: bytes | None = None) -> bytes:
    # The requested path controls repository discovery, including from Git hooks.
    env = {key: value for key, value in os.environ.items() if key not in LOCATION_ENV}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
               GIT_NO_REPLACE_OBJECTS="1", GIT_OPTIONAL_LOCKS="0")
    try:
        result = subprocess.run(
            ["git", "--no-pager", "-C", str(repo), *args],
            input=stdin, stdin=subprocess.DEVNULL if stdin is None else None,
            capture_output=True, env=env, timeout=45, check=False,
        )
    except FileNotFoundError as error:
        raise GitError("Git is required for repository comparisons") from error
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GitError(f"could not run git {args[0]}: {error}") from error
    if result.returncode:
        details = result.stderr.decode("utf-8", "backslashreplace").strip()
        raise GitError(f"git {args[0]} failed: {details or 'no diagnostic available'}",
                       result.returncode)
    return result.stdout


def repo_root(repo: Path) -> Path:
    """Return the working tree root for a path inside a local checkout."""
    raw = _run(repo, "rev-parse", "--show-toplevel")
    return Path(os.fsdecode(raw.removesuffix(b"\n")))


def _commit(repo: Path, revision: str) -> str:
    if not revision or "\0" in revision:
        raise GitError("empty or invalid commit reference")
    try:
        value = _run(repo, "rev-parse", "--verify", "--end-of-options",
                     revision + "^{commit}").strip()
    except GitError as error:
        if error.returncode is None:
            raise
        hint = f"Check that {revision!r} and its history exist in this checkout."
        raise GitError(f"{error}. {hint}", error.returncode) from error
    if not OID.fullmatch(value):
        raise GitError("Git returned an invalid commit ID")
    return value.decode("ascii")


def _merge_base(repo: Path, base: str, head: str) -> str:
    try:
        bases = _run(repo, "merge-base", "--all", base, head).split()
    except GitError as error:
        if error.returncode != 1:
            raise
        if _run(repo, "rev-parse", "--is-shallow-repository").strip() == b"true":
            raise GitError("no common ancestor found in the shallow checkout. Fetch more history "
                           "or use fetch-depth: 0 in GitHub Actions") from error
        raise GitError("commits have no common ancestor. Omit --merge-base to compare them directly") from error
    if len(bases) != 1:
        raise GitError("comparison has multiple merge bases. Supply an explicit base commit")
    if not OID.fullmatch(bases[0]):
        raise GitError("Git returned an invalid merge-base commit ID")
    return bases[0].decode("ascii")


def _snapshot(repo: Path, revision: str) -> Snapshot:
    listing = _run(repo, "ls-tree", "-r", "-z", "--full-tree", revision)
    entries = {}
    for record in listing.split(b"\0"):
        if not record:
            continue
        try:
            metadata, raw_path = record.split(b"\t", 1)
            mode, kind, oid = metadata.split()
            path = os.fsdecode(raw_path)
            if not path or path in entries or kind not in {b"blob", b"commit"} or not OID.fullmatch(oid):
                raise ValueError("invalid tree entry")
            entries[path] = TreeEntry(mode.decode("ascii"), oid.decode("ascii"), 0)
        except ValueError as error:
            raise GitError("Git returned an invalid tree entry") from error
    return Snapshot(revision, entries)


def _requests(repo: Path, mode: str, oids: list[str]) -> bytes:
    return _run(repo, "cat-file", mode, "--buffer", stdin=("\n".join(oids) + "\n").encode("ascii"))


def _blob_sizes(repo: Path, oids: list[str]) -> dict[str, int]:
    sizes = {}
    for offset in range(0, len(oids), MAX_READ_OBJECTS):
        batch = oids[offset:offset + MAX_READ_OBJECTS]
        records = _requests(repo, "--batch-check", batch).splitlines()
        if len(records) != len(batch):
            raise GitError("Git returned an incomplete list of Python blobs")
        for oid, record in zip(batch, records):
            fields = record.decode("ascii", "replace").split()
            if fields == [oid, "missing"]:
                raise GitError("required Python blobs are missing locally. Populate the checkout "
                               "before running Testtrail (partial clones may omit them)")
            if len(fields) != 3 or fields[:2] != [oid, "blob"] or not fields[2].isdecimal():
                raise GitError("Git returned an unexpected Python blob")
            sizes[oid] = int(fields[2])
    return sizes


def _python_entries(snapshot: Snapshot) -> dict[str, TreeEntry]:
    return {path: entry for path, entry in snapshot.entries.items()
            if path.endswith(".py") and entry.regular}


def _snapshot_sizes(snapshot: Snapshot, sizes: dict[str, int]) -> Snapshot:
    entries = {
        path: TreeEntry(entry.mode, entry.oid, sizes[entry.oid])
        if path.endswith(".py") and entry.regular else entry
        for path, entry in snapshot.entries.items()
    }
    return Snapshot(snapshot.label, entries)


def _read_blobs(repo: Path, sizes: dict[str, int]) -> dict[str, bytes]:
    blobs = {}
    request = []
    total = 0
    batch_bytes = 0
    for oid, size in sizes.items():
        if size <= MAX_FILE_BYTES and total + size <= MAX_BATCH_BYTES:
            if request and (batch_bytes + size > MAX_READ_BYTES or len(request) >= MAX_READ_OBJECTS):
                blobs.update(_read_batch(repo, request, sizes))
                request = []
                batch_bytes = 0
            request.append(oid)
            total += size
            batch_bytes += size
    if request:
        blobs.update(_read_batch(repo, request, sizes))
    return blobs


def _read_batch(repo: Path, request: list[str], sizes: dict[str, int]) -> dict[str, bytes]:
    stream = BytesIO(_requests(repo, "--batch", request))
    blobs = {}
    for oid in request:
        expected = f"{oid} blob {sizes[oid]}\n".encode("ascii")
        if stream.readline() != expected:
            raise GitError("Git returned a missing or unexpected Python blob")
        data = stream.read(sizes[oid])
        if len(data) != sizes[oid] or stream.read(1) != b"\n":
            raise GitError("Git returned an incomplete Python blob")
        blobs[oid] = data
    if stream.read(1):
        raise GitError("Git returned unexpected data after the Python blobs")
    return blobs


def read_comparison(repo: Path, base: str, head: str, merge_base: bool) -> Comparison:
    base_id = _commit(repo, base)
    head_id = _commit(repo, head)
    if merge_base and base_id != head_id:
        base_id = _merge_base(repo, base_id, head_id)
    before = _snapshot(repo, base_id)
    after = before if head_id == base_id else _snapshot(repo, head_id)
    if before is after:
        return Comparison(before, after, {})
    changed = {
        path
        for path in before.entries.keys() | after.entries.keys()
        if path.endswith(".py") and before.entries.get(path) != after.entries.get(path)
    }
    if not changed:
        return Comparison(before, after, {})
    left, right = _python_entries(before), _python_entries(after)
    paths = sorted(left.keys() | right.keys(), key=lambda path: (path not in changed, path))
    oids = list(dict.fromkeys(entries[path].oid for path in paths
                              for entries in (right, left) if path in entries))
    sizes = _blob_sizes(repo, oids)
    return Comparison(_snapshot_sizes(before, sizes), _snapshot_sizes(after, sizes),
                      _read_blobs(repo, sizes))
