"""Find and explain affected tests, including dependencies from removed code."""

from collections import defaultdict, deque
from dataclasses import replace
from fnmatch import fnmatchcase

from .evidence import Evidence, trace_evidence
from .graph import DEFAULT_ROOTS, Graph, build_graph, discover_tests
from .model import Comparison, Impact, Result


def _reachable(edges: dict[str, set[str]], origins: set[str]) -> set[str]:
    seen = set(origins)
    queue = deque(sorted(origins))
    while queue:
        for neighbor in edges.get(queue.popleft(), ()):
            if neighbor not in seen:
                seen.add(neighbor)
                queue.append(neighbor)
    return seen


def _trace(
    graph: Graph, sources: set[str], surviving: frozenset[str], revision: str,
) -> tuple[list[Impact], set[str]]:
    tests = set(graph.tests & surviving)
    covered = _reachable(graph.imports, tests) & sources
    reverse = defaultdict(set)
    for consumer, dependencies in graph.imports.items():
        for dependency in dependencies:
            reverse[dependency].add(consumer)

    origins = sorted(sources)
    parent = dict.fromkeys(origins)
    queue = deque(origins)
    impacts = []
    while queue:
        path = queue.popleft()
        if path in tests:
            trail = [path]
            step = parent[path]
            while step is not None:
                trail.append(step)
                step = parent[step]
            impacts.append(Impact(path, tuple(reversed(trail)), revision))
        for consumer in sorted(reverse[path]):
            if consumer not in parent:
                parent[consumer] = path
                queue.append(consumer)
    return impacts, covered


def analyze(
    comparison: Comparison, *, roots: tuple[str, ...] = DEFAULT_ROOTS,
    test_patterns: tuple[str, ...] = (), ignore: tuple[str, ...] = (),
    evidence: Evidence | None = None,
) -> Result:
    before, after = comparison.before, comparison.after
    changed = tuple(sorted(
        path for path in before.entries.keys() | after.entries.keys()
        if before.entries.get(path) != after.entries.get(path)
    ))
    tests = discover_tests(after, test_patterns)
    ignored = tuple(
        path for path in changed if not path.endswith(".py")
        and all(entry.regular for entry in (before.entries.get(path), after.entries.get(path))
                if entry is not None)
        and any(fnmatchcase(path, pattern) for pattern in ignore)
    )
    relevant = set(changed) - set(ignored)
    sources = {path for path in relevant if path.endswith(".py")}
    reasons = {f"{path}: non-Python input changed" for path in relevant - sources}
    impacts = {}
    if relevant and not tests:
        reasons.add("no test files discovered in the head revision")
    if sources:
        import_cache = {}
        covered = set()
        registrations = {}
        for label, snapshot in (("head", after), ("base", before)):
            graph = build_graph(snapshot, comparison.blobs, roots, test_patterns, import_cache)
            reasons.update(graph.gaps)
            registrations[label] = graph.plugin_registrations
            matches, accounted_for = _trace(graph, sources & snapshot.entries.keys(), tests, label)
            covered.update(accounted_for)
            for match in matches:
                prior = impacts.get(match.test)
                if prior is None or len(match.trail) < len(prior.trail):
                    impacts[match.test] = match
        reasons.update(f"{path}: no surviving test reached it" for path in sources - covered)
        if registrations["base"] != registrations["head"]:
            reasons.add("pytest plugin registrations changed")

        if impacts:
            unselected_registrars = (registrations["head"].keys() & tests) - impacts.keys()
            reasons.update(f"{path}: focused collection would omit a pytest plugin registrar"
                           for path in unselected_registrars)

    evidence_observations = None
    if evidence is not None:
        observations = trace_evidence(evidence, comparison, sources, tests)
        evidence_observations = sum(map(len, observations.values()))
        for test, paths in observations.items():
            prior = impacts.get(test, Impact(test, (), "base"))
            impacts[test] = replace(prior, observed_paths=paths)
    ranked = tuple(sorted(
        impacts.values(), key=lambda match: (not match.trail, len(match.trail), match.test)
    ))
    decision = "full" if reasons else "selected" if ranked else "none"
    return Result(
        before.label, after.label, decision, changed, ignored,
        tuple(sorted(tests)), ranked, tuple(sorted(reasons)), evidence_observations,
    )
