"""Render the same decision for people and CI scripts."""

import json
import re
from collections.abc import Iterator
from pathlib import PurePosixPath

from .model import Result


def printable(text: str) -> str:
    return "".join(char if char.isprintable() else ascii(char)[1:-1] for char in text)


def _code(text: str) -> str:
    text = printable(text)
    fence = "`" * (max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    return f"{fence} {text} {fence}"


def render_json(result: Result) -> str:
    payload = {
        "schema_version": 1,
        "base": result.base,
        "head": result.head,
        "decision": result.decision,
        "changed_paths": result.changed,
        "ignored_paths": result.ignored,
        "discovered_tests": result.tests,
        "selected_tests": result.selected,
        "traced_tests": [
            {
                "test": impact.test,
                "trail": impact.trail,
                "revision": impact.revision,
                "observed_paths": impact.observed_paths,
            }
            for impact in result.impacts
        ],
        "reasons": result.reasons,
    }
    if result.evidence_observations is not None:
        payload["evidence"] = {"base": result.base, "matched_observations": result.evidence_observations}
    return json.dumps(payload, indent=2) + "\n"


def iter_markdown_lines(result: Result) -> Iterator[str]:
    """Render Markdown incrementally for consumers with a byte budget."""
    stats = (
        f"{len(result.changed)} changed · {len(result.impacts)}/{len(result.tests)} test files traced"
        f" · {len(result.ignored)} ignored"
    )
    yield from (
        "# Testtrail", "",
        f"**Decision: {result.decision.upper()}** · {stats}", "",
        f"{_code(result.base)} → {_code(result.head)}", "",
    )
    if result.evidence_observations is not None:
        count = result.evidence_observations
        noun = "pair" if count == 1 else "pairs"
        yield f"Baseline coverage matched {count} source/test {noun}."
        yield ""
    if result.reasons:
        yield from ("Run the repository's usual full test command.", "", "### Reasons", "")
        for reason in result.reasons:
            yield f"- {_code(reason)}"
        yield ""
    if result.changed:
        ignored = set(result.ignored)
        yield from ("### Changed paths", "")
        for path in result.changed:
            yield f"- {_code(path)}" + (" (ignored)" if path in ignored else "")
        yield ""
    if result.impacts:
        yield from ("### Import trails", "")
        for match in result.impacts:
            trail = " → ".join(map(_code, match.trail))
            yield f"- {trail} · {match.revision}" if trail else f"- {_code(match.test)}"
            if match.observed_paths:
                observed = ", ".join(map(_code, match.observed_paths))
                yield f"  - Observed on base: {observed}"


def render_markdown(result: Result) -> str:
    return "\n".join(iter_markdown_lines(result)).rstrip() + "\n"


def render_card(result: Result, color: bool = False) -> str:
    def paint(code: int, text: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if color else text

    changed = len(result.changed)
    traced = len(result.impacts)
    total = len(result.tests)
    count = round(20 * traced / total) if total else 0
    bar = paint(36, "█" * count) + paint(90, "░" * (20 - count))
    labels = {"selected": "TRACE FOUND", "full": "RUN FULL SUITE", "none": "NO TESTS SUGGESTED"}
    lines = [
        "TESTTRAIL  /  PYTHON CHANGE IMPACT",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        f"{changed} {'file' if changed == 1 else 'files'} changed"
        f"  →  {traced}/{total} test files traced",
        f"{bar}  {paint(33 if result.reasons else 36, labels[result.decision])}",
    ]
    if result.ignored:
        lines.append(f"{len(result.ignored)} path(s) ignored by rule")
    if result.reasons:
        lines.extend(["", f"FULL SUITE TRIGGERS  ·  {len(result.reasons)}"])
        lines.extend(f"  {printable(reason)}" for reason in result.reasons[:4])
        if len(result.reasons) > 4:
            lines.append("  … see --format markdown for all reasons")
    if result.impacts:
        lines.extend(["", "TRAILS  ·  changed file → test"])
        for impact in result.impacts[:5]:
            steps = " → ".join(printable(PurePosixPath(path).name) for path in impact.trail)
            revision = "  [base]" if impact.revision == "base" else ""
            lines.append(f"  {printable(impact.test)}{revision}")
            if steps:
                lines.append(f"    {steps}")
            if impact.observed_paths:
                observed = ", ".join(printable(path) for path in impact.observed_paths[:2])
                remaining = len(impact.observed_paths) - 2
                if remaining > 0:
                    observed += f" and {remaining} more"
                lines.append(f"    observed on base: {observed}")
        if traced > 5:
            lines.append(f"  … {traced - 5} more in --format markdown")
    return "\n".join(lines) + "\n"
