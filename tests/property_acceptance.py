"""Reproduce multi-property kernel checks with the configured real toolchain."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "candidate"
        shutil.copytree(REPO / "examples/properties", root)
        env = dict(
            os.environ,
            PYTHONPATH=str(REPO),
            QEDUP_ENVIRONMENT_ID="controlled-property-example",
        )

        def git(*args):
            subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

        def verify(label, rc, *args):
            run = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "qedup",
                    "verify",
                    "--base",
                    "HEAD",
                    "--json",
                    *args,
                ],
                cwd=root,
                env=env,
                capture_output=True,
                check=False,
                text=True,
            )
            assert run.stdout, run.stderr
            result = json.loads(run.stdout)
            assert run.returncode == rc, (label, result, run.stderr)
            rows = {
                p["id"]: p for u in result["units"] for p in u.get("properties", [])
            }
            print(
                label,
                result["status"],
                {k: v["status"] for k, v in rows.items()},
                [
                    s["stage"]
                    for u in result["units"]
                    for s in u["stages"]
                    if s["action"] == "run"
                ],
                flush=True,
            )
            return result, rows

        git("init", "-q")
        git("add", ".")
        git(
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "example",
        )
        _, rows = verify("baseline", 0)
        assert (
            len(rows) == 4 and rows["public_replay"]["sites"][0]["status"] == "checked"
        )
        assert rows["keeps_old"]["scope"][0]["binders"] == []
        assert (
            rows["public_replay"]["scope"][0]["declaration"]
            == rows["public_replay"]["statement"]
        )
        p = root / "proofs/store/journal/Old.lean"
        original = p.read_text()
        p.write_text(
            original.replace("Old_ok :", "Old_ok (unreviewed : False) :").replace(
                "  rfl", "  exact False.elim unreviewed"
            )
        )
        _, rows = verify("new premise", 1)
        assert (
            rows["keeps_old"]["status"] == "failed"
            and rows["revokes_current"]["status"] == "checked"
        )
        assert rows["public_replay"]["status"] == "blocked"
        p.write_text(original)
        p = root / "proofs/store/journal/Approved.lean"
        original = p.read_text()
        p.write_text(original + "\n-- updated contract revision\n")
        gate, _ = verify("contract review", 2)
        _, rows = verify(
            "approved contract revision",
            0,
            "--accept-coverage",
            gate["coverage"]["token"],
        )
        assert all(x["status"] == "checked" for x in rows.values())
        p.write_text(original)
        # Both source, direct call and provider ID match, but the approved
        # obligation below asks for a different proposition.
        caller = root / "proofs/store"
        cfg = caller / "unit.toml"
        old_cfg = cfg.read_text()
        approved = caller / "Approved.lean"
        old_approved = approved.read_text()
        module = old_cfg.split('theorem = "', 1)[1].split(".")[0]
        approved.write_text(
            old_approved
            + f"\nnamespace {module}\ndef WrongSite : Prop := False\nend {module}\n"
        )
        cfg.write_text(
            old_cfg.replace(
                f'obligation = "{module}.PublicReplay"',
                f'obligation = "{module}.WrongSite"',
            )
        )
        review, _ = verify("replacement site obligation needs review", 2)
        _, rows = verify(
            "approved demand with wrong evidence",
            1,
            "--accept-coverage",
            review["coverage"]["token"],
        )
        assert rows["public_replay"]["status"] == "failed"
        assert "site evidence has wrong type" in rows["public_replay"]["reason"]
        approved.write_text(old_approved)
        cfg.write_text(old_cfg)
        # Same observable behavior, missing actual caller to callee edge.
        p = root / "src/lib.rs"
        p.write_text(p.read_text().replace("journal::should_revoke(old)", "!old"))
        _, rows = verify("caller no longer delegates", 2)
        site = rows["public_replay"]["sites"][0]
        assert (
            site["status"] == "unproved"
            and rows["public_replay"]["status"] == "blocked"
        )
        assert rows["wired_replay"]["status"] == "checked"
        git("restore", "--", "src/lib.rs")
        journal = root / "proofs/store/journal"
        approved = journal / "Approved.lean"
        text = (
            approved.read_text()
            .replace(
                "def RevokesCurrent : Prop := ",
                "/-- Reviewed example with a conditional right conjunct. -/\n"
                "def RevokesCurrent : Prop := True ∧ (∀ request : Bool, request = false → ",
            )
            .replace(
                "false = Aeneas.Std.Result.ok true",
                "request = Aeneas.Std.Result.ok true)",
            )
        )
        approved.write_text(text)
        proof = journal / "Current.lean"
        proof.write_text(
            proof.read_text().replace(
                "  rfl", "  exact ⟨trivial, fun _ h => by subst_vars; rfl⟩"
            )
        )
        gate, _ = verify("review scoped proposition", 2)
        assert gate["coverage"]["new_assumptions"] == []
        assert gate["coverage"]["review_groups"]["reviewed_lean"][0]["diff_preview"]
        _, rows = verify(
            "audited input and premise",
            0,
            "--accept-coverage",
            gate["coverage"]["token"],
        )
        (scope,) = rows["revokes_current"]["scope"]
        assert "conditional right conjunct" in scope["doc"]
        assert [(b["role"], b["path"]) for b in scope["binders"]] == [
            ("input", "statement.right"),
            ("premise", "statement.right"),
        ]
        assert scope["binders"][0]["type"] == "Bool"
        assert "false" in scope["binders"][1]["type"]


if __name__ == "__main__":
    main()
