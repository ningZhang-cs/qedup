import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from qedup.backend import Job
from qedup.core import Problem, Project
from qedup.inputs import Inputs
from qedup.plan import affected, order


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


class Workspace(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        shutil.copytree(
            Path(__file__).resolve().parents[1] / "examples/store",
            self.root,
            dirs_exist_ok=True,
        )
        git(self.root, "init", "-q")
        git(self.root, "config", "user.name", "test")
        git(self.root, "config", "user.email", "test@example.invalid")
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "baseline")
        self.p = Project(self.root)

    def test_unchanged_and_callsite(self):
        self.assertEqual(affected(self.p, "HEAD")["plan"][0]["action"], "unchanged")
        (self.root / "src/lib.rs").write_text("pub mod journal;\n")
        row = affected(self.p, "HEAD")["plan"][0]
        self.assertEqual(row["action"], "check")
        self.assertIn("src/lib.rs", row["reason"])

    def test_deleted_unit(self):
        shutil.rmtree(self.root / "proofs/store/journal")
        self.assertEqual(affected(self.p, "HEAD")["plan"][0]["action"], "removed")

    def test_downstream_import(self):
        parent = self.root / "proofs/store"
        (parent / "Spec.lean").write_text(
            "import " + self.p.lean_name("store::journal") + ".Spec\n"
        )
        git(self.root, "add", ".")
        git(self.root, "commit", "-qm", "composition")
        (parent / "journal/Refines.lean").write_text("-- changed\n")
        rows = affected(self.p, "HEAD")["plan"]
        self.assertEqual([r["unit"] for r in rows], ["store::journal", "store"])
        self.assertIn("prerequisite:store::journal", rows[1]["reason"])

    def test_untracked_and_shared_input(self):
        (self.root / "fixture.txt").write_text("new")
        self.assertIn("fixture.txt", affected(self.p, "HEAD")["plan"][0]["reason"])

    def test_receipt_and_corrupt_output(self):
        job = Job(self.p, "store", True)
        calls = []

        def execute(folder):
            calls.append(1)
            (folder / "result").write_text("ok")
            return {"count": 1}

        folder, _ = job.stage("one", ["a"], execute)
        job.stage("one", ["a"], execute)
        self.assertEqual(len(calls), 1)
        (folder / "result").write_text("wrong")
        job.stage("one", ["a"], execute)
        self.assertEqual(len(calls), 2)
        (folder / "receipt.json").write_text("bad")
        job.stage("one", ["a"], execute)
        self.assertEqual(len(calls), 3)

    def test_failing_replacement_never_reused(self):
        job = Job(self.p, "store", True)

        def fail(folder):
            (folder / "partial").touch()
            raise Problem("partial")

        with self.assertRaises(Problem):
            job.stage("lean", [], fail)
        self.assertFalse((job.folder / "lean/receipt.json").exists())

    def test_shared_dependency_diamond(self):
        def pkg(name, deps):
            return {
                "name": name,
                "manifest_path": str(self.root / name / "Cargo.toml"),
                "dependencies": [{"path": str(self.root / dep)} for dep in deps],
            }

        inputs = Inputs(
            self.p,
            [
                pkg("store", []),
                pkg("api", ["store"]),
                pkg("worker", ["store"]),
                pkg("menu", []),
            ],
        )
        self.assertTrue(inputs.relevant("store/src/lib.rs", "api"))
        self.assertTrue(inputs.relevant("store/src/lib.rs", "worker"))
        self.assertFalse(inputs.relevant("store/src/lib.rs", "menu"))
        self.assertTrue(inputs.relevant("store/Cargo.toml", "menu"))
        graph = {
            "report": ["api", "worker"],
            "worker": ["store"],
            "api": ["store"],
            "store": [],
        }
        self.assertEqual(order(graph, ["report"]), ["store", "api", "worker", "report"])

    def test_root_package_configuration_is_shared(self):
        packages = [
            {
                "name": "root",
                "manifest_path": str(self.root / "Cargo.toml"),
                "dependencies": [],
            },
            {
                "name": "app",
                "manifest_path": str(self.root / "app/Cargo.toml"),
                "dependencies": [],
            },
        ]
        inputs = Inputs(self.p, packages)
        self.assertTrue(inputs.relevant(".cargo/config.toml", "app"))
        self.assertFalse(inputs.relevant("app/src/lib.rs", "root"))

    def test_reserved_proof_root(self):
        for path in (".", ".qedup/units", ".git"):
            with self.subTest(path=path):
                (self.root / "qedup.toml").write_text(f'proof_root = "{path}"')
                with self.assertRaisesRegex(Problem, "dedicated source directory"):
                    Project(self.root)

    def test_explicit_resource(self):
        self.p.cfg["extra_inputs"] = ["fixture.txt"]
        with self.assertRaises(Problem):
            self.p.extra_inputs()
        (self.root / "fixture.txt").write_text("v1")
        first = self.p.extra_inputs()
        (self.root / "fixture.txt").write_text("v2")
        self.assertNotEqual(first, self.p.extra_inputs())
        self.assertIn(
            "external-input:fixture.txt", affected(self.p, "HEAD")["plan"][0]["reason"]
        )

    def test_deferred_receipt(self):
        self.p.pending = []
        job = Job(self.p, "store", True)

        def execute(folder):
            (folder / "result").write_text("checked")
            return {}

        folder, _ = job.stage("test", [], execute)
        self.assertFalse((folder / "receipt.json").exists())
        self.assertEqual(len(self.p.pending), 1)

    def test_cycle(self):
        with self.assertRaises(Problem):
            order({"a": ["b"], "b": ["a"]}, ["a"])
