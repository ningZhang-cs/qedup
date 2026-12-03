"""Changing the meaning of a reviewed statement is a PR coverage change."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from qedup.core import Project
from qedup.verification import (
    _approval,
    _base_inventory,
    _coverage_delta,
    _inventory,
    verify_pr,
)


class ApprovedInventoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.git("init", "-q")
        self.git("config", "user.name", "qedup test")
        self.git("config", "user.email", "test@example.invalid")
        self.unit = self.root / "proofs" / "store"
        self.unit.mkdir(parents=True)
        (self.root / "Cargo.toml").write_text(
            '[package]\nname="store"\nversion="0.1.0"\n'
        )
        (self.root / "src").mkdir()
        (self.root / "src/lib.rs").write_text("pub fn commit() {}\n")
        (self.root / "qedup.toml").write_text('lean_source_roots = ["lib"]\n')
        (self.unit / "unit.toml").write_text(
            '[[property]]\nid="unknown"\nstatement="Expected"\ntheorem="Sound"\n'
            'roots=["store::commit"]\npage="Unknown"\ncontracts=["Storage.Atomic"]\n'
        )
        (self.unit / "Approved.lean").write_text("import Shared.Contract\n")
        (self.unit / "Unknown.lean").write_text("-- proof implementation\n")
        shared = self.root / "lib" / "Shared"
        shared.mkdir(parents=True)
        (shared / "Contract.lean").write_text("import Shared.Effects\n")
        self.effects = shared / "Effects.lean"
        self.effects.write_text("def allowed := True\n")
        self.git("add", ".")
        self.git("commit", "-qm", "reviewed contract")

        # Keep routine unit tests independent of external compilers. The real
        # --deps-json implementation is also used by the toolchain acceptance.
        def imports(compiler, pages, cwd):
            return {
                name: [
                    line.split()[1]
                    for line in path.read_text().splitlines()
                    if line.startswith("import ")
                ]
                for name, path in pages.items()
            }

        scan = patch("qedup.pages.import_graph", side_effect=imports)
        scan.start()
        self.addCleanup(scan.stop)
        tools = patch.dict(os.environ, QEDUP_LEAN="git")
        tools.start()
        self.addCleanup(tools.stop)
        self.p = Project(self.root)
        self.base = self.git("rev-parse", "HEAD").decode().strip()
        self.policy, self.old = _base_inventory(self.p, self.base)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root)

    def delta(self):
        return _coverage_delta(self.old, _inventory(Project(self.root)), self.base)

    def test_transitive_source_change_requires_exact_approval(self):
        self.assertFalse(self.delta()["token"])
        self.effects.write_text("def allowed := False\n")
        delta = self.delta()
        self.assertTrue(any("Shared/Effects.lean" in line for line in delta["removed"]))
        self.assertEqual(_approval(self.p, self.policy, delta, None), "required")
        self.assertEqual(
            _approval(self.p, self.policy, delta, delta["token"]), "explicit-token"
        )

    def test_model_edit_is_reviewed_without_inventing_a_new_assumption(self):
        from qedup.review import add_statement_previews, lines

        self.effects.write_text("def allowed := False\n")
        delta = self.delta()
        self.assertEqual(delta["new_assumptions"], [])
        self.assertEqual(_approval(self.p, self.policy, delta, None), "required")
        groups = delta["review_groups"]
        add_statement_previews(groups, self.p, self.base)
        (row,) = groups["reviewed_lean"]
        self.assertEqual(row["subject"], "lib/Shared/Effects.lean")
        self.assertEqual(row["action"], "changed")
        self.assertNotEqual(row["before"], row["after"])
        self.assertIn("+def allowed := False", row["diff_preview"])
        self.assertIn("-def allowed := True", "\n".join(lines(groups)))

    def test_build_and_site_additions_keep_the_original_policy_guard(self):
        old = {"u": ["u | property | old", "u | approved-source | pack.json aa"]}
        new = {
            "u": [
                "u | property | new",
                "u | approved-source | pack.json bb",
                "u | property-contracts | new DB.Result",
            ]
        }
        delta = _coverage_delta(old, new, self.base, ["src/caller.rs"])
        self.assertEqual(
            delta["new_assumptions"], ["u | property-contracts | new DB.Result"]
        )
        self.assertEqual(len(delta["review_required_additions"]), 3)
        self.assertEqual(
            set(delta["review_groups"]),
            {"coverage", "build_inputs", "declared_contracts", "rust_source_files"},
        )
        self.assertEqual(_approval(self.p, self.policy, delta, None), "required")

    def test_new_property_in_existing_unit_needs_review(self):
        config = self.unit / "unit.toml"
        config.write_text(
            config.read_text()
            + """
