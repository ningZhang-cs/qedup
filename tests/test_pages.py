import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from qedup.backend import Job, check_many
from qedup.core import Problem, Project
from qedup.pages import local_modules


class PageChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        (self.root / "src").mkdir()

    def test_source_changed_and_restored_never_publishes(self):
        src = self.root / "src/lib.rs"
        src.write_bytes(b"initial")
        project = Project(self.root)

        def briefly_change(graph, goals, run, **kwargs):
            job = Job(project, "store", False)

            def success(folder):
                (folder / "answer").write_text("saw intermediate code")
                return {}

            changed = src.with_suffix(".changed")
            changed.write_bytes(b"other")
            src.rename(src.with_suffix(".old"))
            os.replace(changed, src)
            job.stage("test-0", {}, success)
            os.replace(src.with_suffix(".old"), src)
            return {}, {}

        with (
            patch("qedup.backend.packages", return_value=[]),
            patch("qedup.backend.tool", return_value="/bin/true"),
            patch("qedup.backend.capture", return_value=b"toolchain"),
            patch("qedup.resources.run_units", briefly_change),
            self.assertRaisesRegex(Problem, "inputs changed"),
        ):
            check_many(project, [])
        self.assertFalse(list(project.cache.rglob("receipt.json")))
        self.assertEqual(src.read_bytes(), b"initial")

    def test_declared_workspace_import_required(self):
        path = self.root / "src/Contracts.lean"
        path.write_text("def contract := true")
        project = Project(self.root)
        project.lean_sources = {"src/Contracts.lean"}
        imports = {"Page": ["Contracts"]}
        with self.assertRaisesRegex(Problem, "outside lean_source_roots"):
            local_modules(project, imports, {})
        project.cfg["lean_source_roots"] = ["src"]
        self.assertEqual(local_modules(project, imports, {}), {"Contracts": path})
        project.lean_sources.clear()
        with self.assertRaisesRegex(Problem, "visible Git input"):
            local_modules(project, imports, {})
