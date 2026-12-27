"""Index each revision's Python modules and test dependencies."""

import ast
import keyword
from collections import defaultdict
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from .model import Snapshot

DEFAULT_ROOTS = (".", "src", "tests")


@dataclass(frozen=True)
class ImportFacts:
    names: frozenset[str]
    gaps: tuple[str, ...]
    plugins: tuple[str, ...]


ImportCache = dict[tuple[str, frozenset[str]], ImportFacts | str]


@dataclass(frozen=True)
class Graph:
    imports: dict[str, set[str]]
    tests: frozenset[str]
    gaps: tuple[str, ...]
    plugin_registrations: dict[str, tuple[str, ...]]


def discover_tests(snapshot: Snapshot, patterns: tuple[str, ...]) -> frozenset[str]:
    return frozenset(
        path for path in snapshot.entries if path.endswith(".py") and _test(path, patterns)
    )


def _pytest_import_roots(paths: tuple[str, ...], tests: frozenset[str]) -> set[str]:
    tracked = set(paths)
    directories = {
        path.rpartition("/")[0]
        for path in paths
        if path in tests or path.rpartition("/")[2] == "conftest.py"
    }
    roots = set()
    for directory in directories:
        # Prepend mode puts the parent of the outermost regular package on sys.path.
        while directory and f"{directory}/__init__.py" in tracked:
            directory = directory.rpartition("/")[0]
        roots.add(directory)
    return roots


class ModuleIndex:
    def __init__(self, paths: tuple[str, ...], roots: tuple[str, ...], tests: frozenset[str]):
        self.names = defaultdict(set)
        self.paths = defaultdict(set)
        self.members = defaultdict(set)
        import_roots = {PurePosixPath(root).parts for root in roots}
        import_roots.update(tuple(root.split("/")) if root else ()
                            for root in _pytest_import_roots(paths, tests))
        for path in paths:
            # Git tree paths are already repository-relative and slash-delimited.
            parts = tuple(path[:-3].split("/"))
            for depth in range(len(parts)):
                if parts[:depth] in import_roots:
                    self._index(path, parts[depth:])

    def _index(self, path: str, parts: tuple[str, ...]) -> None:
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if parts and all(part.isidentifier() and not keyword.iskeyword(part) for part in parts):
            name = ".".join(parts)
            self.names[path].add(name)
            self.paths[name].add(path)
            if len(parts) > 1:
                self.members[name.rpartition(".")[0]].add(path)

    def resolve(self, name: str) -> set[str]:
        files = set()
        if name.endswith(".*"):
            name = name[:-2]
            files.update(self.members.get(name, ()))
        while name:
            files.update(self.paths.get(name, ()))
            name = name.rpartition(".")[0]
        return files

    def package_names(self, path: str) -> set[str]:
        return {
            name if path.endswith("/__init__.py") else name.rpartition(".")[0]
            for name in self.names[path]
        }


def _test(path: str, patterns: tuple[str, ...]) -> bool:
    name = path.rpartition("/")[2]
    return name != "conftest.py" and (
        fnmatchcase(name, "test_*.py") or fnmatchcase(name, "*_test.py")
        or any(fnmatchcase(path, pattern) for pattern in patterns)
    )


def _relative(module: str, level: int, packages: set[str]) -> set[str]:
    resolved = set()
    for package in packages:
        parts = package.split(".") if package else []
        if len(parts) >= level:
            prefix = ".".join(parts[:len(parts) - level + 1])
            resolved.add(f"{prefix}.{module}" if module else prefix)
    return resolved


def _argument(node: ast.Call, position: int, name: str) -> ast.expr | None:
    if len(node.args) > position:
        return node.args[position]
    return next((argument.value for argument in node.keywords if argument.arg == name), None)


