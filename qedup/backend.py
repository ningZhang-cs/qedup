"""Execute the real toolchain. Qedup receipts supplement Cargo and Lake caches."""

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from . import properties
from .core import (
    Problem,
    capture,
    digest,
    inherited_fds,
    inside,
    read_toml,
    save_json,
    sha,
    tool,
)
from .discovery import library, packages, rust_env
from .inputs import Inputs
from .pages import check_pages
from .plan import cargo_test_target, order, unit_config, unit_graph


def strings(values, pattern, what):
    if not isinstance(values, list) or not all(
        isinstance(x, str) and re.fullmatch(pattern, x) for x in values
    ):
        raise Problem(f"invalid {what}")
    return values


SYMBOL = r"[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*"
DECL = r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*"


class Job:
    def __init__(self, project, uid, cacheable):
        self.project = project
        self.folder = project.cache / "units" / project.lean_name(uid)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.reuse = cacheable
        self.stages = []
        self.completed = {}

    def command(self, argv, cwd, log, env=None):
        with log.open("wb") as f:
            rc = subprocess.run(
                argv,
                check=False,
                cwd=cwd,
                env=env,
                stdout=f,
                stderr=subprocess.STDOUT,
                pass_fds=inherited_fds(),
            ).returncode
        if rc:
            with log.open("rb") as f:
                f.seek(max(0, log.stat().st_size - 1800))
                tail = f.read().decode(errors="replace")
            raise Problem(f"{argv[0]} exited {rc}; log: {log}\n{tail}")

    def stage(self, name, inputs, run, *, portable=False):
        key = digest([name, inputs])
        if self.project.pending is not None and key in self.completed:
            folder, detail, files = self.completed[key]
            if all(
                (folder / p).is_file() and sha(folder / p) == h
                for p, h in files.items()
            ):
                return folder, detail
        folder = self.folder / name
        receipt = folder / "receipt.json"
        explain = (
            "missing successful receipt" if self.reuse else "receipt reuse disabled"
        )
        labels = (
            {k: digest(v) for k, v in inputs.items()}
            if isinstance(inputs, dict)
            else {}
        )
        if self.reuse and receipt.is_file():
            try:
                old = json.loads(receipt.read_text())
                changed = sorted(
                    k
                    for k in labels.keys() | old.get("inputs", {}).keys()
                    if old.get("inputs", {}).get(k) != labels.get(k)
                )
                explain = (
                    "changed: " + ", ".join(changed)
                    if changed
                    else "invalid receipt or stored output"
                )
                if (
                    old.get("integrity")
                    == digest({k: v for k, v in old.items() if k != "integrity"})
                    and old["key"] == key
                    and old["files"]
                    and all(
                        (folder / p).is_file() and sha(folder / p) == h
                        for p, h in old["files"].items()
                    )
                ):
                    self.stages.append(
                        {
                            "stage": name,
                            "action": "reuse",
                            "key": key,
                            "elapsed_s": 0,
                            "evidence": str(receipt),
                            "reason": "inputs and stored outputs match",
                        }
                    )
                    self.completed[key] = (folder, old["detail"], old["files"])
                    return folder, old["detail"]
            except (KeyError, ValueError, OSError):
                pass
        # Only the latest generation per unit/stage is retained. Failed runs have
        # no success receipt; an interrupted replacement is therefore a cache miss.
        if folder.exists():
            shutil.rmtree(folder)
        folder.mkdir()
        start = time.monotonic()
        action = "run"
        try:
            if portable and self.reuse:
                from .resources import shared_enabled, shared_stage

                if shared_enabled(self.project):
                    detail, hit, producer = shared_stage(self.project, key, folder, run)
                    if hit:
                        action, explain = (
                            "reuse",
                            "verified shared artifact: " + str(producer),
                        )
                else:
                    detail = run(folder)
            else:
                detail = run(folder)
        except (Problem, OSError) as exc:
            self.stages.append(
                {
                    "stage": name,
                    "action": "run",
                    "status": "failed",
                    "key": key,
                    "reason": str(exc),
                    "elapsed_s": round(time.monotonic() - start, 3),
                    "directory": str(folder),
                }
            )
            raise
        files = {
            f.relative_to(folder).as_posix(): sha(f)
            for f in sorted(folder.rglob("*"))
            if f.is_file()
        }
        record = {"key": key, "inputs": labels, "files": files, "detail": detail}
        sealed = {**record, "integrity": digest(record)}
        if self.project.pending is None:
            save_json(receipt, sealed)
        else:
            self.project.pending.append((receipt, sealed))
        self.stages.append(
            {
                "stage": name,
                "action": action,
                "key": key,
                "elapsed_s": round(time.monotonic() - start, 3),
                "evidence": str(receipt),
                "reason": explain,
            }
        )
        self.completed[key] = (folder, detail, files)
        return folder, detail


