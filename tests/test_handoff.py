import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from qedup.cli import main
from qedup.core import Project, save_json
from qedup.handoff import render


class HandoffTests(unittest.TestCase):
    def test_failure_survives_large_successful_batch(self):
        rows = [{"id": f"ok_{i}", "status": "checked"} for i in range(28)]
        rows.append({"id": "bad", "status": "failed", "reason": "incorrect units"})
        text = render(
            {
                "started_ns": 123,
                "status": "failed",
                "mode": "incremental",
                "units": [
                    {
                        "unit": "timer",
                        "properties": rows,
                        "stages": [
                            {"stage": "extract", "action": "reuse"},
                            {"stage": "lean-Proof", "action": "run"},
                        ],
                    }
                ],
            }
        )
        self.assertIn("failed  timer#bad", text)
        self.assertIn("incorrect units", text)
        self.assertIn("1 stages run, 1 reused", text)
        self.assertIn("--run 123", text)
        self.assertNotIn("ok_27", text)

    def test_gate_preserves_review_before_execution(self):
        text = render(
            {
                "status": "incomplete",
                "coverage": {
                    "approval": "required",
                    "review_groups": {
                        "reviewed_lean": [
                            {
                                "subject": "Approved.lean",
                                "diff_preview": ["- old", "+ new"],
                                "unit_properties_to_review": ["timer"],
                            }
                        ]
                    },
                },
                "units": [],
                "next": "example --accept-coverage TOKEN",
            }
        )
        self.assertIn("- old, + new", text)
        self.assertIn("not run", text)
        self.assertIn("0 stages run, 0 reused", text)
        self.assertNotIn("--accept-coverage", text)

    def test_readback_is_historical_and_never_substitutes_another_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            subprocess.run(["git", "init", "-q", directory], check=True)
            project = Project(root)
            record = {
                "started_ns": 321,
                "status": "failed",
                "units": [
                    {
                        "unit": "u",
                        "properties": [
                            {
                                "id": "property",
                                "status": "failed",
                                "reason": "real diagnostic",
                            },
                            {"id": "sibling", "status": "checked"},
                        ],
                    }
                ],
            }
            save_json(project.cache / "last-verification.json", record)

            def query(*argv):
                output = io.StringIO()
                with (
                    contextlib.redirect_stdout(output),
                    patch("qedup.cli.verify_pr", side_effect=AssertionError),
                ):
                    rc = main(["report", "--project", str(root), "--json", *argv])
                return rc, json.loads(output.getvalue())

            rc, report = query("--run", "321")
            self.assertEqual(rc, 0)
            self.assertTrue(report["historical"])
            self.assertEqual(report["receipt"], record)
            rc, report = query("--run", "321", "--property", "u#property")
            self.assertEqual(rc, 0)
            self.assertEqual(
                [p["id"] for p in report["unit"]["properties"]], ["property"]
            )
            self.assertEqual(report["receipt"]["status"], "failed")
            self.assertEqual(query("--run", "321", "--property", "u#unknown")[0], 1)
            save_json(
                project.cache / "last-verification.json",
                {"started_ns": 322, "status": "started"},
            )
            self.assertEqual(query("--run", "321")[0], 1)
            self.assertEqual(query("--run", "322")[1]["receipt"]["status"], "started")
