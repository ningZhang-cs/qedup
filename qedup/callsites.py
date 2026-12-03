"""Resolve registered Aeneas declarations to concrete Charon call instructions."""

import json

from .core import Problem, inside


def matching_record(translated, record):
    index = record["def_id"]
    if type(index) != int or not 0 <= index < len(translated["fun_decls"]):
        raise Problem("invalid Charon definition id")
    definition = translated["fun_decls"][index]
    meta = definition["item_meta"]
    loc = meta["span"]["Untagged"]["data"]
    file = translated["files"][loc["file_id"]]
    source = record["source"]
    if (
        file["id"] != loc["file_id"]
        or source["file"] != file["name"].get("Local")
        or source["begin_line"] != loc["beg"]["line"]
        or source["end_line"] != loc["end"]["line"]
        or record["is_local"] != meta["is_local"]
        or record["is_opaque"] != (meta["opacity"] != "Transparent")
        or record["rust_name"].rsplit("::", 1)[-1]
        != meta["name"][-1].get("Ident", [None])[0]
    ):
        raise Problem("translation identity disagrees with captured function")
    return definition, file


def registered_edges(folder, manifest, project_root):
    try:
        return _registered_edges(folder, manifest, project_root)
    except (KeyError, TypeError, IndexError, AttributeError, ValueError) as exc:
        raise Problem(f"malformed registered call view: {exc}") from exc


def _registered_edges(folder, manifest, project_root):
    edges = {}
    for view in manifest.get("call_views", []):
        ir_name, registry_name = view["llbc"], view["translation"]
        files = manifest["files"]
        if ir_name not in files or registry_name not in files:
            raise Problem("call view lacks registered original artifacts")
        ir = json.loads(inside(folder, ir_name).read_bytes())
        reg = json.loads(inside(folder, registry_name).read_bytes())
        if (
            ir["has_errors"] is not False
            or ir["translated"]["crate_name"] != reg["crate"]
        ):
            raise Problem("call view LLBC/translation mismatch")
        entries = reg["functions"]
        ids = {row["def_id"]: row for row in entries}
        if len(ids) != len(entries):
            raise Problem("ambiguous translation declarations")
        for caller in view["callers"]:
            namespace = view.get("external_namespace", "")
            if namespace and not caller.startswith(namespace + "."):
                raise Problem("external namespace differs from caller namespace")
            rows = [r for r in entries if r["lean_name"] == caller]
            if len(rows) != 1 or caller in edges:
                raise Problem("ambiguous registered call site")
            (row,) = rows
            fn, file = matching_record(ir["translated"], row)
            meta = fn["item_meta"]
            if not (
                row["is_local"]
                and not row["is_opaque"]
                and meta["is_local"]
                and meta["opacity"] == "Transparent"
            ):
                raise Problem("call site requires a transparent local body")
            source = row["source"]["file"]
            registered = manifest["prebuilt"][
                row["lean_file"].removesuffix(".lean").replace("/", ".")
            ]
            if (
                source != file["name"].get("Local")
                or inside(project_root, source).read_bytes()
                != file["contents"].encode("utf-8")
                or files.get(view["sources"] + "/" + row["lean_file"])
                != registered["source_sha256"]
            ):
                raise Problem(
                    "call site source or generated module differs from captured definition"
                )
            calls = []
            external = set()
            todo = [fn["body"]["Structured"]["body"]]
            while todo:
                node = todo.pop()
                if isinstance(node, list):
                    todo.extend(node)
                elif isinstance(node, dict):
                    kind = node.get("kind")
                    if isinstance(kind, dict) and "Call" in kind:
                        ptr = kind["Call"]["call"]["func"]
                        fid = (
                            ptr.get("Regular", {}).get("kind", {}).get("Fun")
                            if isinstance(ptr, dict)
                            else None
                        )
                        if type(fid) != int or fid not in ids:
                            calls.append("<indirect>")
                        else:
                            target = ids[fid]
                            matching_record(ir["translated"], target)
                            name = target["lean_name"]
                            if target["is_opaque"] and not target["is_local"]:
                                if namespace:
                                    name = namespace + "." + name
                                external.add(name)
                            calls.append(name)
                    todo.extend(node.values())
            edges[caller] = {
                "source": source,
                "calls": calls,
                "opaque_external": sorted(external),
                "llbc": files[ir_name],
                "translation": files[registry_name],
            }
    return edges