[[property]]
id = "new"
statement = "DifferentPublicStatement"
theorem = "NewProof"
roots = ["store::commit"]
page = "New"
"""
        )
        delta = self.delta()
        self.assertTrue(
            any(
                "DifferentPublicStatement" in s
                for s in delta["review_required_additions"]
            )
        )
        self.assertEqual(_approval(self.p, self.policy, delta, None), "required")

    def test_only_reviewed_sources_need_permission(self):
        (self.unit / "Unknown.lean").write_text("-- changed proof only\n")
        (self.root / "src/lib.rs").write_text("pub fn commit() { panic!() }\n")
        self.assertFalse(self.delta()["token"])
        (self.unit / "Approved.lean").write_text("def Expected := True\n")
        self.assertIn("Approved.lean", "\n".join(self.delta()["removed"]))

    def test_new_assumptions_and_dependencies_are_reviewed(self):
        config = self.unit / "unit.toml"
        config.write_text(
            config.read_text() + 'uses=["consumer#previous"]\n'
            '[[property.sites]]\nid="tx"\nsource="src/lib.rs"\npremise="Live transaction"\n'
        )
        delta = self.delta()
        self.assertTrue(
            any("property-uses" in s for s in delta["review_required_additions"])
        )
        self.assertTrue(
            any("Live transaction" in s for s in delta["review_required_additions"])
        )
        self.assertEqual(_approval(self.p, self.policy, delta, None), "required")

    def test_extractor_and_reviewed_inputs_need_exact_approval(self):
        config = self.unit / "unit.toml"
        config.write_text(
            '[extract]\nprovider="export.py"\nprovider_inputs=["export_schema.json"]\n'
            + config.read_text()
        )
        script = self.root / "export.py"
        rules = self.root / "export_schema.json"
        script.write_text("# v1 extraction adapter\n")
        rules.write_text("{}")
        self.assertTrue(
            any(
                "extraction provider export.py" in row
                for row in self.delta()["review_required_additions"]
            )
        )
        self.git("add", ".")
        self.git("commit", "-qm", "accept original extraction")
        self.base = self.git("rev-parse", "HEAD").decode().strip()
        self.policy, self.old = _base_inventory(self.p, self.base)
        self.assertIsNone(self.delta()["token"])
        script.write_text("# changed extractor\n")
        token = self.delta()["token"]
        self.assertTrue(token)
        rules.write_text('{"different":true}')
        delta = self.delta()
        self.assertNotEqual(token, delta["token"])
        self.assertTrue(any("export_schema.json" in row for row in delta["removed"]))
        self.assertEqual(_approval(self.p, self.policy, delta, None), "required")
        self.assertEqual(
            _approval(self.p, self.policy, delta, delta["token"]), "explicit-token"
        )

    def test_project_tool_wrapper_changes_require_review(self):
        wrapper = self.root / "my-lake"
        wrapper.write_text('#! /bin/sh\nexec lake "$@"')
        cfg = self.root / "qedup.toml"
        cfg.write_text(cfg.read_text() + '\n[tools]\nlake = "./my-lake"\n')
        self.git("add", ".")
        self.git("commit", "-qm", "reviewed Lake launcher")
        self.base = self.git("rev-parse", "HEAD").decode().strip()
        self.p = Project(self.root)
        self.policy, self.old = _base_inventory(self.p, self.base)
        self.assertIsNone(self.delta()["token"])
        wrapper.write_text("#! /bin/sh\nexit 0")
        self.assertTrue(
            any("my-lake" in s for s in self.delta()["review_required_additions"])
        )

    def test_failed_sibling_result_is_not_covered_by_incomplete(self):
        # Isolate the PR gate result from page elaboration.
        result = {
            "status": "failed",
            "units": [
                {
                    "unit": "store",
                    "status": "failed",
                    "stages": [],
                    "properties": [{"id": "unknown", "status": "failed"}],
                }
            ],
        }
        with patch("qedup.backend.check_many", return_value=result):
            actual = verify_pr(self.p, "HEAD")
        self.assertEqual(actual["status"], "failed")
        self.assertEqual(actual["units"][0]["properties"][0]["status"], "failed")
        self.assertNotIn("pinned", actual)


if __name__ == "__main__":
    unittest.main()
