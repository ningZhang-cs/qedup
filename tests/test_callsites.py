import unittest
from copy import deepcopy

from qedup.callsites import matching_record
from qedup.core import Problem


class TranslationIdentity(unittest.TestCase):
    def setUp(self):
        self.record = {
            "def_id": 0,
            "is_opaque": False,
            "is_local": True,
            "rust_name": "pkg::method",
            "source": {"file": "src/lib.rs", "begin_line": 3, "end_line": 4},
        }
        self.ir = {
            "files": [{"id": 0, "name": {"Local": "src/lib.rs"}}],
            "fun_decls": [
                {
                    "item_meta": {
                        "is_local": True,
                        "opacity": "Transparent",
                        "name": [{"Ident": ["method", 0]}],
                        "span": {
                            "Untagged": {
                                "data": {
                                    "file_id": 0,
                                    "beg": {"line": 3},
                                    "end": {"line": 4},
                                }
                            }
                        },
                    }
                }
            ],
        }

    def test_matches_producer(self):
        self.assertEqual(
            matching_record(self.ir, self.record)[0], self.ir["fun_decls"][0]
        )

    def test_different_function_or_span(self):
        for key, value in (
            ("rust_name", "pkg::other"),
            ("is_opaque", True),
            ("def_id", -1),
            ("source", dict(self.record["source"], begin_line=4)),
        ):
            with self.subTest(key=key), self.assertRaises(Problem):
                matching_record(self.ir, dict(deepcopy(self.record), **{key: value}))

    def test_calls_include_all_occurrences_and_unsupported_dispatch(self):
        import json
        import tempfile
        from pathlib import Path

        from qedup.callsites import registered_edges

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "src").mkdir()
            (root / "src/lib.rs").write_text("real source")
            self.ir["files"][0]["contents"] = "real source"
            direct = {
                "kind": {"Call": {"call": {"func": {"Regular": {"kind": {"Fun": 0}}}}}}
            }
            indirect = {"kind": {"Call": {"call": {"func": {"Move": 1}}}}}
            self.ir["fun_decls"][0]["body"] = {
                "Structured": {"body": [direct, indirect, direct]}
            }
            self.ir["crate_name"] = "test"
            self.record.update(lean_name="Test.caller", lean_file="Test/Funs.lean")
            (root / "ir").write_text(
                json.dumps({"has_errors": False, "translated": self.ir})
            )
            (root / "reg").write_text(
                json.dumps({"crate": "test", "functions": [self.record]})
            )
            manifest = {
                "files": {"ir": "i", "reg": "r", "actual/Test/Funs.lean": "a"},
                "prebuilt": {"Test.Funs": {"source_sha256": "a"}},
                "call_views": [
                    {
                        "llbc": "ir",
                        "translation": "reg",
                        "sources": "actual",
                        "callers": ["Test.caller"],
                    }
                ],
            }
            row = registered_edges(root, manifest, root)["Test.caller"]
            self.assertEqual(row["calls"], ["Test.caller", "<indirect>", "Test.caller"])
            manifest["call_views"][0]["external_namespace"] = "Other"
            with self.assertRaisesRegex(Problem, "namespace"):
                registered_edges(root, manifest, root)
            manifest["call_views"][0]["external_namespace"] = "Test"
            external = deepcopy(self.ir["fun_decls"][0])
            external["item_meta"].update(is_local=False, opacity="Opaque")
            self.ir["fun_decls"].append(external)
            target = dict(
                self.record,
                def_id=1,
                is_local=False,
                is_opaque=True,
                lean_name="db.method",
            )
            direct["kind"]["Call"]["call"]["func"]["Regular"]["kind"]["Fun"] = 1
            (root / "ir").write_text(
                json.dumps({"has_errors": False, "translated": self.ir})
            )
            (root / "reg").write_text(
                json.dumps({"crate": "test", "functions": [self.record, target]})
            )
            row = registered_edges(root, manifest, root)["Test.caller"]
            self.assertEqual(row["calls"].count("Test.db.method"), 2)
            (root / "src/lib.rs").write_text("different source")
            with self.assertRaisesRegex(Problem, "source or generated"):
                registered_edges(root, manifest, root)