def _string(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _dynamic_modules(
    node: ast.Call, direct: dict[str, str], attributes: dict[tuple[str, str], str],
    packages: set[str],
) -> set[str] | None:
    func = node.func
    if isinstance(func, ast.Name):
        kind = direct.get(func.id)
    elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        kind = attributes.get((func.value.id, func.attr))
    else:
        kind = None
    if kind is None:
        return set()
    name = _string(_argument(node, 0, "modname" if kind == "importorskip" else "name"))
    if not name:
        return None
    if kind == "__import__":
        level = _argument(node, 4, "level")
        if level is not None and (not isinstance(level, ast.Constant) or level.value != 0):
            return None
        fromlist = _argument(node, 3, "fromlist")
        if fromlist is not None and not (isinstance(fromlist, ast.Constant) and fromlist.value is None):
            if not isinstance(fromlist, (ast.Tuple, ast.List)):
                return None
            members = [_string(item) for item in fromlist.elts]
            if name.startswith(".") or any(member is None for member in members):
                return None
            return {name} | {f"{name}.{member}" for member in members}
    if not name.startswith("."):
        return {name}
    if kind != "import_module":
        return None
    package = _argument(node, 1, "package")
    literal_package = _string(package)
    if literal_package:
        packages = {literal_package}
    elif not isinstance(package, ast.Name) or package.id != "__package__":
        return None
    module = name.lstrip(".")
    return _relative(module, len(name) - len(module), packages) or None


def _imports(tree: ast.Module, packages: set[str]) -> ImportFacts:
    wanted = set()
    gaps = []
    calls = []
    registered = []
    direct = {"__import__": "__import__"}
    attributes = {
        ("importlib", "import_module"): "import_module",
        ("builtins", "__import__"): "__import__",
        ("pytest", "importorskip"): "importorskip",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            calls.append(node)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                wanted.add(alias.name)
                if alias.name == "importlib":
                    attributes[(alias.asname or "importlib", "import_module")] = "import_module"
                if alias.name == "builtins":
                    attributes[(alias.asname or "builtins", "__import__")] = "__import__"
                if alias.name == "pytest":
                    attributes[(alias.asname or "pytest", "importorskip")] = "importorskip"
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            prefixes = _relative(module, node.level, packages) if node.level else {module}
            if node.level and not prefixes:
                gaps.append(f"relative import has no known package at line {node.lineno}")
            wanted.update(prefixes)
            for alias in node.names:
                wanted.update(f"{prefix}.{alias.name}" for prefix in prefixes)
                if not node.level and (module, alias.name) in {
                    ("importlib", "import_module"), ("builtins", "__import__"),
                    ("pytest", "importorskip"),
                }:
                    direct[alias.asname or alias.name] = alias.name

    for node in calls:
        modules = _dynamic_modules(node, direct, attributes, packages)
        if modules is None:
            gaps.append(f"nonliteral dynamic import at line {node.lineno}")
        else:
            wanted.update(modules)
    for assignment in tree.body:
        if isinstance(assignment, ast.Assign):
            targets = assignment.targets
        elif isinstance(assignment, ast.AnnAssign):
            targets = [assignment.target]
        else:
            continue
        if not any(isinstance(target, ast.Name) and target.id == "pytest_plugins" for target in targets):
            continue
        value = assignment.value
        values = value.elts if isinstance(value, (ast.List, ast.Tuple)) else [value]
        plugins = [_string(item) for item in values]
        if all(plugins):
            wanted.update(plugins)
            registered.extend(plugins)
        else:
            gaps.append(f"nonliteral pytest_plugins at line {assignment.lineno}")
    return ImportFacts(frozenset(wanted | packages), tuple(gaps), tuple(registered))


def _source_imports(data: bytes, packages: set[str]) -> ImportFacts | str:
    try:
        tree = ast.parse(data)
    except (SyntaxError, UnicodeError, ValueError, RecursionError) as error:
        line = getattr(error, "lineno", None)
        return f"cannot parse Python{f' at line {line}' if line else ''}"
    return _imports(tree, packages)


def _pytest_plugins(
    index: ModuleIndex, declared: dict[str, tuple[str, ...]], entrypoints: frozenset[str],
) -> tuple[set[str], dict[str, tuple[str, ...]]]:
    dependencies = set()
    registrations = {}
    pending = list(entrypoints & declared.keys())
    while pending:
        path = pending.pop()
        if path in registrations:
            continue
        registrations[path] = declared[path]
        for name in declared[path]:
            dependencies.update(index.resolve(name))
            pending.extend(declared.keys() & index.paths.get(name, ()))
    return dependencies, registrations


def build_graph(
    snapshot: Snapshot, blobs: dict[str, bytes], roots: tuple[str, ...],
    test_patterns: tuple[str, ...], import_cache: ImportCache,
) -> Graph:
    paths = tuple(sorted(path for path in snapshot.entries if path.endswith(".py")))
    tests = discover_tests(snapshot, test_patterns)
    index = ModuleIndex(paths, roots, tests)
    dependencies = {}
    declared = {}
    gaps = []
    for path in paths:
        entry = snapshot.entries[path]
        if not entry.regular:
            gaps.append(f"{path}: Python path is not a regular Git blob")
            continue
        if entry.oid not in blobs:
            gaps.append(f"{path}: Python source exceeds the scan budget")
            continue
        packages = index.package_names(path)
        key = (entry.oid, frozenset(packages))
        if key not in import_cache:
            import_cache[key] = _source_imports(blobs[entry.oid], packages)
        facts = import_cache[key]
        if isinstance(facts, str):
            gaps.append(f"{path}: {facts}")
            continue
        if facts.plugins:
            declared[path] = facts.plugins
        gaps.extend(f"{path}: {gap}" for gap in facts.gaps)
        imported = set()
        for name in facts.names:
            imported.update(index.resolve(name))
        dependencies[path] = imported - {path}

    conftests = {path.rpartition("/")[0]: path for path in paths
                 if path.rpartition("/")[2] == "conftest.py"}
    plugin_modules, registrations = _pytest_plugins(index, declared, tests | frozenset(conftests.values()))
    for test in tests:
        if plugin_modules:
            dependencies.setdefault(test, set()).update(plugin_modules - {test})
        if conftests:
            directory = test.rpartition("/")[0]
            while directory:
                if directory in conftests:
                    dependencies.setdefault(test, set()).add(conftests[directory])
                directory = directory.rpartition("/")[0]
            if "" in conftests:
                dependencies.setdefault(test, set()).add(conftests[""])
    return Graph(dependencies, tests, tuple(gaps), registrations)
