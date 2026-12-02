"""Measure CLI execution and repo storage in disposable Git worktrees with the real toolchain."""

import concurrent.futures
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def main():
    # This standalone fixture compares identical build inputs. Git recreates
    # standard permissions according to umask, while copytree preserves modes.
    os.umask(0o077)
    repo = Path(__file__).resolve().parents[1]
    env = os.environ | {
        "PYTHONPATH": str(repo),
        "QEDUP_SHARED_CACHE": "1",
        "QEDUP_ENVIRONMENT_ID": "controlled-worktree-fixture",
    }
    with tempfile.TemporaryDirectory(prefix="qedup-worktrees-") as tmp:
        tmp = Path(tmp).resolve()
        primary = tmp / "a"
        shutil.copytree(repo / "examples/store", primary)
        for source in primary.rglob("*"):
            if source.is_file():
                source.chmod(0o700 if source.stat().st_mode & 0o111 else 0o600)

        config = primary / "qedup.toml"
        config.write_text(config.read_text() + '\nportable_lean_pages = ["Spec"]\n')

        def git(*args):
            subprocess.run(
                ["git", "-C", str(primary), *args], check=True, capture_output=True
            )

        git("init", "-q")
        git("add", ".")
        git(
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "fixture",
        )
        secondary = tmp / "b"
        git("worktree", "add", "-q", "--detach", str(secondary))

        def call(root, command, expected=0):
            with tempfile.TemporaryFile() as out:
                start = time.monotonic()
                with subprocess.Popen(
                    [sys.executable, "-m", "qedup", *command, "--json"],
                    cwd=root,
                    stdout=out,
                    env=env,
                ) as proc:
                    _, status, usage = os.wait4(proc.pid, 0)
                    proc.returncode = os.waitstatus_to_exitcode(status)
                out.seek(0)
                result = json.load(out)
                if proc.returncode != expected:
                    raise RuntimeError(result)
                rss = usage.ru_maxrss / (1024**2 if sys.platform == "darwin" else 1024)
                return result, round(time.monotonic() - start, 3), round(rss, 1)

        def report(label, root, *, full=False):
            args = ["verify", "--base", "HEAD"]
            if full:
                args.append("--full")
            result, wall, rss = call(root, args)
            stages = {
                s["stage"]: {
                    "action": s["action"],
                    "reason": s["reason"],
                    "key": s["key"],
                }
                for u in result["units"]
                for s in u["stages"]
            }
            print(
                json.dumps(
                    {
                        "label": label,
                        "seconds": wall,
                        "max_process_rss_mib": rss,
                        "stages": stages,
                        "budget": result["execution"].get("budget"),
                    }
                ),
                flush=True,
            )
            return stages

        def size(label):
            result, _, _ = call(primary, ["cache", "stats"])
            print(
                json.dumps(
                    {
                        "label": label,
                        "logical_bytes": result["logical_bytes"],
                        "bytes_by_kind": result["bytes_by_kind"],
                    }
                ),
                flush=True,
            )

        size("start")
        cold = report("cold", primary)
        size("after-cold")
        same = report("same", primary)
        assert all(s["action"] == "run" for s in cold.values())
        assert all(s["action"] == "reuse" for s in same.values())
        second = report("second-worktree", secondary)
        assert second["lean-Spec"]["key"] == cold["lean-Spec"]["key"], second
        assert second["lean-Spec"]["action"] == "reuse", second
        # Charon and Aeneas may emit checkout-dependent text. Sharing Generated
        # requires equality of the complete action key and source bytes.
        expected = (
            "reuse"
            if second["lean-Generated"]["key"] == cold["lean-Generated"]["key"]
            else "run"
        )
        assert second["lean-Generated"]["action"] == expected, second
        size("after-second")
        # Both workers receive identical new IR, unseen by the baseline.
        for root in (primary, secondary):
            spec = root / "proofs/store/journal/Spec.lean"
            spec.write_text(spec.read_text() + "\n-- identical uncommitted revision\n")
            p = root / "src/journal.rs"
            p.write_text(
                p.read_text().replace("!is_old", "if is_old { false } else { true }")
            )
        start = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            futures = [
                pool.submit(report, label, root)
                for label, root in (
                    ("concurrent-A", primary),
                    ("concurrent-B", secondary),
                )
            ]
            pair = [f.result() for f in futures]
        print(
            json.dumps(
                {
                    "label": "both-concurrent",
                    "seconds": round(time.monotonic() - start, 3),
                }
            ),
            flush=True,
        )
        assert sorted(r["lean-Spec"]["action"] for r in pair) == ["reuse", "run"], pair
        size("after-concurrent")
        complete = report("candidate-full", secondary, full=True)
        assert all(s["action"] == "run" for s in complete.values())

        # Remove disposable outputs while retaining evidence for the original commit.
        # A target of zero intentionally cannot discard the pinned baseline.
        target = 0
        dry, _, _ = call(primary, ["cache", "gc", "--target-mib", "0"], expected=2)
        gc, _, _ = call(
            primary, ["cache", "gc", "--target-mib", "0", "--apply"], expected=2
        )
        assert gc["retained"] and not gc["target_met"]
        print(
            json.dumps(
                {
                    "label": "gc",
                    "target_mib": target,
                    "before_bytes": dry["logical_bytes"],
                    "remaining_bytes": gc["remaining_bytes"],
                    "selected": len(gc["selected"]),
                }
            ),
            flush=True,
        )
        git("restore", "src/journal.rs", "proofs/store/journal/Spec.lean")
        restored = report("pinned-origin-after-gc", primary)
        assert all(s["action"] == "reuse" for s in restored.values()), restored


if __name__ == "__main__":
    main()