def inspect_ir(p, pkg, out, roots, boundaries):
    ir = json.loads(out.read_bytes())
    if ir.get("has_errors") is not False:
        raise Problem("Charon did not produce an error-free LLBC")
    symbols = {}
    sources = {}
    for fn in ir["translated"]["fun_decls"]:
        if not fn:
            continue
        meta = fn["item_meta"]
        parts = meta["name"]
        if all("Ident" in x and x["Ident"][1] == 0 for x in parts):
            name = "::".join(x["Ident"][0] for x in parts)
            symbols[name] = meta["opacity"]
            if name in roots and meta["is_local"]:
                span = meta["span"].get("Untagged", {}).get("data", {})
                fid = span.get("file_id")
                entry = next(
                    (v for v in ir["translated"]["files"] if v and v["id"] == fid), {}
                )
                filename = entry.get("name", {}).get("Local")
                if filename:
                    matches = set()
                    for base_dir in {p.root, Path(pkg["manifest_path"]).parent}:
                        actual = (base_dir / filename).resolve()
                        if (
                            actual.is_relative_to(p.root)
                            and actual.is_file()
                            and entry.get("contents") == actual.read_text()
                        ):
                            matches.add(actual.relative_to(p.root).as_posix())
                    if len(matches) == 1:
                        sources[name] = matches.pop()
            if (
                meta["is_local"]
                and meta["opacity"] == "Opaque"
                and name not in boundaries
            ):
                raise Problem("unreviewed opaque local function: " + name)
        elif meta["is_local"] and meta["opacity"] == "Opaque":
            raise Problem("unsupported opaque impl item in LLBC")
    for root in roots:
        if symbols.get(root) != "Transparent":
            raise Problem("root missing or opaque in compiled LLBC: " + root)
    for symbol in boundaries:
        if symbols.get(symbol) not in {"Opaque", "Foreign"}:
            raise Problem("declared boundary was not observed as opaque: " + symbol)
    return {
        "roots": roots,
        "root_sources": sources,
        "direct_calls": properties.direct_calls(ir, roots),
        "boundaries": boundaries,
        "llbc_sha256": sha(out),
    }


def extract(job, pkg, roots, boundaries, tools, base, env):
    p = job.project
    lib = library(pkg)
    prefix = lib["name"].replace("-", "_") + "::"
    if not all(r.startswith(prefix) for r in roots):
        raise Problem("extraction roots must name this library")

    def execute(folder):
        out = folder / "Generated.llbc"
        argv = [tools["charon"], "cargo", "--preset=aeneas"]
        for root in roots:
            argv.extend(["--start-from", root])
        for symbol in boundaries:
            argv.extend(["--opaque", symbol])
        argv.extend(
            [
                "--dest-file",
                str(out),
                "--",
                "--manifest-path",
                pkg["manifest_path"],
                "--lib",
                *p.cargo_flags(),
            ]
        )
        job.command(argv, Path(pkg["manifest_path"]).parent, folder / "charon.log", env)
        return inspect_ir(p, pkg, out, roots, boundaries)

    return job.stage(
        "extract",
        {
            "Rust build inputs": base,
            "extracted functions": roots,
            "opaque boundaries": boundaries,
        },
        execute,
    )


