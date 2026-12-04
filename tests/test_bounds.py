import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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

    def test_contract_reverse_lookup_and_index_do_not_grant_evidence(self):
        caller = "probe:store/1/journal/save()"
        callee = "probe:db/1/Transaction#commit()"
        with (self.folder / "unit.toml").open("a") as config:
            config.write(
                f'probe = {{ caller = "{caller}", callee = "{callee}", line = 1 }}\n'
            )
        consumer = self.proj.unitdir("store::api")
        consumer.mkdir()
        (consumer / "unit.toml").write_text(f"""
[[property]]
id = "public_reply"
page = "Reply"
statement = "{self.module}.replyStatement"
theorem = "{self.module}.reply"
roots = ["store::public_reply"]
uses = ["{self.unit}#lost_reply"]
""")
        subprocess.run(["git", "add", "."], cwd=self.root, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.test",
                "commit",
                "-qm",
                "baseline",
            ],
            cwd=self.root,
            check=True,
        )
        head = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        index = self.root / "index.json"
        data = {
            "schema": "probe-rust/extract",
            "schema-version": "3.0",
            "tool": {"name": "probe-rust"},
            "source": {"commit": head},
            "data": {
                callee: {"code-path": "", "language": "rust"},
                caller: {
                    "language": "rust",
                    "code-path": "src/journal.rs",
                    "dependencies": [callee],
                    "dependencies-with-locations": [
                        {"code-name": callee, "line": 1},
                        {"code-name": callee, "line": 2},
                    ],
                },
            },
        }
        save_json(index, data)
        contract = self.module + ".commitContract"
        before = self.root / "before.json"
        after = self.root / "after.json"
        scenarios = {
            "lost_reply": {
                "description": "Commit applied but returned an error",
                "allowed": True,
            },
            "unknown": {"description": "Removed observation", "allowed": True},
        }
        save_json(before, {"contract": contract, "scenarios": scenarios})
        after_scenarios = {"lost_reply": {**scenarios["lost_reply"], "allowed": False}}
        save_json(after, {"contract": contract, "scenarios": after_scenarios})
        args = [
            self.unit,
            "--json",
            "--contract",
            contract,
            "--call-index",
            str(index),
            "--callee",
            callee,
            "--cases",
            str(before),
            str(after),
        ]
        rc, raw = self.cli(*args)
        self.assertEqual(rc, 0, raw)
        result = json.loads(raw)["contract"]
        self.assertEqual(
            [(r["property"], r["relation"]) for r in result["dependents"]],
            [
                ("store::api#public_reply", "transitive"),
                (self.unit + "#lost_reply", "direct"),
            ],
        )
        self.assertEqual(
            [(r["line"], r["status"]) for r in result["call_index"]["calls"]],
            [(1, "missing_evidence"), (2, "missing_site_binding")],
        )
        delta = result["scenario_comparison"]
        self.assertEqual(delta["newly_excluded"][0]["id"], "lost_reply")
        self.assertEqual(delta["incomparable"], ["unknown"])
        self.assertEqual(
            delta["revalidate"], ["store::api#public_reply", self.unit + "#lost_reply"]
        )

        (self.root / "src/journal.rs").write_text("pub fn save() { todo!() }")
        rc, raw = self.cli(*args)
        self.assertEqual(rc, 1)
        self.assertIn("clean Rust", raw)

        data["source"]["commit"] = "another commit"
        save_json(index, data)
        rc, raw = self.cli(*args)
        self.assertEqual(rc, 1)
        self.assertIn("does not match HEAD", raw)

    def test_runs_one_reviewed_suite_against_git_and_worktree(self):
        contract = self.module + ".commitContract"
        source = self.root / "Contract.lean"
        harness = self.root / "Harness.lean"
        suite = self.root / "cases.toml"
        old = "-- qedup:begin allows\ndef allows : Prop := True\n-- qedup:end allows\n"
        source.write_text(old)
        harness.write_text("-- qedup:contract\n")
        suite.write_text(f"""
contract = "{contract}"
source = "Contract.lean"
declaration = "allows"
harness = "Harness.lean"
lean_toolchain = "leanprover/lean4:v4.31.0"
[scenarios.receipt]
description = "A recognized receipt"
proposition = "allows"
""")
        subprocess.run(["git", "add", "."], cwd=self.root, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.test",
                "commit",
                "-qm",
                "reviewed cases",
            ],
            cwd=self.root,
            check=True,
        )
        source.write_text(old.replace("True", "False"))
        args = [
            "--contract",
            contract,
            "--scenario-suite",
            suite.name,
            "--base",
            "HEAD",
            "--json",
        ]
        with (
            mock.patch("qedup.scenario_suite.tool", return_value="lean"),
            mock.patch(
                "qedup.scenario_suite.run_lean",
                side_effect=[
                    {
                        "receipt": {
                            "description": "A recognized receipt",
                            "allowed": True,
                        }
                    },
                    {
                        "receipt": {
                            "description": "A recognized receipt",
                            "allowed": False,
                        }
                    },
                ],
            ) as lean,
        ):
            rc, raw = self.cli(*args)
        self.assertEqual(rc, 0, raw)
        old_program, new_program = (call.args[2] for call in lean.call_args_list)
        self.assertEqual(
            old_program.replace(b"Prop := True", b"Prop := False"), new_program
        )
        self.assertIn(b'#reduce ("QEDUP_SCENARIO 0", decide (allows))', old_program)
        self.assertEqual(lean.call_args_list[0].args[0], lean.call_args_list[1].args[0])
        comparison = json.loads(raw)["contract"]["scenario_comparison"]
        self.assertEqual(comparison["newly_excluded"][0]["id"], "receipt")
        self.assertEqual(comparison["revalidate"], [self.unit + "#lost_reply"])

        suite.write_text(suite.read_text().replace('"allows"', '"True"', 1))
        rc, raw = self.cli(*args)
        self.assertEqual(rc, 1)
        self.assertIn("scenario suite input changed since baseline", raw)
