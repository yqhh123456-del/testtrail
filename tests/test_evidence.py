import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from testtrail.evidence import (
    Evidence,
    EvidenceError,
    import_coverage,
    merge_evidence,
    read_evidence,
    render_evidence,
    trace_evidence,
)
from testtrail.model import Comparison, Snapshot, TreeEntry

PROJECT = Path(__file__).resolve().parents[1]
BASE = "b" * 40
HEAD = "a" * 40
SRC = "src/shop/rates.py"
SECOND = "src/shop/checkout.py"
TEST = "tests/test_rates.py"
OTHER = "tests/test_checkout.py"
DELETED = "tests/test_removed.py"
NEW = "tests/test_added.py"
REGULAR = TreeEntry("100644", "e" * 40, 10)
SYMLINK = TreeEntry("120000", "f" * 40, 10)


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix=".verified-evidence-", dir=PROJECT)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / "report.json"
        before = {path: REGULAR for path in (SRC, SECOND, TEST, OTHER, DELETED)}
        before["src/alias.py"] = SYMLINK
        after = {path: REGULAR for path in (SRC, SECOND, TEST, OTHER, NEW)}
        self.comparison = Comparison(Snapshot(BASE, before), Snapshot(HEAD, after), {})
        self.tests = (TEST, OTHER, DELETED)

    def report(self, files, metadata=None):
        if metadata is None:
            metadata = {"version": "7.8.0", "format": 3, "show_contexts": True}
        self.path.write_text(json.dumps({"meta": metadata, "files": files}), encoding="utf-8")

    def test_imports_pytest_run_fixture_and_teardown_contexts_at_file_granularity(self):
        self.report({
            SRC: {"contexts": {
                "4": [f"{TEST}::test_shipping|run", f"{DELETED}::test_shipping|run", ""],
                "6": [f"{TEST}::TestShipping::test_fixture[café|parcel::new]|setup"],
                "8": [f"./{OTHER}::test_checkout[regular]|teardown"],
            }},
            f"./{SECOND}": {"contexts": {"3": [f"{OTHER}::test_checkout|run"]}},
        })
        evidence = import_coverage(self.path, self.comparison, self.tests)
        self.assertEqual(evidence.base, BASE)
        self.assertEqual(evidence.files, {SRC: (OTHER, TEST, DELETED), SECOND: (OTHER,)})
        self.assertEqual(
            trace_evidence(evidence, self.comparison, (SRC, SECOND), (TEST, OTHER, NEW)),
            {TEST: (SRC,), OTHER: (SECOND, SRC)},
        )

    def test_untracked_absolute_traversal_external_contexts_and_symlinks_are_ignored(self):
        self.report({
            "src/alias.py": {"contexts": {"1": [f"{TEST}::test_shipping|run"]}},
            "/outside/artifact.py": {},
            "../../src/shop/rates.py": {},
            r"C:\src\shop\rates.py": {},
            "docs/shipping.md": {},
            SRC: {"contexts": {"1": [
                f"/checkout/{OTHER}::test_checkout|run", f"../{OTHER}::test_checkout|run",
                f"{NEW}::test_checkout|run", "tests/not_a_test.py::test_bad|setup",
                f"{OTHER}::test_checkout|unknown", f"{OTHER}::test_checkout",
                f"{OTHER}|run", "tests/test_checkout.py/../test_rates.py::test_checkout|run",
                f"{TEST}::test_shipping|run",
            ]}},
        })
        evidence = import_coverage(self.path, self.comparison, (*self.tests, NEW))
        self.assertEqual(evidence.files, {SRC: (TEST,)})

    def test_windows_coverage_paths_become_repository_relative_posix_paths(self):
        self.report({
            r".\src\shop\rates.py": {"contexts": {"1": [
                r".\tests\test_rates.py::test_shipping|run",
                r"C:\tests\test_checkout.py::test_checkout|setup",
                r"C:tests\test_checkout.py::test_checkout|setup",
                r"\\server\share\tests\test_checkout.py::test_checkout|setup",
                r"\tests\test_checkout.py::test_checkout|setup",
                r"..\tests\test_checkout.py::test_checkout|setup",
            ]}},
            r"\\server\share\src\shop\checkout.py": {"contexts": {
                "1": [r"tests\test_checkout.py::test_checkout|run"]
            }},
            r"C:\src\shop\checkout.py": {"contexts": {
                "1": [r"tests\test_checkout.py::test_checkout|run"]
            }},
            r".\..\src\shop\checkout.py": {"contexts": {
                "1": [r"tests\test_checkout.py::test_checkout|run"]
            }},
        })
        evidence = import_coverage(self.path, self.comparison, self.tests)
        self.assertEqual(evidence, Evidence(BASE, {SRC: (TEST,)}))
        self.assertEqual(trace_evidence(evidence, self.comparison, (SRC, SECOND), self.tests),
                         {TEST: (SRC,)})

    def test_regular_files_only_and_head_source_may_be_deleted(self):
        left = self.comparison.before
        remaining = Snapshot(HEAD, {TEST: REGULAR, OTHER: SYMLINK, NEW: REGULAR})
        same_base = Comparison(left, remaining, {})
        evidence = Evidence(BASE, {SRC: (TEST, OTHER, DELETED, NEW), "src/no.py": (TEST,)})
        traces = trace_evidence(evidence, same_base, (SRC, "src/no.py"), (TEST, OTHER, NEW))
        self.assertEqual(traces, {TEST: (SRC,)})

    def test_no_coverage_contexts_reports_how_to_generate_them(self):
        self.report({}, {"version": "7.8.0", "show_contexts": False})
        with self.assertRaisesRegex(EvidenceError, "coverage json --show-contexts"):
            import_coverage(self.path, self.comparison, self.tests)

    def test_missing_pytest_contexts_reports_how_to_collect_them(self):
        self.report({SRC: {"contexts": {"3": ["", "base-run", f"{NEW}::test_unknown|run"]}}})
        with self.assertRaisesRegex(EvidenceError, "--cov-context=test"):
            import_coverage(self.path, self.comparison, self.tests)

    def test_malformed_contexts_fail_instead_of_silently_dropping_matches(self):
        for annotation in ({}, {"contexts": []}, {"contexts": {"1": [[]]}}):
            with self.subTest(annotation=annotation):
                self.report({SRC: annotation})
                with self.assertRaisesRegex(EvidenceError, "contexts"):
                    import_coverage(self.path, self.comparison, self.tests)

    def test_base_mismatch_is_rejected(self):
        with self.assertRaisesRegex(EvidenceError, "does not match comparison base"):
            trace_evidence(Evidence(HEAD, {}), self.comparison, (), ())

    def test_import_requires_a_resolved_git_commit(self):
        demo = Comparison(Snapshot("demo-base", {}), self.comparison.after, {})
        with self.assertRaisesRegex(EvidenceError, "Git baseline commit"):
            import_coverage(self.path, demo, self.tests)

    def test_roundtrip_preserves_base_and_observations_deterministically(self):
        self.report({SECOND: {"contexts": {"10": [f"{OTHER}::test|run", f"{TEST}::another|run"]}},
                     SRC: {"contexts": {"1": [f"{TEST}::test|run"]}}})
        evidence = import_coverage(self.path, self.comparison, self.tests)
        raw = render_evidence(evidence)
        self.path.write_text(raw, encoding="utf-8")
        self.assertEqual(read_evidence(self.path), evidence)
        self.assertEqual(raw, render_evidence(read_evidence(self.path)))
        self.assertEqual(json.loads(raw)["schema_version"], 1)

    def test_sha256_baselines_and_unknown_local_paths_can_round_trip(self):
        artifact = Evidence("a" * 64, {"src/old_价.py": ("checks/something_价.py",)})
        self.path.write_text(render_evidence(artifact), encoding="utf-8")
        self.assertEqual(read_evidence(self.path), artifact)
        self.assertEqual(artifact.files, read_evidence(self.path).files)

    def test_artifact_validation_rejects_malformed_schema_revision_and_paths(self):
        valid = {"schema_version": 1, "base": BASE, "files": {SRC: [TEST]}}
        cases = (
            (valid | {"schema_version": True}, "schema version"),
            (valid | {"schema_version": 2}, "schema version"),
            (valid | {"base": "HEAD"}, "full lowercase Git commit"),
            (valid | {"files": []}, "files object"),
            (valid | {"files": {"../src/shop/rates.py": [TEST]}}, "repository-relative"),
            (valid | {"files": {SRC: ["/some/path.py"]}}, "repository-relative"),
            (valid | {"files": {SRC: ["./tests/test_rates.py"]}}, "repository-relative"),
            (valid | {"files": {SRC: [r"tests\test_rates.py"]}}, "repository-relative"),
            (valid | {"files": {SRC: []}}, "repository-relative"),
        )
        for artifact, error in cases:
            with self.subTest(artifact=artifact):
                self.path.write_text(json.dumps(artifact), encoding="utf-8")
                with self.assertRaisesRegex(EvidenceError, error):
                    read_evidence(self.path)

    def test_bad_json_encoding_duplicate_keys_and_wrong_shape_are_readable_errors(self):
        for raw in (b'{', b'\xff', b'{"base":1,"base":2}', b'{"invalid": NaN}'):
            with self.subTest(raw=raw[:40]):
                self.path.write_bytes(raw)
                with self.assertRaisesRegex(EvidenceError, "valid UTF-8 JSON"):
                    read_evidence(self.path)
        self.path.write_bytes(b'[' * 3000 + b']' * 3000)
        with self.assertRaisesRegex(EvidenceError, "valid UTF-8 JSON|one JSON object"):
            read_evidence(self.path)

    def test_input_sizes_are_bounded(self):
        self.path.write_bytes(b"x" * 1024)
        with (patch("testtrail.evidence.MAX_EVIDENCE_BYTES", 32),
              self.assertRaisesRegex(EvidenceError, "size limit")):
            read_evidence(self.path)
        with (patch("testtrail.evidence.MAX_COVERAGE_BYTES", 32),
              self.assertRaisesRegex(EvidenceError, "size limit")):
            import_coverage(self.path, self.comparison, self.tests)

    def test_missing_and_nonregular_inputs_are_rejected(self):
        with self.assertRaisesRegex(EvidenceError, "cannot read evidence artifact"):
            read_evidence(self.path)
        with self.assertRaisesRegex(EvidenceError, "regular file|cannot read"):
            read_evidence(self.folder)
        if hasattr(os, "mkfifo"):
            os.mkfifo(self.path)
            with self.assertRaisesRegex(EvidenceError, "regular file"):
                read_evidence(self.path)

    def test_distinct_observations_are_bounded(self):
        self.report({SRC: {"contexts": {"1": [f"{TEST}::test|run", f"{OTHER}::test|run"]}}})
        with (patch("testtrail.evidence.MAX_OBSERVATIONS", 1),
              self.assertRaisesRegex(EvidenceError, "observation limit")):
            import_coverage(self.path, self.comparison, self.tests)
        self.path.write_text(render_evidence(Evidence(BASE, {SRC: (TEST, OTHER)})),
                             encoding="utf-8")
        with (patch("testtrail.evidence.MAX_OBSERVATIONS", 1),
              self.assertRaisesRegex(EvidenceError, "observation limit")):
            read_evidence(self.path)

    def test_merge_is_deterministic_and_idempotent(self):
        priced = "src/shop/rates_价.py"
        custom = "tests/fixture cases/test_shipping.py"
        first = Evidence(BASE, {priced: (custom, TEST, TEST), SRC: (TEST,)})
        second = Evidence(BASE, {SECOND: (OTHER,), priced: (OTHER, custom)})
        expected = Evidence(BASE, {
            SECOND: (OTHER,), SRC: (TEST,), priced: (custom, OTHER, TEST),
        })
        merged = merge_evidence(shard for shard in (first, second, first))
        self.assertEqual(merged, expected)
        self.assertEqual(list(merged.files), sorted(expected.files))
        self.assertEqual(merge_evidence([second, first]), merged)
        self.assertEqual(merge_evidence([merged, merged]), merged)
        self.path.write_text(render_evidence(merged), encoding="utf-8")
        self.assertEqual(read_evidence(self.path), merged)

    def test_merge_rejects_empty_input_and_baseline_mismatch(self):
        with self.assertRaisesRegex(EvidenceError, "at least one evidence artifact"):
            merge_evidence(iter(()))
        with self.assertRaisesRegex(EvidenceError, f"{HEAD} does not match merge baseline {BASE}"):
            merge_evidence([Evidence(BASE, {SRC: (TEST,)}), Evidence(HEAD, {})])

    def test_merge_caps_number_of_shards_and_distinct_links(self):
        first = Evidence(BASE, {SRC: (TEST, TEST)})
        second = Evidence(BASE, {SECOND: (TEST,)})
        with patch("testtrail.evidence.MAX_EVIDENCE_SHARDS", 2):
            self.assertEqual(merge_evidence([first, first]), Evidence(BASE, {SRC: (TEST,)}))
            with self.assertRaisesRegex(EvidenceError, "more than 2 evidence artifacts"):
                merge_evidence([first, first, first])
        with patch("testtrail.evidence.MAX_OBSERVATIONS", 1):
            self.assertEqual(merge_evidence([first, first]), Evidence(BASE, {SRC: (TEST,)}))
            with self.assertRaisesRegex(EvidenceError, "observation limit"):
                merge_evidence([first, second])

    def test_merge_enforces_the_exact_encoded_size_limit(self):
        accented = 'src/shop/"café".py'
        first = Evidence(BASE, {accented: (TEST,), SRC: (TEST,)})
        second = Evidence(BASE, {accented: (OTHER,), SECOND: (OTHER,)})
        merged = merge_evidence([first, second])
        size = len(render_evidence(merged).encode("utf-8"))
        with patch("testtrail.evidence.MAX_EVIDENCE_BYTES", size):
            self.assertEqual(merge_evidence([first, second]), merged)
        with patch("testtrail.evidence.MAX_EVIDENCE_BYTES", size - 1):
            render_evidence(first)
            render_evidence(second)
            with self.assertRaisesRegex(EvidenceError, "merged evidence exceeds the artifact size limit"):
                merge_evidence([second, first])
