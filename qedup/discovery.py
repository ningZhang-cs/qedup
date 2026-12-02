"""Discover the modules compiled for this variant using rustdoc's JSON tree."""

import json
import os
from collections import Counter
from pathlib import Path

from .core import Problem, capture, check_id, digest, inside, lock, tool
from .resources import gate


def rust_env(project):
    env = os.environ.copy()
    if os.environ.get("QEDUP_RUSTC") or project.cfg.get("tools", {}).get("rustc"):
        env["RUSTC"] = tool(project.cfg, "rustc")
    if version := project.cfg.get("rust_toolchain"):
        env["RUSTUP_TOOLCHAIN"] = version
    env["CARGO_TARGET_DIR"] = str(project.cache / "cargo")
    return env


def packages(project):
    cargo = tool(project.cfg, "cargo")
    meta = json.loads(
        capture(
            [cargo, "metadata", "--no-deps", "--offline", "--format-version", "1"],
            project.root,
            rust_env(project),
        )
    )
    return [p for p in meta["packages"] if p["id"] in meta["workspace_members"]]


def library(package):
    targets = [
        t for t in package["targets"] if "lib" in t["kind"] or "rlib" in t["kind"]
    ]
    if len(targets) != 1:
        raise Problem(f"{package['name']}: v0.1 requires one Rust library target")
    return targets[0]


def compiled_modules(project, package, collision=False):
    lib = library(package)
    env = rust_env(project)
    target_dir = (
        project.cache
        / "doc"
        / digest([package["name"] if collision else "shared", project.variant()])[:16]
    )
    env["CARGO_TARGET_DIR"] = str(target_dir)
    env.setdefault("CARGO_BUILD_JOBS", "1")
    argv = [
        tool(project.cfg, "cargo"),
        "rustdoc",
        "-p",
        package["name"],
        "--lib",
        *project.cargo_flags(),
        "--",
        "-Z",
        "unstable-options",
        "--output-format",
        "json",
        "--document-private-items",
    ]
    with (
        gate(project.cache / "outputs.lock", exclusive=False),
        lock(target_dir / "qedup.lock"),
    ):
        capture(argv, project.root, env)
        out = (
            target_dir
            / project.variant()["target"]
            / "doc"
            / (lib["name"].replace("-", "_") + ".json")
        )
        doc = json.loads(out.read_bytes())
    root_span = doc["index"][str(doc["root"])].get("span") or {}
    reported = Path(root_span.get("filename", lib["src_path"]))
    libpath = Path(lib["src_path"]).resolve()
    if reported.is_absolute():
        base = Path(package["manifest_path"]).parent
    elif libpath.parts[-len(reported.parts) :] == reported.parts:
        base = libpath.parents[len(reported.parts) - 1]
    else:
        raise Problem(f"unmapped rustdoc source for {package['name']}: {reported}")
    rows = {}

    def walk(item_id, path):
        item = doc["index"][str(item_id)]
        span = item.get("span") or {}
        source = base / span.get("filename", lib["src_path"])
        source = inside(project.root, source).relative_to(project.root).as_posix()
        roots = []
        for child_id in item["inner"]["module"]["items"]:
            child = doc["index"].get(str(child_id), {})
            name = child.get("name")
            if not name:
                continue
            if "module" in child.get("inner", {}):
                walk(child_id, [*path, name])
            if "function" in child.get("inner", {}):
                roots.append("::".join([lib["name"].replace("-", "_"), *path, name]))
        uid = "::".join([package["name"], *path])
        rows[uid] = {
            "unit": uid,
            "variant": project.variant(),
            "source": source,
            "roots": sorted(roots),
        }

    walk(doc["root"], [])
    return rows


def discover(project, selected=None):
    result, gaps = {}, []
    pkgs = packages(project)
    lib_names = Counter(
        t["name"]
        for p in pkgs
        for t in p["targets"]
        if "lib" in t["kind"] or "rlib" in t["kind"]
    )
    if selected:
        pkgs = [p for p in pkgs if p["name"] == selected.split("::")[0]]
        if not pkgs:
            raise Problem("package not found: " + selected)
    for pkg in pkgs:
        try:
            result.update(
                compiled_modules(project, pkg, lib_names[library(pkg)["name"]] > 1)
            )
        except Problem as e:
            if selected:
                raise
            gaps.append(str(e))
    return result, gaps


def scaffold(project, uid, dry):
    rows, _ = discover(project, check_id(uid))
    if uid not in rows:
        raise Problem(f"module not compiled in this variant: {uid}")
    row = rows[uid]
    module = project.lean_name(uid)
    roots = row["roots"]
    root = roots[0] if len(roots) == 1 else ""
    files = {
        "Spec.lean": f"namespace {module}\n-- Define a user-observable predicate here.\nend {module}\n",
        "Refines.lean": f"import {module}.Generated\nimport {module}.Spec\n\n-- Prove a theorem relating the extracted root to your predicate.\n",
        "unit.toml": (
            f"[extract]\nroots = {json.dumps([root] if root else [])}\n"
            "\n[proof]\n# Set theorem and spec to fully qualified Lean declarations.\n"
        ),
    }
    folder = project.unitdir(uid)
    plans = {}
    for name, content in files.items():
        path = inside(folder, name)
        if path.exists():
            plans[name] = "preserve"
        elif dry:
            plans[name] = "create"
        else:
            folder.mkdir(parents=True, exist_ok=True)
            try:
                with path.open("x") as f:
                    f.write(content)
                plans[name] = "created"
            except FileExistsError:
                plans[name] = "preserve"
    return dict(
        **row,
        directory=str(folder.relative_to(project.root)),
        lean_module=module,
        files=plans,
        status="scaffold",
        gaps=["write specification and refinement theorem"],
    )
