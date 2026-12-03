"""Adapter for a project's reviewed extraction pipeline and compiled Lean library."""

import json
import re
import sys
from pathlib import Path

from .callsites import registered_edges
from .core import Problem, inside, sha


def registered(
    job, pkg, provider, inputs, roots, boundaries, common, tool_ids, rust_key, env
):
    from .backend import inspect_ir

    project = job.project
    script = inside(project.root, provider)
    if script.suffix != ".py" or not script.is_file():
        raise Problem("registered provider must be a project Python script")
    if not isinstance(inputs, list) or not all(isinstance(x, str) for x in inputs):
        raise Problem("provider_inputs must be a list of project files")
    declared = {n: sha(inside(project.root, n)) for n in [provider, *inputs]}

    def execute(folder):
        job.command(
            [
                sys.executable,
                str(script),
                "--workspace",
                str(project.root),
                "--output",
                str(folder),
            ],
            project.root,
            folder / "provider.log",
            env,
        )
        manifest = json.loads((folder / "provider.json").read_bytes())
        files = manifest["files"]
        if (
            not {
                "Generated.llbc",
                "Generated.lean",
                "bindings.json",
                "translation.json",
            }
            <= files.keys()
        ):
            raise Problem("provider is missing required original outputs")
        for name, expected in files.items():
            if sha(inside(folder, name)) != expected:
                raise Problem("provider output digest mismatch: " + name)
        bindings = json.loads((folder / "bindings.json").read_bytes())
        translated = json.loads((folder / "translation.json").read_bytes())
        if set(bindings) != set(roots):
            raise Problem("registered provider must bind exactly the requested roots")
        prebuilt = manifest["prebuilt"]
        for root, definition in bindings.items():
            rows = [
                r
                for r in translated["functions"]
                if r["rust_name"] == root
                and r["lean_name"] == definition
                and r["is_local"]
                and not r["is_opaque"]
            ]
            if len(rows) != 1:
                raise Problem("translation manifest does not bind root: " + root)
            module = rows[0]["lean_file"].removesuffix(".lean").replace("/", ".")
            if (
                module not in prebuilt
                or files.get(rows[0]["lean_file"]) != prebuilt[module]["source_sha256"]
            ):
                raise Problem("missing exact translated source for " + root)
        ir = inspect_ir(project, pkg, folder / "Generated.llbc", roots, boundaries)
        return {
            "ir": ir,
            "call_views": registered_edges(folder, manifest, project.root),
            "bindings": bindings,
            "prebuilt": prebuilt,
            "generated_sha256": sha(folder / "Generated.lean"),
        }

    folder, data = job.stage(
        "registered-extract",
        {
            "profile inputs": declared,
            "runtime": common,
            "tools": tool_ids,
            "Rust inputs": rust_key,
            "roots": roots,
            "boundaries": boundaries,
        },
        execute,
    )
    # Validate external sources and selected compiled objects even on receipt reuse.
    for module, record in data["prebuilt"].items():
        if not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", module):
            raise Problem("invalid prebuilt module name")
        if (
            project.hash_file(inside(project.root, record["source"]))
            != record["source_sha256"]
        ):
            raise Problem("registered module source changed: " + module)
        if (
            not Path(record["olean"]).is_absolute()
            or project.hash_file(Path(record["olean"])) != record["olean_sha256"]
        ):
            raise Problem("registered module object changed: " + module)
    return folder, data["ir"], data
