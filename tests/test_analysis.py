import hashlib
import unittest

from testtrail.analysis import analyze
from testtrail.demo import demo_comparison
from testtrail.graph import DEFAULT_ROOTS
from testtrail.model import Comparison, Snapshot, TreeEntry


def comparison(base, updates):
    head = {key: updates.get(key, value) for key, value in (base | updates).items()}
    blobs = {}
    snapshots = []
    for name, entries in (("base", base), ("head", head)):
        tree = {}
        for path, source in entries.items():
            if source is None:
                continue
            if isinstance(source, TreeEntry):
                tree[path] = source
                continue
            data = source.encode("utf-8") if isinstance(source, str) else source
            oid = hashlib.sha256(data).hexdigest()
            blobs[oid] = data
            tree[path] = TreeEntry("100644", oid, len(data))
        snapshots.append(Snapshot(name, tree))
    return Comparison(*snapshots, blobs)


def report(base, updates, **kwargs):
    return analyze(comparison(base, updates), **kwargs)


class AnalysisTests(unittest.TestCase):
    def test_demo_has_four_real_trails(self):
        result = analyze(demo_comparison())
        self.assertEqual(result.decision, "selected")
        self.assertEqual(result.changed, ("src/pier/rates.py",))
        self.assertEqual(len(result.tests), 14)
        self.assertEqual(len(result.impacts), 4)
        by_test = {match.test: match.trail for match in result.impacts}
        self.assertEqual(by_test["tests/checkout/test_returns.py"], (
            "src/pier/rates.py", "src/pier/quote.py", "tests/checkout/conftest.py",
            "tests/checkout/test_returns.py"
        ))

    def test_empty_tree_and_no_changes(self):
        result = report({}, {})
        self.assertEqual(result.decision, "none")
        self.assertEqual(result.selected, ())

    def test_detects_absolute_relative_and_from_package_imports(self):
        base = {
            "src/shop/cart.py": "def total(): return 1",
            "src/shop/pay.py": "from .cart import total",
            "src/shop/extra/utils.py": "from ..pay import total",
            "tests/test_pay.py": "import shop.extra.utils",
            "tests/test_cart.py": "from shop import cart",
            "tests/test_other.py": "pass",
        }
        result = report(base, {"src/shop/cart.py": "def total(): return 2"})
        self.assertEqual(result.decision, "selected")
        self.assertEqual(result.selected, ("tests/test_cart.py", "tests/test_pay.py"))
        self.assertEqual(len(result.impacts[1].trail), 4)

    def test_pytest_prepend_discovers_sibling_imports_in_nested_standalone_tests(self):
        base = {
            "tests/unit/helper.py": "from support import limit",
            "tests/unit/support.py": "limit = 1",
            "tests/unit/test_local.py": "from helper import limit",
            "tests/test_absolute.py": "from tests.unit.helper import limit",
        }
        result = report(base, {"tests/unit/support.py": "limit = 2"})
        self.assertEqual(result.decision, "selected")
        self.assertEqual(result.selected, ("tests/test_absolute.py", "tests/unit/test_local.py"))
        self.assertEqual(result.impacts[1].trail, (
            "tests/unit/support.py", "tests/unit/helper.py", "tests/unit/test_local.py"
        ))

    def test_custom_roots_match_whole_components_and_keep_unicode_imports(self):
        base = {
            "lib/目录/billing.py": "fee = 1",
            "library/目录/billing.py": "fee = 1",
            "tests/test_custom.py": "from 目录.billing import fee",
            "tests/test_default.py": "from library.目录.billing import fee",
        }
        roots = DEFAULT_ROOTS + ("./lib/", "lib")
        custom = report(base, {"lib/目录/billing.py": "fee = 2"}, roots=roots)
        default = report(base, {"library/目录/billing.py": "fee = 2"}, roots=roots)
        self.assertEqual((custom.decision, custom.selected), ("selected", ("tests/test_custom.py",)))
        self.assertEqual((default.decision, default.selected), ("selected", ("tests/test_default.py",)))

    def test_package_initializers_affect_implicit_imports(self):
        base = {"tests/__init__.py": "value = 1", "tests/test_suite.py": "pass",
                "test_outside.py": "pass"}
        result = report(base, {"tests/__init__.py": "value = 2"})
        self.assertEqual(result.selected, ("tests/test_suite.py",))

    def test_cycle_terminates_and_chooses_shortest_path(self):
        base = {"a.py": "import b", "b.py": "import a", "c.py": "import b",
                "test_a.py": "import c\nimport a"}
        result = report(base, {"a.py": "import b\nvalue = 3"})
        self.assertEqual(result.impacts[0].trail, ("a.py", "test_a.py"))

    def test_direct_test_change_ranked_before_transitive_impact(self):
        base = {"a.py": "n = 1", "test_a.py": "import a", "test_b.py": "n = 2"}
        result = report(base, {"a.py": "n = 3", "test_b.py": "n = 4"})
        self.assertEqual(result.impacts[0].trail, ("test_b.py",))
        self.assertEqual(result.impacts[1].trail, ("a.py", "test_a.py"))

    def test_removed_dependency_uses_base_graph(self):
        base = {"foo.py": "value = 1", "test_foo.py": "import foo", "test_bar.py": "pass"}
        result = report(base, {"foo.py": None})
        self.assertEqual(result.decision, "selected")
        self.assertEqual(result.impacts[0].revision, "base")
        self.assertEqual(result.impacts[0].trail, ("foo.py", "test_foo.py"))

    def test_new_dependency_uses_head_graph(self):
        base = {"test_foo.py": "pass", "test_bar.py": "pass"}
        result = report(base, {"foo.py": "value = 1", "test_foo.py": "import foo"})
        self.assertEqual(result.decision, "selected")
        self.assertEqual(result.impacts[0].revision, "head")
        self.assertEqual(result.selected, ("test_foo.py",))

    def test_removed_test_recommends_the_full_surviving_suite(self):
        base = {"test_old.py": "pass", "test_other.py": "pass"}
        result = report(base, {"test_old.py": None})
        self.assertEqual(result.decision, "full")
        self.assertEqual(result.selected, ("test_other.py",))

    def test_unmapped_source_change_recommends_full_suite(self):
        base = {"orphan.py": "n = 1", "test_other.py": "pass"}
        result = report(base, {"orphan.py": "n = 2"})
        self.assertEqual(result.decision, "full")
        self.assertIn("orphan.py: no surviving test reached it", result.reasons)

    def test_non_python_change_is_full_unless_explicitly_ignored(self):
        base = {"docs/install.md": "v1", "test_other.py": "pass"}
        edits = {"docs/install.md": "v2"}
        self.assertEqual(report(base, edits).decision, "full")
        ignored = report(base, edits, ignore=("docs/*",))
        self.assertEqual(ignored.decision, "none")
        self.assertEqual(ignored.ignored, ("docs/install.md",))

    def test_ignore_cannot_hide_changed_python_or_symlinks(self):
        base = {"test_this.py": "pass"}
        result = report(base, {
            "test_this.py": "# changed",
            "README.md": TreeEntry("120000", "mock", 10),
        }, ignore=("*",))
        self.assertEqual(result.ignored, ())
        self.assertEqual(result.decision, "full")
        self.assertEqual(result.impacts[0].test, "test_this.py")

    def test_fixture_changes_select_only_tests_in_its_subtree(self):
        base = {"tests/unit/conftest.py": "import logic", "logic.py": "n = 1",
                "tests/unit/nested/test_one.py": "pass", "tests/test_two.py": "pass"}
        result = report(base, {"logic.py": "n = 2"})
        self.assertEqual(result.selected, ("tests/unit/nested/test_one.py",))
        self.assertIn("tests/unit/conftest.py", result.impacts[0].trail)

    def test_root_conftest_and_literal_plugins_reach_all_tests(self):
        base = {"conftest.py": 'pytest_plugins = ["fixture_plugin"]',
                "fixture_plugin.py": "value = 1", "test_one.py": "pass",
                "tests/platform/test_two.py": "pass"}
        result = report(base, {"fixture_plugin.py": "value = 2"})
        self.assertEqual(result.decision, "selected")
        self.assertEqual(result.selected, ("test_one.py", "tests/platform/test_two.py"))

    def test_literal_dynamic_imports_and_aliases(self):
        base = {
            "pkg/core.py": "value = 1",
            "pkg/wrapper.py": 'from importlib import import_module as load\n'
                              'core = load(".core", package=__package__)',
            "test_core.py": 'import builtins as b\ncore = b.__import__("pkg.core")',
            "test_wrapper.py": "import pkg.wrapper",
            "test_other.py": "pass",
        }
        result = report(base, {"pkg/core.py": "value = 2"})
        self.assertEqual(result.decision, "selected")
        self.assertEqual(result.selected, ("test_core.py", "test_wrapper.py"))

    def test_pytest_importorskip_adds_optional_module_dependencies(self):
        base = {
            "src/bridge.py": "version = 1",
            "tests/test_direct.py": "import bridge",
            "tests/test_optional.py": 'import pytest as p\nmodule = p.importorskip("bridge")',
            "tests/test_keyword.py": 'from pytest import importorskip as optional\n'
                                     'module = optional(modname="bridge")',
            "tests/test_unrelated.py": "pass",
        }
        result = report(base, {"src/bridge.py": "version = 2"})
        self.assertEqual(result.decision, "selected")
        self.assertEqual(result.selected, (
            "tests/test_direct.py", "tests/test_keyword.py", "tests/test_optional.py"
        ))

    def test_nonliteral_pytest_importorskip_requires_full_suite(self):
        result = report({
            "tests/test_optional.py": "import pytest\npytest.importorskip(module_name)",
        }, {"tests/test_optional.py": "import pytest\npytest.importorskip(other_name)"})
        self.assertEqual(result.decision, "full")
        self.assertTrue(any("nonliteral dynamic import" in reason for reason in result.reasons))

    def test_nonliteral_dynamic_import_and_plugin_require_full_suite(self):
        base = {"pkg.py": "value = 1", "test_one.py": "import pkg",
                "test_two.py": "import importlib as loader\nloader.import_module(name)",
                "conftest.py": "pytest_plugins = configured_plugins"}
        result = report(base, {"pkg.py": "value = 2"})
        self.assertEqual(result.decision, "full")
        self.assertTrue(any("nonliteral dynamic import" in reason for reason in result.reasons))
        self.assertTrue(any("nonliteral pytest_plugins" in reason for reason in result.reasons))
        self.assertEqual(result.impacts[0].test, "test_one.py")

    def test_malformed_python_requires_full_without_raising(self):
        result = report({"test_one.py": "pass"}, {"test_one.py": "def ?"})
        self.assertEqual(result.decision, "full")
        self.assertIn("test_one.py: cannot parse Python at line 1", result.reasons)

    def test_parser_respects_declared_source_encoding(self):
        base = {"test_local.py": b'# coding: latin-1\nlabel = "\xe9"\n'}
        result = report(base, {"test_local.py": b'# coding: latin-1\nlabel = "\xe0"\n'})
        self.assertEqual(result.decision, "selected")

    def test_custom_module_root_and_test_convention(self):
        base = {"packages/shop/source/parts/rates.py": "fee = 1",
                "checks/check_bill.py": "import parts.rates", "tests/test_other.py": "pass"}
        result = report(
            base, {"packages/shop/source/parts/rates.py": "fee = 2"},
            roots=DEFAULT_ROOTS + ("packages/shop/source",), test_patterns=("checks/check_*.py",),
        )
        self.assertEqual(result.decision, "selected")
        self.assertEqual(result.selected, ("checks/check_bill.py",))

    def test_missing_blob_and_no_discovered_tests(self):
        huge = TreeEntry("100644", "unread", 2 * 1024**2)
        result = report({}, {"module.py": huge})
        self.assertEqual(result.decision, "full")
        self.assertIn("no test files discovered in the head revision", result.reasons)
        self.assertIn("module.py: Python source exceeds the scan budget", result.reasons)
