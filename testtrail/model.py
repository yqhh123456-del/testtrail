"""Represent immutable revision trees and analysis results."""

from dataclasses import dataclass

REGULAR_MODES = {"100644", "100755"}


@dataclass(frozen=True)
class TreeEntry:
    mode: str
    oid: str
    size: int

    @property
    def regular(self) -> bool:
        return self.mode in REGULAR_MODES


@dataclass(frozen=True)
class Snapshot:
    label: str
    entries: dict[str, TreeEntry]


@dataclass(frozen=True)
class Comparison:
    before: Snapshot
    after: Snapshot
    blobs: dict[str, bytes]


@dataclass(frozen=True)
class Impact:
    test: str
    trail: tuple[str, ...]
    revision: str
    observed_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class Result:
    base: str
    head: str
    decision: str
    changed: tuple[str, ...]
    ignored: tuple[str, ...]
    tests: tuple[str, ...]
    impacts: tuple[Impact, ...]
    reasons: tuple[str, ...]
    evidence_observations: int | None = None

    @property
    def selected(self) -> tuple[str, ...]:
        if self.decision == "full":
            return self.tests
        return tuple(sorted(impact.test for impact in self.impacts))