def translation_env():
    # Aeneas consumes the captured IR, with a stable locale and explicit tool path.
    return {"PATH": os.defpath, "LC_ALL": "C", "LANG": "C"}


def translate(job, tool_path, llbc, module, envkey, roots):
    ir_key = sha(llbc)

    def execute(folder):
        # Work exclusively from a checked byte snapshot when publishing a shared object.
        snapshot = folder / "Generated.llbc"
        shutil.copyfile(llbc, snapshot)
        if sha(snapshot) != ir_key:
            raise Problem("LLBC changed during translation")

        job.command(
            [
                tool_path,
                "-backend",
                "lean",
                "-abort-on-error",
                "-warnings-as-errors",
                "-namespace",
                module + "Rust",
                "-dest",
                str(folder),
                str(snapshot),
            ],
            folder,
            folder / "aeneas.log",
            translation_env(),
        )
        snapshot.unlink()
        generated = folder / "Generated.lean"
        body = generated.read_text()
        # Accept explicit Aeneas source annotations followed by plain definitions.
        # Reject unsupported translations rather than inventing symbol mappings.
        bindings = {}
        for root in roots:
            annotation = r"/--\s*\[" + re.escape(root) + r"\](?::|\s)"
            m = re.search(
                annotation + r"(?:(?!-/).)*-/\s*(?:noncomputable\s+)?def\s+([\w.]+)",
                body,
                re.DOTALL,
            )
            if not m:
                raise Problem("no supported generated declaration for " + root)
            bindings[root] = module + "Rust." + m[1]
        return {"bindings": bindings, "generated_sha256": sha(generated)}

    return job.stage(
        "translate",
        {
            "translator": envkey,
            "LLBC": ir_key,
            "module": module,
            "extraction roots": roots,
        },
        execute,
        portable=True,
    )


def audit_text(module, theorem, spec, bindings, contracts):
    names = [theorem, spec, *bindings.values(), *contracts]
    strings(names, DECL, "Lean declaration names")
    checks = "\n".join(
        f'  unless ty.contains `{n} do throwError "theorem type must directly reference {n}"'
        for n in [spec, *bindings.values()]
    )
    checks += "\n" + "\n".join(
        f'  unless ty.contains `{n} do throwError "missing explicit boundary contract {n}"'
        for n in contracts
    )
    return f"""import Lean
import {module}.Refines
open Lean Elab Command
run_cmd do
  let env ← getEnv
  let some (.thmInfo thm) := env.find? `{theorem} | throwError "expected checked theorem"
  unless env.getModuleIdxFor? `{theorem} == env.getModuleIdx? `{module}.Refines do
    throwError "theorem must come from Refines"
  unless env.getModuleIdxFor? `{spec} == env.getModuleIdx? `{module}.Spec do
    throwError "predicate must come from Spec"
  let ty := thm.type.getUsedConstants
{checks}
  let axs ← Lean.collectAxioms `{theorem}
  for ax in axs do
    unless #[``propext, ``Classical.choice, ``Quot.sound].contains ax do
      throwError "unapproved axiom in refinement: {{ax}}"
"""


def native_tests(job, cfg, common, build_inputs, env):
    p = job.project
    seen = set()
    for i, test in enumerate(cfg.get("test", [])):
        target = test["target"]
        package, args = cargo_test_target(target)
        case = strings([test["case"]], SYMBOL, "exact Rust case")[0]
        if (target, case) in seen:
            raise Problem("duplicate test case: " + case)
        seen.add((target, case))

        def execute(folder, args=args, case=case, target=target, package=package):
            argv = [
                tool(p.cfg, "cargo"),
                "test",
                "-p",
                package,
                *args,
                *p.cargo_flags(),
                case,
                "--",
                "--exact",
                "--test-threads=1",
            ]
            log = folder / "cargo.log"
            job.command(argv, p.root, log, env)
            with log.open(errors="replace") as f:
                if not any(line.strip() == "test " + case + " ... ok" for line in f):
                    raise Problem("test did not run and pass exactly: " + case)
            return {"target": target, "case": case}

        job.stage(
            "test-" + str(i),
            {
                "Rust build inputs": build_inputs[package],
                "toolchain and environment": common,
                "target": target,
                "test case": case,
            },
            execute,
        )


