"""Compile Lean modules against an import graph read by the actual compiler."""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from .core import Problem, capture, inside, sha, tool
from .plan import order
from .properties import audit_page

# qedup owns these namespaces. Never silently resolve one from ambient LEAN_PATH.
UNIT_MODULE = re.compile(r"^Q[0-9a-f]{16}(?:\.|$)")


def import_graph(compiler, paths, cwd):
    report = json.loads(
        capture([compiler, "--deps-json", *map(str, paths.values())], cwd)
    )["imports"]
    if len(report) != len(paths):
        raise Problem("Lean import scan returned the wrong number of modules")
    imports = {}
    for name, row in zip(paths, report, strict=True):
        if row["errors"] or row.get("result") is None:
            raise Problem(f"invalid Lean import header in {name}: {row['errors']}")
        imports[name] = sorted({item["module"] for item in row["result"]["imports"]})
    return imports


def lean_tools(project):
    configured = os.environ.get(
        "QEDUP_LAKE_PROJECT", project.cfg.get("lake_project", ".")
    )
    lake_project = (project.root / configured).resolve()
    lake = tool(project.cfg, "lake")
    lean = tool(project.cfg, "lean")
    # Resolve the compiler selected by elan using the configured Lake toolchain.
    if not os.environ.get("QEDUP_LEAN") and not project.cfg.get("tools", {}).get(
        "lean"
    ):
        prefix = capture([lean, "--print-prefix"], lake_project).decode().strip()
        lean = str(Path(prefix) / "bin/lean")
    output = capture([lake, "env", "printenv", "LEAN_PATH"], lake_project)
    entries = [
        str((lake_project / value).resolve())
        for value in os.fsdecode(output).strip().split(os.pathsep)
        if value
    ]
    return (
        lean,
        lake_project,
        entries,
        {
            "compiler": str(lean),
            "lean_version": capture([lean, "--version"], lake_project).decode().strip(),
            "lake_version": capture([lake, "--version"], lake_project).decode().strip(),
            "library_paths": entries,
        },
    )


def local_modules(project, imports, sources):
    """Resolve additional user modules via explicit workspace source roots."""
    extra = {}
    for module in sorted(
        {m for names in imports.values() for m in names} - set(sources)
    ):
        if UNIT_MODULE.match(module):
            continue
        path = Path(*module.split(".")).with_suffix(".lean")
        found = []
        for configured in project.cfg.get("lean_source_roots", []):
            root = inside(project.root, configured)
            source = inside(root, path)
            if source.is_file():
                found.append(source)
        if len(found) > 1:
            raise Problem("ambiguous workspace Lean source: " + module)
        if found:
            rel = found[0].relative_to(project.root).as_posix()
            if rel not in project.lean_sources:
                raise Problem(
                    "workspace Lean source must be a visible Git input: " + rel
                )
            extra[module] = found[0]
        elif any(
            n == path.as_posix() or n.endswith("/" + path.as_posix())
            for n in project.lean_sources
        ):
            raise Problem(
                f"workspace source for {module} is outside lean_source_roots; declare the module source root"
            )
    return extra


