"""Read both Git trees. Unknown inputs conservatively affect every unit."""

import os
import re
import tomllib
from pathlib import PurePosixPath

from . import properties
from .core import GIT_INPUTS, Problem, capture, check_id, read_toml
from .discovery import packages
from .inputs import Inputs


def cargo_test_target(target):
    match = re.fullmatch(
        r"([A-Za-z_][\w-]*)/(lib|(?:test|bin):[\w-]+)", target, re.ASCII
    )
    if not match:
        raise Problem("unsupported test target: " + str(target))
    pkg, selector = match.groups()
    if selector == "lib":
        return pkg, ["--lib"]
    kind, name = selector.split(":")
    return pkg, ["--" + kind, name]


def unit_config(project, uid):
    cfg = read_toml(project.unitdir(uid) / "unit.toml")
    for table, allowed in (
        (cfg, {"requires", "extract", "proof", "boundary", "test", "property"}),
        (cfg.get("extract", {}), {"roots", "provider", "provider_inputs"}),
        (cfg.get("proof", {}), {"spec", "theorem"}),
        *((b, {"symbol", "contract"}) for b in cfg.get("boundary", [])),
        *((t, {"target", "case"}) for t in cfg.get("test", [])),
    ):
        if not isinstance(table, dict) or set(table) - allowed:
            raise Problem(f"{uid}: unknown or invalid unit configuration")
    requires = cfg.get("requires", [])
    if not isinstance(requires, list):
        raise Problem(f"{uid}: requires must be an array")
    for dep in requires:
        check_id(dep)
    properties.validate(cfg)
    return cfg


def unit_graph(project):
    units = project.units()
    by_module = {project.lean_name(u): u for u in units}
    graph = {}
    for uid in units:
        cfg = unit_config(project, uid)
        deps = set(cfg.get("requires", []))
        for row in cfg.get("property", []):
            deps.update(
                properties.ref(r)[0]
                for r in properties.references(row)
                if properties.ref(r)[0] != uid
            )
        for path in project.unitdir(uid).glob("*.lean"):
            # Recognize generated unit namespace references, including indirect
            # import forms; extra edges from comments cost only a recheck.
            for module in re.findall(r"\bQ[0-9a-f]{16}\b", path.read_text()):
                if module in by_module and by_module[module] != uid:
                    deps.add(by_module[module])
        graph[uid] = sorted(deps)
    return graph


def order(graph, goals):
    result, visiting, done = [], set(), set()

    def visit(n):
        if n in done:
            return
        if n in visiting or n not in graph:
            raise Problem(f"cyclic or missing prerequisite: {n}")
        visiting.add(n)
        for dep in sorted(graph[n]):
            visit(dep)
        visiting.remove(n)
        done.add(n)
        result.append(n)

    for n in sorted(goals):
        visit(n)
    return result


def changed(project, base):
    commit = (
        capture(
            ["git", "rev-parse", "--verify", "--end-of-options", base + "^{commit}"],
            project.root,
        )
        .decode()
        .strip()
    )

    def names(argv):
        return {os.fsdecode(s) for s in capture(argv, project.root).split(b"\0") if s}

    all_paths = names(
        ["git", "diff", "--no-renames", "--name-only", "-z", commit, "--"]
    ) | names(["git", "ls-files", "--others", "--exclude-standard", "-z", *GIT_INPUTS])
    return commit, sorted(
        p for p in all_paths if p.split("/")[0] not in {".qedup", ".lake", "target"}
    )


def affected(project, base):
    sha, paths = changed(project, base)
    prefix = project.proofs.relative_to(project.root).as_posix() + "/"
    oldfiles = capture(["git", "ls-tree", "-rz", "--name-only", sha], project.root)
    original_paths = {os.fsdecode(x) for x in oldfiles.split(b"\0") if x}
    old_prefix = "proofs/"
    if "qedup.toml" in original_paths:
        old_cfg = tomllib.loads(
            capture(["git", "show", sha + ":qedup.toml"], project.root).decode()
        )
        old_prefix = str(PurePosixPath(old_cfg.get("proof_root", "proofs"))) + "/"
    old_units, old_deps = set(), {}
    changed_paths = set(paths)
    for name in original_paths:
        if name.startswith(old_prefix) and PurePosixPath(name).name in {
            "Spec.lean",
            "unit.toml",
        }:
            uid = "::".join(PurePosixPath(name[len(old_prefix) :]).parts[:-1])
            if uid:
                old_units.add(uid)
                if name.endswith("/unit.toml") and name in changed_paths:
                    old = tomllib.loads(
                        capture(
                            ["git", "show", sha + ":" + name], project.root
                        ).decode()
                    )
                    old_deps[uid] = old.get("requires", [])
    current = set(project.units())
    graph = unit_graph(project)
    inputs = Inputs(project, packages(project))
    sequence = order(graph, current)
    all_units = old_units | current
    reasons = {u: set() for u in all_units}
    rust_packages = {}
    if project.cfg.get("package_inputs") == "isolated":
        for uid in all_units:
            rust_packages[uid] = {uid.split("::")[0]}
            if uid in current:
                for test in unit_config(project, uid).get("test", []):
                    rust_packages[uid].add(cargo_test_target(test["target"])[0])
    for path in paths:
        owner = None
        if path.startswith(prefix):
            relative = PurePosixPath(path[len(prefix) :])
            candidate = "::".join(relative.parent.parts)
            if candidate in all_units and relative.name in {
                "unit.toml",
                "Spec.lean",
                "Refines.lean",
                "Counterexamples.lean",
            }:
                owner = candidate
        local = owner is not None
        # Shared Lean modules can be imported outside explicit unit edges.
        targets = [owner] if local else all_units
        # Without a closed-input contract unknown resource reads widen to all.
        if not local and project.cfg.get("package_inputs") == "isolated":
            targets = [
                u
                for u in targets
                if any(inputs.relevant(path, p) for p in rust_packages[u])
            ]
        for u in targets:
            reasons[u].add(path)
    for extra in project.extra_inputs():
        if extra not in original_paths or extra in paths:
            for reason in reasons.values():
                reason.add("external-input:" + extra)
    for u in sequence:
        for dep in set(graph[u]) | set(old_deps.get(u, [])):
            if reasons.get(dep):
                reasons[u].add("prerequisite:" + dep)

    def stages(uid):
        if not reasons[uid]:
            return []
        prefix_unit = prefix + uid.replace("::", "/") + "/"
        if all(
            r.startswith("prerequisite:")
            or r
            in {
                prefix_unit + f
                for f in ("Spec.lean", "Refines.lean", "Counterexamples.lean")
            }
            for r in reasons[uid]
        ):
            return ["lean"]
        return ["test", "extract", "translate", "lean"]

    rows = [
        {
            "unit": u,
            "action": "check" if reasons[u] else "unchanged",
            "reason": sorted(reasons[u]),
            "stages": stages(u),
        }
        for u in sequence
    ]
    rows += [
        {"unit": u, "action": "removed", "reason": sorted(reasons[u])}
        for u in sorted(old_units - current)
    ]
    return {
        "base": sha,
        "variant": project.variant(),
        "changes": paths,
        "plan": rows,
        "gaps": ["no proof unit configured"] if not rows else [],
    }