def verify(project, uid, cfg, pkg, build_inputs, lean_inputs, common, env, dep_results):
    job = Job(project, uid, bool(common["environment_id"]) and not project.full)
    try:
        return verify_unit(
            job, uid, cfg, pkg, build_inputs, lean_inputs, common, env, dep_results
        )
    except (Problem, OSError) as exc:
        if not cfg.get("property"):
            raise
        return {
            "unit": uid,
            "status": "failed",
            "stages": job.stages,
            "properties": [
                {
                    **p,
                    "status": "blocked",
                    "sites": [{**s, "status": "unproved"} for s in p.get("sites", [])],
                    "reason": str(exc),
                }
                for p in cfg["property"]
            ],
            "gaps": [str(exc)],
        }


def verify_unit(
    job, uid, cfg, pkg, build_inputs, lean_inputs, common, env, dep_results
):
    project = job.project
    module = project.lean_name(uid)
    handwritten = project.unitdir(uid)
    roots = strings(cfg.get("extract", {}).get("roots", []), SYMBOL, "extraction roots")
    if cfg.get("property"):
        roots = sorted(set(roots).union(*(p["roots"] for p in cfg["property"])))
    boundaries = {b["symbol"]: b["contract"] for b in cfg.get("boundary", [])}
    strings(list(boundaries), SYMBOL, "boundary symbols")
    expected = [library(pkg)["name"].replace("-", "_"), *uid.split("::")[1:]]
    for root in roots:
        if root.split("::")[:-1] != expected:
            raise Problem(f"{root} is outside the Rust module for {uid}")
    if len(boundaries) != len(cfg.get("boundary", [])):
        raise Problem("duplicate boundary symbol")
    for prop in cfg.get("property", []):
        if set(boundaries.values()) - set(prop.get("contracts", [])):
            raise Problem(
                "each named property must disclose all opaque boundary contracts in the shared extraction"
            )
    native_tests(job, cfg, common, build_inputs, env)
    if not roots:
        return {
            "unit": uid,
            "status": "incomplete",
            "gaps": ["select a compiled extraction root"],
            "stages": job.stages,
        }
    tools = {n: tool(project.cfg, n) for n in ("charon", "aeneas")}
    sibling = Path(tools["charon"]).with_name("charon-driver")
    tool_ids = {n: project.hash_file(Path(v)) for n, v in tools.items()}
    if sibling.exists():
        tool_ids["charon-driver"] = project.hash_file(sibling)
    for name, expected_pin in project.cfg.get("pins", {}).items():
        if tool_ids.get(name) != expected_pin:
            raise Problem(f"tool digest mismatch or unsupported pin: {name}")
    if provider := cfg.get("extract", {}).get("provider"):
        from .provider import registered

        translated, ir, mapping = registered(
            job,
            pkg,
            provider,
            cfg["extract"].get("provider_inputs", []),
            roots,
            boundaries,
            common,
            tool_ids,
            build_inputs[pkg["name"]],
            env,
        )
    else:
        folder, ir = extract(
            job,
            pkg,
            roots,
            boundaries,
            tools,
            [
                common,
                build_inputs[pkg["name"]],
                tool_ids["charon"],
                tool_ids.get("charon-driver"),
            ],
            env,
        )
        translated, mapping = translate(
            job,
            tools["aeneas"],
            folder / "Generated.llbc",
            module,
            {
                "engine": common["engine"],
                "environment id": common["environment_id"],
                "translator digest": tool_ids["aeneas"],
                "translator path": tools["aeneas"],
                "env": translation_env(),
            },
            roots,
        )
    if cfg.get("property"):
        return properties.run(
            job,
            uid,
            cfg,
            ir,
            translated / "Generated.lean",
            mapping,
            dep_results,
            common,
            lean_inputs,
        )
    proof = cfg.get("proof", {})
    if not proof.get("theorem") or not proof.get("spec"):
        return {
            "unit": uid,
            "status": "incomplete",
            "gaps": ["declare proof.theorem and proof.spec"],
            "extraction": ir,
            "translation": mapping,
            "stages": job.stages,
        }
    audit = audit_text(
        module,
        proof["theorem"],
        proof["spec"],
        mapping["bindings"],
        list(boundaries.values()),
    )
    if any(d["status"] != "checked" for d in dep_results):
        raise Problem("incomplete prerequisite for " + uid)
    verified = check_pages(
        job,
        module,
        translated / "Generated.lean",
        handwritten,
        audit,
        proof,
        dep_results,
        common,
        lean_inputs,
    )
    return {
        "unit": uid,
        "status": "checked",
        "extraction": ir,
        "translation": mapping,
        "proof": verified,
        "stages": job.stages,
        "assumptions": boundaries,
        "gaps": [],
    }


