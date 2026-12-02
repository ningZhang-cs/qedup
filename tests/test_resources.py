import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from qedup.core import Problem, Project, digest
from qedup.resources import budget, gate, run_units, shared_stage, storage, store_root


class Resources(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.a = self.tmp / "a"
        self.b = self.tmp / "b"
        self.a.mkdir()
        self.git("init", "-q")
        self.git(
            "-c",
            "user.name=qedup",
            "-c",
            "user.email=x@example.invalid",
            "commit",
            "--allow-empty",
            "-qm",
            "baseline",
        )
        self.git("worktree", "add", "--detach", "-q", str(self.b))
        self.p = Project(self.a)
        self.q = Project(self.b)
        self.env = patch.dict(
            os.environ, {"QEDUP_SHARED_CACHE": "1", "QEDUP_ENVIRONMENT_ID": "fixture"}
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def git(self, *args):
        subprocess.run(
            ["git", "-C", str(self.a), *args], capture_output=True, check=True
        )

    def test_diamond_and_budgets(self):
        graph = {"d": ["b", "c"], "c": ["a"], "b": ["a"], "a": []}
        barrier = threading.Barrier(2)
        calls = []

        def run(u, deps):
            calls.append(u)
            if u in {"b", "c"}:
                barrier.wait(timeout=10)
            return (u, [d[0] for d in deps])

        with patch("qedup.resources.host_capacity", return_value=(8, 6000)):
            out, limits = run_units(
                graph,
                ["d", "b"],
                run,
                jobs=2,
                workers=8,
                memory_mib=5000,
                unit_mib=2200,
                project=self.p,
            )
            self.assertEqual(limits["workers"], 2)
            self.assertEqual(sorted(calls), list("abcd"))
            self.assertEqual(out["d"][1], ["a", "b", "c"])
            with self.assertRaisesRegex(Problem, "one unit reserves"):
                budget(2, 1, 100, 2200)

    def test_shared_once_and_no_writable_alias(self):
        barrier = threading.Barrier(2)
        calls = []

        def run(folder):
            calls.append(1)
            (folder / "data").write_text("immutable")
            return {"value": 7}

        def worker(p):
            barrier.wait(timeout=10)
            return shared_stage(p, digest("abc"), p.cache / "stage", run)

        with ThreadPoolExecutor(2) as pool:
            a, b = pool.map(worker, [self.p, self.q])
        self.assertEqual(len(calls), 1)
        self.assertEqual(sorted([a[1], b[1]]), [False, True])
        self.assertEqual(store_root(self.p), store_root(self.q))
        (self.q.cache / "stage/data").write_text("workspace altered")
        self.assertEqual((self.p.cache / "stage/data").read_text(), "immutable")
        shared_stage(self.q, digest("abc"), self.q.cache / "next", run)
        self.assertEqual((self.q.cache / "next/data").read_text(), "immutable")
        self.assertEqual(len(calls), 1)
        object_dir = store_root(self.p) / "objects" / digest("abc")
        (object_dir / "data/data").write_text("corrupt")
        shared_stage(self.p, digest("abc"), self.p.cache / "next", run)
        self.assertEqual(len(calls), 2)

    def test_gc_protects_active_output_and_pinned_baseline(self):
        data = self.p.cache / "cargo"
        data.mkdir(parents=True)
        (data / "marker").write_bytes(bytes(4096))
        base = store_root(self.p) / "baselines" / "test"
        base.parent.mkdir(parents=True)
        base.write_bytes(bytes(256))
        with gate(self.p.cache / "check.lock"):
            locked = storage(self.q, target_bytes=0, apply=True)
            self.assertTrue((data / "marker").exists())
            self.assertTrue(any("active" in r["reason"] for r in locked["retained"]))
        with gate(self.p.cache / "outputs.lock", exclusive=False):
            self.assertFalse(storage(self.q, target_bytes=0)["selected"])
        dry = storage(self.q, target_bytes=0)
        self.assertEqual(dry["selected"][0]["bytes"], 4096)
        self.assertTrue(data.exists())
        gc = storage(self.q, target_bytes=0, apply=True)
        self.assertFalse(data.exists())
        self.assertTrue(base.exists())
        self.assertFalse(gc["target_met"])
        self.assertEqual(gc["remaining_bytes"], 256)

    def test_killed_producer_retries_original_key_and_gc_skips_inflight(self):
        script = """from pathlib import Path
import os,sys,time
from qedup.core import digest, Project
from qedup.resources import shared_stage
p=Project(Path(sys.argv[1]))
def killed(folder):
    (folder/'partial').write_bytes(bytes(1024))
    print('started', flush=True)
    time.sleep(30)
shared_stage(p,digest('k'),p.cache/'stage',killed)
"""
        p = subprocess.Popen(
            [sys.executable, "-c", script, str(self.a)],
            env=os.environ | {"PYTHONPATH": str(Path(__file__).resolve().parents[1])},
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            self.assertEqual(p.stdout.readline().strip(), "started")
            active = storage(self.q, target_bytes=0, apply=True)
            self.assertTrue(any("active" in r["reason"] for r in active["retained"]))
        finally:
            p.kill()
            p.wait(timeout=10)
            p.stdout.close()

        def restart(folder):
            self.assertFalse((folder / "partial").exists())
            (folder / "done").touch()
            return {"ok": True}

        result, hit, _ = shared_stage(
            self.q, digest("k"), self.q.cache / "fixed", restart
        )
        self.assertTrue(result["ok"])
        self.assertFalse(hit)
        self.assertTrue((self.q.cache / "fixed/done").is_file())

    def test_native_child_retains_original_locks_if_driver_dies(self):
        ready, release = self.tmp / "ready", self.tmp / "release"
        child = """import sys,time
from pathlib import Path
Path(sys.argv[1]).touch()
deadline=time.monotonic()+15
while not Path(sys.argv[2]).exists() and time.monotonic()<deadline:
    time.sleep(0.01)
"""
        driver = """from pathlib import Path
import sys
from qedup.backend import Job
from qedup.core import Project, digest, lock
from qedup.resources import run_units, shared_stage
p=Project(Path(sys.argv[1]))
def unit(name,deps):
    job=Job(p,'store',False)
    def build(folder):
        (folder/'partial').write_text('running')
        job.command([sys.executable,'-c',*sys.argv[2:]], folder, folder/'native.log')
        return {}
    return shared_stage(p,digest('child'),job.folder/'out',build)
with lock(p.cache/'check.lock'):
    run_units({'u':[]},['u'],unit,project=p,unit_mib=1)
"""
        proc = subprocess.Popen(
            [
                sys.executable,
                "-c",
                driver,
                str(self.a),
                child,
                str(ready),
                str(release),
            ],
            env=os.environ | {"PYTHONPATH": str(Path(__file__).resolve().parents[1])},
        )
        try:
            deadline = time.monotonic() + 10
            while (
                not ready.exists()
                and proc.poll() is None
                and time.monotonic() < deadline
            ):
                time.sleep(0.01)
            self.assertTrue(
                ready.exists(), "driver failed before its native subprocess started"
            )
            proc.kill()
            proc.wait(timeout=5)
            with gate(self.p.cache / "check.lock", block=False) as acquired:
                self.assertFalse(acquired)
            during = storage(self.q, target_bytes=0, apply=True)
            self.assertTrue(any("active" in r["reason"] for r in during["retained"]))
        finally:
            release.touch()
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
        # Blocking acquisition only completes when the surviving child exits.
        with gate(self.p.cache / "check.lock"):
            self.assertFalse(
                (store_root(self.p) / "objects" / digest("child")).exists()
            )

    def test_failed_prerequisite_blocks_consumers(self):
        seen = []

        def run(name, _):
            seen.append(name)
            if name == "a":
                raise Problem("expected failure")

        with (
            patch("qedup.resources.host_capacity", return_value=(4, 5000)),
            self.assertRaisesRegex(Problem, "expected failure"),
        ):
            run_units({"b": ["a"], "a": []}, ["b"], run)
        self.assertEqual(seen, ["a"])
