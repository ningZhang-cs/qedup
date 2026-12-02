"""Delivery semantics independently of the heavyweight native toolchain."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from qedup.backend import Job
from qedup.core import Problem, Project
from qedup.resources import store_root
from qedup.verification import verify_pr


class VerifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve() / "project"
        shutil.copytree(
            Path(__file__).resolve().parents[1] / "examples/store", self.root
        )
        for args in (
            ("init", "-q"),
            ("config", "user.name", "test"),
            ("config", "user.email", "test@example.invalid"),
            ("add", "."),
            ("commit", "-qm", "base"),
        ):
            self.git(*args)
        self.config = self.root / "proofs/store/journal/unit.toml"
        self.calls = []
        self.inject = None
        self.env = patch.dict(os.environ, QEDUP_ENVIRONMENT_ID="fixture-A")
        self.env.start()
        self.addCleanup(self.env.stop)
        executor = patch("qedup.backend.check_many", side_effect=self.execute)
        self.runner = executor.start()
        self.addCleanup(executor.stop)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root)

    def execute(self, project, uids, jobs, *, full, workers, memory_mib):
        self.calls.append((set(uids), full))
        result = []
        for uid in uids:
            job = Job(
                project, uid, bool(os.getenv("QEDUP_ENVIRONMENT_ID")) and not full
            )

            def run(folder):
                (folder / "output").write_text("checked")
                return {"test": True}

            job.stage(
                "test",
                [
                    uid,
                    project.hashes(project.files()),
                    os.getenv("QEDUP_ENVIRONMENT_ID"),
                ],
                run,
            )
            result.append({"unit": uid, "status": "checked", "stages": job.stages})
        if self.inject:
            self.inject()
        return {"units": result, "status": "checked"}

    def run_gate(self, base="HEAD", **kwargs):
        return verify_pr(Project(self.root), base, **kwargs)

    def test_cold_pin_warm_switch_and_full(self):
        cold = self.run_gate()
        self.assertEqual(
            (cold["status"], cold["baseline"]["status"]), ("passed", "absent")
        )
        self.assertEqual(cold["units"][0]["stages"][0]["action"], "run")
        warm = self.run_gate()
        self.assertTrue(warm["baseline"]["environment_matches"])
        self.assertEqual(warm["units"][0]["stages"][0]["action"], "reuse")
        with patch.dict(os.environ, QEDUP_ENVIRONMENT_ID="fixture-B"):
            other = self.run_gate()
            self.assertFalse(other["baseline"]["environment_matches"])
            self.assertEqual(other["units"][0]["stages"][0]["action"], "run")
        self.assertEqual(
            self.run_gate(full=True)["units"][0]["stages"][0]["action"], "run"
        )

    def test_removed_final_coverage_cannot_pass_even_with_confirmation(self):
        self.run_gate()
        shutil.rmtree(self.root / "proofs")
        report = self.run_gate()
        self.assertEqual(report["status"], "incomplete")
        self.assertTrue(report["coverage"]["removed"])
        self.assertEqual(
            self.run_gate(accept_coverage=report["coverage"]["token"])["status"],
            "incomplete",
        )
        self.assertEqual(len(self.calls), 1)

    def test_missing_history_compares_old_config_and_acknowledges_exact_loss(self):
        self.config.write_text(self.config.read_text().split("[[test]]")[0])
        gated = self.run_gate()
        self.assertEqual(gated["status"], "incomplete")
        token = gated["coverage"]["token"]
        self.assertTrue(
            any(
                "old_request_keeps_connection" in x
                for x in gated["coverage"]["removed"]
            )
        )
        allowed = self.run_gate(accept_coverage=token)
        self.assertEqual(allowed["status"], "passed")
        self.assertTrue(allowed["candidate"]["dirty"])
        self.assertNotIn("pinned", allowed)
        with self.assertRaisesRegex(Problem, "does not match"):
            self.run_gate(accept_coverage="0" * 64)

    def test_pin_guard_for_index_untracked_and_generated_files(self):
        self.git("add", ".")
        (self.root / "temporary.rs").write_text("untracked")
        self.assertEqual(self.run_gate(pin=True)["status"], "incomplete")
        self.git("add", "temporary.rs")
        self.assertEqual(self.run_gate(pin=True)["status"], "incomplete")
        self.git("commit", "-qm", "candidate")
        self.assertEqual(
            self.run_gate(base="HEAD~", pin=True)["pinned"]["commit"],
            self.git("rev-parse", "HEAD").decode().strip(),
        )

    def test_restore_archived_evidence_after_clean_and_detect_corruption(self):
        first = self.run_gate()
        p = Project(self.root)
        shutil.rmtree(p.cache)
        replay = self.run_gate()
        action = replay["units"][0]["stages"][0]
        self.assertEqual(action["source_baseline"], first["pinned"]["manifest"])
        store = store_root(p) / "baselines"
        ref = json.loads(
            (store / "manifests" / (first["pinned"]["manifest"] + ".json")).read_text()
        )
        uid = "store::journal"
        bad = ref["stages"][uid]["test"]["receipt"]
        (store / "objects" / bad[:2] / bad).write_text("broken")
        shutil.rmtree(p.cache)
        fixed = self.run_gate()
        self.assertEqual(fixed["baseline"]["status"], "unverifiable")
        self.assertEqual(fixed["units"][0]["stages"][0]["action"], "run")
        self.assertEqual(self.run_gate()["baseline"]["status"], "verified")

    def test_changing_inputs_during_run_cannot_pin(self):
        self.inject = lambda: (self.root / "interleaved.txt").write_text("moving")
        with self.assertRaisesRegex(Problem, "changed during"):
            self.run_gate()
        self.assertFalse((store_root(Project(self.root)) / "baselines/refs").exists())

    def test_candidate_policy_cannot_approve_itself(self):
        original = self.config.read_text()
        self.config.write_text(original.split("[[test]]")[0])
        policy = self.root / "qedup.toml"
        base_config = policy.read_text()
        changed = self.run_gate()
        receipt = changed["coverage"]["policy_token"]
        policy.write_text(base_config + f'\n[coverage]\napprovals=["{receipt}"]\n')
        self.assertEqual(self.run_gate()["coverage"]["approval"], "required")
        self.config.write_text(original)
        self.git("add", "qedup.toml")
        self.git("commit", "-qm", "preapprove one exact coverage inventory delta")
        self.config.write_text(original.split("[[test]]")[0])
        self.assertEqual(self.run_gate()["coverage"]["approval"], "base-policy")

    def test_flagged_or_filtered_checkout_cannot_be_pinned(self):
        self.git("update-index", "--assume-unchanged", "src/lib.rs")
        (self.root / "src/lib.rs").write_text("changed outside Git status")
        untrusted = self.run_gate(pin=True)
        self.assertEqual(untrusted["status"], "incomplete")
        self.assertTrue(untrusted["candidate"]["git_visibility_limited"])

    def test_restore_original_bytes_during_check(self):
        file = self.root / "src/lib.rs"

        def mutate():
            original = file.read_bytes()
            file.write_bytes(b"changed")
            file.write_bytes(original)

        self.inject = mutate
        with self.assertRaisesRegex(Problem, "changed during"):
            self.run_gate()
        self.assertFalse((store_root(Project(self.root)) / "baselines/refs").exists())

    def test_explicit_manifest_is_bound_to_requested_commit(self):
        first = self.run_gate()
        manifest = first["pinned"]["manifest"]
        self.assertEqual(self.run_gate(baseline_manifest=manifest)["status"], "passed")
        self.git("commit", "--allow-empty", "-qm", "another commit with identical tree")
        missing = self.run_gate(baseline_manifest=manifest)
        self.assertEqual(missing["status"], "incomplete")
        self.assertIn("identity", missing["baseline"]["reason"])
        self.assertNotIn("pinned", missing)

    def test_last_result_preserves_failure_and_changed_definition_diagnostics(self):
        from qedup.verification import last_verification

        self.run_gate()
        spec = self.root / "proofs/store/journal/Spec.lean"
        spec.write_text(spec.read_text() + "\n-- changed statement input\n")
        self.runner.side_effect = Problem("native failure")
        rejection = self.run_gate()
        last = last_verification(Project(self.root))
        self.assertEqual(last["status"], "failed")
        self.assertEqual(last["coverage"], rejection["coverage"])
        self.assertIn(
            "proofs/store/journal/Spec.lean",
            last["coverage"]["definition_inputs_changed"],
        )
        self.assertNotIn("pinned", last)

    def test_budget_does_not_count_as_failed_assertion(self):
        from qedup.resources import BudgetUnavailable

        self.runner.side_effect = BudgetUnavailable("one unit needs more memory")
        result = self.run_gate()
        self.assertEqual(result["status"], "incomplete")
        self.assertIn("one unit needs more memory", result["gaps"])
        self.assertNotIn("pinned", result)

    def test_configuration_is_read_after_check_lock(self):
        stale = Project(self.root)
        cfg = self.root / "qedup.toml"
        cfg.write_text(cfg.read_text() + '\nproof_root = "empty"\n')
        result = verify_pr(stale, "HEAD")
        self.assertEqual(result["status"], "incomplete")
        self.assertFalse(result["scope"])
        self.assertFalse(self.calls)

    def test_failed_check_reports_failure_without_pin(self):
        self.runner.side_effect = Problem("native case failed")
        rejection = self.run_gate()
        self.assertEqual(rejection["status"], "failed")
        self.assertIn("native case", rejection["error"])
        self.assertNotIn("pinned", rejection)