def mutation_stamps(project, names):
    """Detect changes reverted to the same bytes during a non-hermetic build."""
    candidates = {project.root}
    for name in names:
        file = project.root / name
        candidates.add(file)
        folder = file.parent
        while folder.is_relative_to(project.root) and folder not in candidates:
            candidates.add(folder)
            folder = folder.parent
    stamps = {}
    for path in candidates:
        try:
            stat = path.lstat()
        except FileNotFoundError:
            continue
        stamps[path] = (stat.st_dev, stat.st_ino, stat.st_ctime_ns, stat.st_mtime_ns)
    return stamps


def checked_inputs(project, names):
    # Scripts read by Cargo and native tests can depend on execute permissions.
    return {
        n: [value, (project.root / n).stat().st_mode & 0o777]
        for n, value in project.hashes(names).items()
    }


def check(project, uid, jobs):
    result = check_many(project, [uid], jobs)
    return {**result, "unit": uid}


def check_many(project, uids, jobs=1, *, full=False, workers=1, memory_mib=None):
    project.cache.mkdir(exist_ok=True, parents=True)
    names = project.files()
    explicit = project.cfg.get("extra_inputs", [])
    before = mutation_stamps(project, [*names, *explicit])
    if read_toml(project.root / "qedup.toml") != project.cfg:
        raise Problem("project configuration changed before validation")
    graph = unit_graph(project)
    sequence = order(graph, uids)
    pkgs = {p["name"]: p for p in packages(project)}
    ownership = Inputs(project, pkgs.values())
    project.pending = []
    extras = checked_inputs(project, project.extra_inputs())
    proof_prefix = project.proofs.relative_to(project.root).as_posix() + "/"
    inputs = checked_inputs(
        project, (n for n in names if not n.startswith(proof_prefix))
    )
    proof_inputs = checked_inputs(
        project, (n for n in names if n.startswith(proof_prefix))
    )
    env = rust_env(project)
    env["CARGO_BUILD_JOBS"] = str(jobs)
    common = {
        "schema": 1,
        "engine": digest({f.name: sha(f) for f in Path(__file__).parent.glob("*.py")}),
        "variant": project.variant(),
        "jobs": jobs,
        "workspace": str(project.root),
        "resources": extras,
        "environment_id": os.environ.get("QEDUP_ENVIRONMENT_ID", ""),
        "rust": capture(
            [tool(project.cfg, "rustc"), "-vV"], project.root, env
        ).decode(),
        "cargo": capture(
            [tool(project.cfg, "cargo"), "--version"], project.root, env
        ).decode(),
        "environment": digest(dict(sorted(env.items()))),
    }
    # Every locally versioned Lean dependency/config outside a unit is conservative
    # input to kernel validation. External prebuilt libraries belong to the sealed
    # environment contract; without its id, execution receipts are never reused.
    source_roots = [
        inside(project.root, path) for path in project.cfg.get("lean_source_roots", [])
    ]
    managed_sources = {
        n
        for n in (inputs | proof_inputs)
        if n.endswith(".lean")
        and any((project.root / n).is_relative_to(root) for root in source_roots)
    }
    project.lean_sources = {n for n in (inputs | proof_inputs) if n.endswith(".lean")}
    configs = {name: unit_config(project, name) for name in graph}
    named_pages = {
        (project.unitdir(unit) / filename).relative_to(project.root).as_posix()
        for unit, config in configs.items()
        for prop in config.get("property", [])
        for filename in (prop["page"] + ".lean", "Approved.lean")
    }
    lean_inputs = digest(
        {
            n: h
            for n, h in (inputs | proof_inputs).items()
            if n not in managed_sources
            and n not in named_pages
            and (
                (n.endswith(".lean") and not n.startswith(proof_prefix))
                or (
                    n.startswith(proof_prefix)
                    and Path(n).name
                    not in {
                        "Spec.lean",
                        "Refines.lean",
                        "Counterexamples.lean",
                        "unit.toml",
                    }
                )
                or Path(n).name.startswith(("lake", "lean-toolchain"))
            )
        }
    )
    project.full = full

    needed = {name.split("::")[0] for name in sequence}
    needed.update(
        cargo_test_target(t["target"])[0]
        for n in sequence
        for t in configs[n].get("test", [])
    )
    if missing := needed - pkgs.keys():
        raise Problem(f"unavailable Cargo workspace package: {sorted(missing)}")
    workspace_key = digest(inputs)
    build_inputs = {
        package: digest(
            {p: h for p, h in inputs.items() if ownership.relevant(p, package)}
        )
        if project.cfg.get("package_inputs") == "isolated"
        else workspace_key
        for package in needed
    }

    def run_unit(n, prereqs):
        pkg = n.split("::")[0]
        return verify(
            project,
            n,
            configs[n],
            pkgs[pkg],
            build_inputs,
            lean_inputs,
            common,
            env,
            prereqs,
        )

    try:
        from .resources import run_units

        results, budget = run_units(
            graph,
            uids,
            run_unit,
            jobs=jobs,
            workers=workers,
            memory_mib=memory_mib,
            unit_mib=project.cfg.get("unit_memory_mib", 2304),
            project=project,
        )
    finally:
        after = project.files()
        if (
            before != mutation_stamps(project, [*after, *explicit])
            or checked_inputs(
                project, (n for n in after if not n.startswith(proof_prefix))
            )
            != inputs
            or checked_inputs(project, (n for n in after if n.startswith(proof_prefix)))
            != proof_inputs
        ):
            # Artifacts produced from a moving tree must never become reusable.
            for n in sequence:
                for r in (project.cache / "units" / project.lean_name(n)).glob(
                    "*/receipt.json"
                ):
                    r.unlink(missing_ok=True)
            raise Problem("inputs changed during validation")
    if extras != checked_inputs(project, project.extra_inputs()):
        raise Problem("declared resources changed during validation")
    for path, receipt in project.pending:
        save_json(path, receipt)
    project.pending = None
    return {
        "variant": project.variant(),
        "budget": budget,
        "status": "checked"
        if all(r["status"] == "checked" for r in results.values())
        else (
            "failed"
            if any(r["status"] == "failed" for r in results.values())
            else "incomplete"
        ),
        "units": list(results.values()),
        "provenance": {
            "head": capture(["git", "rev-parse", "HEAD"], project.root)
            .decode()
            .strip(),
            "workspace_inputs": digest(inputs | proof_inputs),
        },
    }