def check_pages(
    job,
    module,
    generated,
    handwritten,
    audit,
    proof,
    deps,
    common,
    lean_inputs,
    *,
    prop=None,
    prebuilt=None,
):
    project = job.project
    lean, lake_project, libraries, toolchain = lean_tools(project)
    prebuilt = prebuilt or {}
    for dep, record in prebuilt.items():
        rel = Path(*dep.split(".")).with_suffix(".olean")
        selected = next(
            (Path(d) / rel for d in libraries if (Path(d) / rel).is_file()), None
        )
        if selected is None or selected.resolve() != Path(record["olean"]).resolve():
            raise Problem("Lake resolves a different prebuilt object for " + dep)
    public = {
        name: info
        for dep in deps
        for name, info in dep.get("proof", {}).get("pages", {}).items()
        if name.startswith(project.lean_name(dep["unit"]) + ".")
    }
    source_paths = {module + ".Generated": generated}
    pages = (
        ["Approved", prop["page"]] if prop else ["Spec", "Refines", "Counterexamples"]
    )
    if prop and (handwritten / "Spec.lean").is_file():
        pages.insert(0, "Spec")
    for page in pages:
        path = handwritten / (page + ".lean")
        if path.is_file():
            source_paths[module + "." + page] = path
        elif page != "Counterexamples":
            raise Problem("missing required Lean page: " + str(path))

    # Build an ephemeral merged import view: Lean resolves a namespace to the
    # first directory containing it, so separate page directories cannot simply
    # be concatenated onto LEAN_PATH. Only validated prerequisite objects enter.
    with tempfile.TemporaryDirectory(dir=job.folder, prefix="imports-") as tmp:
        view = Path(tmp)
        audit_name = audit_page(prop["id"]) if prop else "Audit"
        audit_path = view / (audit_name + ".lean")
        audit_path.write_text(audit)
        source_paths[module + "." + audit_name] = audit_path
        imports = {}
        pending = source_paths.copy()
        while pending:
            incoming = import_graph(lean, pending, lake_project)
            imports.update(incoming)
            pending = local_modules(
                project, incoming, source_paths.keys() | prebuilt.keys()
            )
            source_paths.update(pending)

        def expose(name, info):
            for relative, expected in info["artifacts"].items():
                source = Path(info["directory"]) / relative
                if project.hash_file(source) != expected:
                    raise Problem(f"import artifact changed during validation: {name}")
                dest = view / relative
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.symlink_to(source)

        for name, info in public.items():
            if name not in source_paths:
                expose(name, info)
        graph = {
            m: [d for d in imported if d in imports] for m, imported in imports.items()
        }
        records = {}
        for name in order(graph, graph):
            requirements = {}
            for dep in imports[name]:
                info = records.get(dep) or public.get(dep)
                if info:
                    requirements[dep] = {
                        "stage_key": info["key"],
                        "artifacts": info["artifacts"],
                    }
                elif UNIT_MODULE.match(dep):
                    raise Problem(
                        f"{name} imports unverified module {dep}; declare its unit in requires"
                    )
            source = source_paths[name]
            content = source.read_bytes()
            source_sha = hashlib.sha256(content).hexdigest()
            relative = Path(*name.split(".")).with_suffix(".lean")
            page = name.removeprefix(module + ".")
            allowed = project.cfg.get("portable_lean_pages", [])
            if not isinstance(allowed, list) or any(
                x not in {"Spec", "Refines", "Counterexamples"} for x in allowed
            ):
                raise Problem(
                    "portable_lean_pages must name reviewed handwritten page kinds"
                )
            # Only detached pages can enter the shared store. A handwritten leaf
            # needs a reviewed purity contract since Lean elaboration permits IO.
            portable = (
                name.startswith(module + ".")
                and (page == "Generated" or page in allowed)
                and not requirements
                and not common["resources"]
            )
            stage_env = (
                {"LC_ALL": "C", "LANG": "C", "PATH": os.defpath}
                if portable
                else os.environ.copy()
            )
            stage_env["LEAN_PATH"] = os.pathsep.join(
                libraries if portable else [str(view), *libraries]
            )
            identity = common
            if portable:
                identity = {
                    "engine": common["engine"],
                    "environment_id": common["environment_id"],
                    "variant": common["variant"],
                    "jobs": common["jobs"],
                    "actual compiler environment": stage_env,
                    "compiler executable digest": project.hash_file(Path(lean)),
                }
            key = {
                "module": name,
                "page source": source_sha,
                "compiler and libraries": toolchain,
                "workspace Lean resources": lean_inputs,
                "registered modules": prebuilt,
                "imported pages": requirements,
                "build environment": identity,
            }

            if prop and page == audit_name:
                key["call site sources"] = {
                    site["source"]: project.hash_file(
                        inside(project.root, site["source"])
                    )
                    for site in prop.get("sites", [])
                }

            def compile_one(
                folder,
                relative=relative,
                content=content,
                name=name,
                stage_env=stage_env,
            ):
                target = folder / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
                job.command(
                    [
                        lean,
                        "-DwarningAsError=true",
                        "-j",
                        str(common["jobs"]),
                        "-o",
                        str(target.with_suffix(".olean")),
                        str(target),
                    ],
                    folder,
                    folder / "lean.log",
                    stage_env,
                )
                artifacts = {
                    out.relative_to(folder).as_posix(): sha(out)
                    for out in target.parent.glob(target.stem + ".olean*")
                    if out.is_file()
                }
                if relative.with_suffix(".olean").as_posix() not in artifacts:
                    raise Problem("Lean produced no object for " + name)
                diagnostic = {}
                if prop and name == module + "." + audit_name:
                    log = (folder / "lean.log").read_text()
                    marker = "QEDUP_AUDIT_JSON "
                    if marker not in log:
                        raise Problem("missing approved proposition diagnostic")
                    payload = json.loads(log.rsplit(marker, 1)[1].splitlines()[0])
                    diagnostic["statement_type"] = payload["proposition"]
                    diagnostic["scope"] = payload["scopes"]
                    diagnostic["contract_details"] = payload["contracts"]
                return {
                    **diagnostic,
                    "module": name,
                    "imports": imports[name],
                    "artifacts": artifacts,
                }

            own = name.startswith(module + ".")
            stage = (
                "lean-" + name.removeprefix(module + ".")
                if own
                else "dependency-" + project.lean_name(name)
            )
            folder, detail = job.stage(stage, key, compile_one, portable=portable)
            key = next(s["key"] for s in reversed(job.stages) if s["stage"] == stage)
            info = {**detail, "key": key, "directory": str(folder)}
            records[name] = info
            expose(name, info)
        return {
            "theorem": proof["theorem"],
            "spec": proof.get("spec", proof.get("statement")),
            "checked_pages": [
                n.removeprefix(module + ".")
                for n in records
                if n.startswith(module + ".")
            ],
            "pages": records,
        }
