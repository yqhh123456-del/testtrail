import unittest

from test_analysis import report
from testtrail.evidence import Evidence


class PytestImportScopeTests(unittest.TestCase):
    def test_plugin_declared_in_test_module_reaches_other_test_files(self):
        source = "support/plugin_config.py"
        plugin = "support/plugin.py"
        registrar = "tests/test_registration.py"
        outside = "tests/external/test_consumer.py"
        base = {
            source: "limit = 1",
            plugin: "from support.plugin_config import limit",
            registrar: 'pytest_plugins = ("support.plugin",)',
            outside: "pass",
        }
        result = report(base, {source: "limit = 2"})
        self.assertEqual(result.decision, "selected")
        self.assertEqual(result.selected, (outside, registrar))
        consumer = next(impact for impact in result.impacts if impact.test == outside)
        self.assertEqual(consumer.trail[0], source)
        self.assertIn(plugin, consumer.trail)
        self.assertEqual(consumer.trail[-1], outside)

    def test_plain_conftest_preserves_directory_scope(self):
        source = "support/local.py"
        conftest = "tests/region/conftest.py"
        inside = "tests/region/sub/test_local.py"
        outside = "tests/external/test_other.py"
        base = {
            source: "limit = 1",
            conftest: "from support.local import limit",
            inside: "pass",
            outside: "pass",
        }
        result = report(base, {source: "limit = 2"})
        self.assertEqual(result.decision, "selected")
        self.assertEqual(result.selected, (inside,))
        self.assertEqual(result.impacts[0].trail, (source, conftest, inside))

    def test_packaged_tests_import_from_the_topmost_contiguous_package(self):
        helper = "components/store/specs/helper.py"
        nested = "components/store/specs/smoke/test_live.py"
        direct = "tests/test_comparison.py"
        base = {
            "components/store/specs/__init__.py": "",
            "components/store/specs/smoke/__init__.py": "",
            helper: "rate = 1",
            nested: "from specs.helper import rate",
            direct: "from components.store.specs.helper import rate",
            "tests/test_unrelated.py": "pass",
        }
        result = report(base, {helper: "rate = 2"})
        self.assertEqual(result.decision, "selected")
        self.assertEqual(result.selected, (nested, direct))
        consumer = next(impact for impact in result.impacts if impact.test == nested)
        self.assertEqual(consumer.trail, (helper, nested))

    def test_nested_plugins_propagate_and_registration_removal_triggers_full(self):
        base = {
            "support/outer.py": 'pytest_plugins = ["support.inner"]',
            "support/inner.py": "limit = 1",
            "tests/test_registration.py": 'pytest_plugins = ["support.outer"]',
            "tests/test_consumer.py": "pass",
        }
        plugin = report(base, {"support/inner.py": "limit = 2"})
        self.assertEqual(plugin.decision, "selected")
        self.assertEqual(plugin.selected, ("tests/test_consumer.py", "tests/test_registration.py"))
        removed = report(base, {"tests/test_registration.py": "pass"})
        self.assertEqual(removed.decision, "full")
        self.assertIn("pytest plugin registrations changed", removed.reasons)

    def test_focused_collection_cannot_drop_test_module_registrar(self):
        base = {
            "support/plugin.py": "limit = 1",
            "tests/test_registration.py": 'pytest_plugins = ["support.plugin"]',
            "tests/test_consumer.py": "pass",
        }
        result = report(base, {"tests/test_consumer.py": "assert True"})
        self.assertEqual(result.decision, "full")
        self.assertIn("tests/test_registration.py: focused collection would omit a pytest plugin registrar",
                      result.reasons)

    def test_baseline_evidence_cannot_clear_the_omitted_registrar_fallback(self):
        registrar = "tests/test_registration.py"
        consumer = "tests/test_consumer.py"
        base = {
            "support/plugin.py": "limit = 1",
            registrar: 'pytest_plugins = ["support.plugin"]',
            consumer: "pass",
        }
        result = report(base, {consumer: "assert True"}, evidence=Evidence("base", {consumer: (registrar,)}))
        self.assertEqual(result.decision, "full")
        self.assertEqual(result.evidence_observations, 1)
        self.assertIn(f"{registrar}: focused collection would omit a pytest plugin registrar", result.reasons)

    def test_unresolved_import_fromlist_uses_full_suite(self):
        base = {
            "pkg/__init__.py": "",
            "pkg/value.py": "limit = 1",
            "tests/test_direct.py": "from pkg import value",
            "tests/test_runtime.py": '__import__("pkg", fromlist=module_names)',
        }
        result = report(base, {"pkg/value.py": "limit = 2"})
        self.assertEqual(result.decision, "full")
        self.assertTrue(any("nonliteral dynamic import" in reason for reason in result.reasons))
