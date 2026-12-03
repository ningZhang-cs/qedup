import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from qedup.bounds import record_check
from qedup.cli import display, main
from qedup.core import Project, save_json


class BoundsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.proj = Project(self.root)
        self.unit = "store::journal"
        self.module = self.proj.lean_name(self.unit)
        self.folder = self.proj.unitdir(self.unit)
        self.folder.mkdir(parents=True)
        (self.root / "src").mkdir()
        (self.root / "src/journal.rs").write_text("pub fn save() {}")
        (self.folder / "unit.toml").write_text(f"""
[[property]]
id = "lost_reply"
page = "LostReply"
statement = "{self.module}.lostReplyStatement"
theorem = "{self.module}.lost_reply"
roots = ["store::journal::save"]
contracts = ["{self.module}.commitContract"]
[[property.sites]]
id = "commit"
source = "src/journal.rs"
premise = "original transaction"
""")

    def cli(self, *arguments):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = main(["bounds", *arguments, "--project", str(self.root)])
        return rc, out.getvalue()

    def test_missing_binding_is_visible_without_running_tools(self):
        rc, raw = self.cli(self.unit, "--json")
        self.assertEqual(rc, 0, raw)
        result = json.loads(raw)
        row = result["units"][0]["properties"][0]
        self.assertEqual(row["status"], "declared")
        self.assertEqual(row["sites"][0]["status"], "missing_evidence")
        self.assertEqual(row["contracts"], [self.module + ".commitContract"])
        self.assertIsNone(result["historical_verification"])
        rc, human = self.cli()
        self.assertEqual(rc, 0)
        self.assertIn("original transaction", human)
        self.assertIn("missing_evidence", human)

    def test_old_check_is_never_promoted_to_current_proof(self):
        save_json(
            self.proj.cache / "last-verification.json",
            {
                "status": "passed",
                "candidate": {"head": "earlier", "workspace": "old-contents"},
                "units": [
                    {
                        "unit": self.unit,
                        "status": "checked",
                        "properties": [
                            {
                                "id": "lost_reply",
                                "status": "checked",
                                "statement_type": "∀ tx, original tx → safe tx",
                            }
                        ],
                    }
                ],
            },
        )
        rc, raw = self.cli(self.unit, "--json")
        self.assertEqual(rc, 0)
        result = json.loads(raw)
        self.assertEqual(result["units"][0]["properties"][0]["status"], "declared")
        history = result["historical_verification"]
        self.assertTrue(history["historical"])
        self.assertEqual(history["candidate"]["workspace"], "old-contents")
        self.assertEqual(history["units"][0]["properties"][0]["status"], "checked")
        rc, human = self.cli()
        self.assertIn("Historical verification", human)
        self.assertIn("old-contents", human)
        self.assertIn("∀ tx", human)

    def test_last_unit_check_has_its_own_evidence_identity(self):
        record_check(
            self.proj,
            self.unit,
            "failed",
            result={
                "provenance": {"head": "original", "workspace_inputs": "first-attempt"},
                "units": [
                    {
                        "unit": self.unit,
                        "status": "failed",
                        "properties": [
                            {
                                "id": "lost_reply",
                                "status": "failed",
                                "reason": "unapproved extra premise",
                            },
                        ],
                    }
                ],
            },
        )
        rc, raw = self.cli(self.unit, "--json")
        self.assertEqual(rc, 0, raw)
        hist = json.loads(raw)["historical_check"]
        self.assertTrue(hist["historical"])
        self.assertEqual(hist["candidate"]["workspace"], "first-attempt")
        self.assertEqual(hist["units"][0]["properties"][0]["status"], "failed")
        self.assertIsNone(json.loads(raw)["historical_verification"])
        rc, human = self.cli(self.unit)
        self.assertIn("Historical unit check", human)
        self.assertIn("unapproved extra premise", human)

    def test_current_failure_and_sibling_result_remain_visible(self):
        unit = {
            "unit": self.unit,
            "status": "failed",
            "properties": [
                {"id": "keeps_data", "status": "checked", "statement_type": "∀ x, P x"},
                {
                    "id": "lost_reply",
                    "status": "failed",
                    "reason": "added premise not approved",
                },
            ],
            "stages": [],
        }
        for command in ("check", "verify"):
            text = display(
                {
                    "command": command,
                    "mode": "incremental",
                    "status": "failed",
                    "units": [unit],
                },
                details=True,
            )
            self.assertIn("keeps_data  checked", text)
            self.assertIn("lost_reply  failed", text)
            self.assertIn("∀ x, P x", text)
            self.assertIn("added premise not approved", text)

    def test_unknown_selected_unit_is_an_error(self):
        rc, raw = self.cli("store::unknown", "--json")
        self.assertEqual(rc, 1)
        self.assertIn("unknown", json.loads(raw)["error"])
