"""Exercise two independent Git/Cargo projects with real tools; see docs/backend.md."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def main():
    with tempfile.TemporaryDirectory(prefix="qedup-accept-") as tmp:
        root = Path(tmp).resolve() / "primary"
        shutil.copytree(REPO / "examples/store", root)
        env = os.environ | {
            "PYTHONPATH": str(REPO),
            "QEDUP_ENVIRONMENT_ID": "qedup-disposable-fixture",
        }

        def git(cwd, *args):
            subprocess.run(
                ["git", "-C", str(cwd), *args], check=True, capture_output=True
            )

        def init(cwd):
            git(cwd, "init", "-q")
            git(cwd, "config", "user.email", "tests@example.invalid")
            git(cwd, "config", "user.name", "qedup")
            git(cwd, "add", ".")
            git(cwd, "commit", "-qm", "fixture")

        def cli(cwd, *args, rc=0):
            run = subprocess.run(
                [sys.executable, "-m", "qedup", *args, "--json"],
                check=False,
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
            )
            assert run.returncode == rc, (args, run.stdout[-2200:], run.stderr)
            return json.loads(run.stdout)

        def check(label, expected, *, full=False):
            t = time.monotonic()
            r = cli(root, "verify", "--base", "HEAD", *(["--full"] if full else []))
            assert r["status"] == "passed", r
            stages = {x["stage"]: x["action"] for x in r["units"][0]["stages"]}
            assert stages == expected, (label, stages)
            print(label, round(time.monotonic() - t, 3), stages, flush=True)

        init(root)
        stages = (
            "test-0",
            "extract",
            "translate",
            "lean-Generated",
            "lean-Spec",
            "lean-Refines",
            "lean-Audit",
        )
        fresh = dict.fromkeys(stages, "run")
        cached = dict.fromkeys(stages, "reuse")
        check("cold", fresh)
        check("warm", cached)
        spec = root / "proofs/store/journal/Spec.lean"
        spec.write_text(spec.read_text() + "\n-- elaboration change\n")
        assert cli(root, "affected", "--base", "HEAD")["plan"][0]["stages"] == ["lean"]
        check(
            "edit-spec",
            cached | dict.fromkeys(("lean-Spec", "lean-Refines", "lean-Audit"), "run"),
        )
        refinements = spec.with_name("Refines.lean")
        refinements.write_text(refinements.read_text() + "\n-- proof-only edit\n")
        check("edit-refines", cached | {"lean-Refines": "run", "lean-Audit": "run"})
        check("same-refines-full", fresh, full=True)
        # Re-extract changed Rust but reuse the kernel result if generated code is identical.
        unrelated = root / "src/lib.rs"
        unrelated.write_text(unrelated.read_text() + "\npub struct ProtocolMarker;\n")
        replay = cli(root, "check", "store::journal")
        actions = {x["stage"]: x["action"] for x in replay["units"][0]["stages"]}
        assert actions["extract"] == "run" and all(
            actions[s] == "reuse" for s in stages if s.startswith("lean-")
        ), actions
        print("unrelated declaration", actions, flush=True)
        data = root / ".qedup"
        print(
            "disk bytes",
            sum(f.stat().st_size for f in data.rglob("*") if f.is_file()),
            "evidence bytes",
            sum(f.stat().st_size for f in (data / "units").rglob("*") if f.is_file()),
            flush=True,
        )
        # Changing a caller outside the extracted root must still affect its test.
        lib = root / "src/lib.rs"
        saved = lib.read_text()
        lib.write_text(
            saved.replace(
                "journal::should_revoke(old)", "old || journal::should_revoke(old)"
            )
        )
        assert (
            "src/lib.rs" in cli(root, "affected", "--base", "HEAD")["plan"][0]["reason"]
        )
        for flags in ([], ["--full"]):
            error = cli(root, "verify", "--base", "HEAD", *flags, rc=1)
            assert error["status"] == "failed", error
            assert "old_request_keeps_connection" in error["error"]
        lib.write_text(saved)
        # Selection of zero tests must fail even if Cargo returns zero.
        config = spec.with_name("unit.toml")
        original = config.read_text()
        config.write_text(
            original.replace("tests::old_request_keeps_connection", "tests::absent")
        )
        assert "did not run" in cli(root, "check", "store::journal", rc=1)["error"]
        config.write_text(original)
        proof = spec.with_name("Refines.lean")
        proof.write_text(proof.read_text().replace("cases old <;> rfl", "sorry"))
        for flags in ([], ["--full"]):
            error = cli(root, "verify", "--base", "HEAD", *flags, rc=1)
            assert error["status"] == "failed" and "sorry" in error["error"], error
        second = Path(tmp) / "other"
        (second / "src").mkdir(parents=True)
        (second / "Cargo.toml").write_text(
            '[package]\nname="counter"\nversion="0.1.0"\nedition="2021"\n'
        )
        (second / "qedup.toml").write_text(
            (root / "qedup.toml").read_text()
            + '\nlean_source_roots = ["proofs/shared"]\n'
        )
        (second / "src/lib.rs").write_text('#[path="impl_file.rs"] pub mod tally;\n')
        (second / "src/impl_file.rs").write_text(
            "pub fn flip(flag:bool)->bool { !flag }\n"
        )
        with (second / "Cargo.toml").open("a") as manifest:
            manifest.write('\n[workspace]\nmembers=["client"]\n')
        with (second / "qedup.toml").open("a") as config_file:
            config_file.write('package_inputs="isolated"\n')
        client = second / "client"
        (client / "src/bin").mkdir(parents=True)
        (client / "tests").mkdir()
        (client / "Cargo.toml").write_text(
            '[package]\nname="client"\nversion="0.1.0"\nedition="2021"\n[dependencies]\ncounter={path=".."}\n'
        )
        (client / "src/lib.rs").write_text(
            "pub fn production_call(b: bool) -> bool { counter::tally::flip(b) }\n"
        )
        (client / "src/bin/drive.rs").write_text(
            "fn main() {}\n#[test] fn flips_input() { assert!(client::production_call(false)); }\n"
        )
        (client / "tests/admission.rs").write_text(
            "#[test] fn keeps_false() { assert!(!client::production_call(true)); }\n"
        )
        subprocess.run(
            ["cargo", "generate-lockfile", "--offline"], cwd=second, check=True
        )
        init(second)
        rows = cli(second, "discover")["units"]
        assert any(
            r["unit"] == "counter::tally" and r["source"] == "src/impl_file.rs"
            for r in rows
        )
        unit = "counter::tally"
        preview = cli(second, "init", unit, "--dry-run")
        assert not (second / preview["directory"]).exists()
        created = cli(second, "init", unit)
        assert cli(second, "init", unit)["files"]["Refines.lean"] == "preserve"
        assert cli(second, "check", unit, rc=2)["status"] == "incomplete"
        folder = second / created["directory"]
        name = created["lean_module"]
        (folder / "unit.toml").write_text(
            (folder / "unit.toml").read_text()
            + f'theorem="{name}.ok"\nspec="{name}.wanted"\n'
            + '\n[[test]]\ntarget="client/bin:drive"\ncase="flips_input"\n'
            + '\n[[test]]\ntarget="client/test:admission"\ncase="keeps_false"\n'
        )
        shared = second / "proofs/shared"
        shared.mkdir()
        contract = shared / "SharedContract.lean"
        contract.write_text("def requiredFlip (b : Bool) := !b\n")
        (folder / "Spec.lean").write_text(
            f"import SharedContract\nnamespace {name}\ndef wanted (b : Bool) := requiredFlip b\nend {name}\n"
        )
        (folder / "Refines.lean").write_text(
            f"import {name}.Generated\nimport {name}.Spec\n"
            f"theorem {name}.ok (b : Bool) : {name}Rust.tally.flip b = Aeneas.Std.Result.ok ({name}.wanted b) := by cases b <;> rfl\n"
        )
        assert cli(second, "check", unit)["status"] == "checked"
        contract.write_text(contract.read_text() + "-- contract edit\n")
        changed = cli(second, "check", unit)["units"][0]
        actions = {s["stage"]: s["action"] for s in changed["stages"]}
        assert actions["lean-Generated"] == "reuse" and actions["lean-Spec"] == "run", (
            actions
        )
        assert actions["lean-Refines"] == actions["lean-Audit"] == "run", actions
        print("shared contract", actions, flush=True)
        git(second, "add", ".")
        git(second, "commit", "-qm", "verified cross-package caller")
        caller = client / "src/lib.rs"
        caller.write_text(caller.read_text() + "// caller-only edit\n")
        plan = cli(second, "affected", "--base", "HEAD")["plan"]
        assert any(r["unit"] == unit and r["action"] == "check" for r in plan)
        changed = cli(second, "check", unit)["units"][0]
        actions = {s["stage"]: s["action"] for s in changed["stages"]}
        assert (
            actions["extract"] == "reuse"
            and actions["test-0"] == actions["test-1"] == "run"
        ), actions
        print("cross-package caller", actions, flush=True)
        caller.write_text(caller.read_text().replace("counter::tally::flip(b)", "b"))
        for flags in ([], ["--full"]):
            error = cli(second, "verify", "--base", "HEAD", *flags, rc=1)
            assert "flips_input" in error["error"], error
        print(
            "PASS: caller regression, zero tests, placeholder, second independent project",
            flush=True,
        )


if __name__ == "__main__":
    main()
