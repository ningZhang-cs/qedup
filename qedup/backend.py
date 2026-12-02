"""Execute the real toolchain. Qedup receipts supplement Cargo and Lake caches."""

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from .core import Problem, capture, digest, save_json, sha, tool
from .discovery import library, packages, rust_env
from .inputs import Inputs
from .plan import order, unit_config, unit_graph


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

    def command(self, argv, cwd, log, env=None):
        with log.open("wb") as f:
            rc = subprocess.run(
                argv, check=False, cwd=cwd, env=env, stdout=f, stderr=subprocess.STDOUT
            ).returncode
        if rc:
            with log.open("rb") as f:
                f.seek(max(0, log.stat().st_size - 1800))
                tail = f.read().decode(errors="replace")
            raise Problem(f"{argv[0]} exited {rc}; log: {log}\n{tail}")

    def stage(self, name, inputs, run):
        key = digest(inputs)
        folder = self.folder / name
        receipt = folder / "receipt.json"
        if self.reuse and receipt.is_file():
            try:
                old = json.loads(receipt.read_text())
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
                    return folder, old["detail"]
            except (KeyError, ValueError, OSError):
                pass
        # Only the latest generation per unit/stage is retained. Failed runs have
        # no success receipt; an interrupted replacement is therefore a cache miss.
        if folder.exists():
            shutil.rmtree(folder)
        folder.mkdir()
        start = time.monotonic()
        detail = run(folder)
        files = {
            f.relative_to(folder).as_posix(): sha(f)
            for f in sorted(folder.rglob("*"))
            if f.is_file()
        }
        record = {"key": key, "files": files, "detail": detail}
        sealed = {**record, "integrity": digest(record)}
        if self.project.pending is None:
            save_json(receipt, sealed)
        else:
            self.project.pending.append((receipt, sealed))
        self.stages.append(
            {
                "stage": name,
                "action": "run",
                "key": key,
                "elapsed_s": round(time.monotonic() - start, 3),
                "evidence": str(receipt),
                "reason": "fresh execution",
            }
        )
        return folder, detail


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
        ir = json.loads(out.read_bytes())
        if ir.get("has_errors") is not False:
            raise Problem("Charon did not produce an error-free LLBC")
        symbols = {}
        for fn in ir["translated"]["fun_decls"]:
            if not fn:
                continue
            meta = fn["item_meta"]
            parts = meta["name"]
            if all("Ident" in x and x["Ident"][1] == 0 for x in parts):
                name = "::".join(x["Ident"][0] for x in parts)
                symbols[name] = meta["opacity"]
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
        return {"roots": roots, "boundaries": boundaries, "llbc_sha256": sha(out)}

    return job.stage("extract", [base, roots, boundaries], execute)


def translate(job, tool_path, llbc, module, envkey, roots):
    def execute(folder):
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
                str(llbc),
            ],
            job.project.root,
            folder / "aeneas.log",
        )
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

    return job.stage("translate", [envkey, sha(llbc), module, roots], execute)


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


def native_tests(job, pkg, cfg, base, env):
    p = job.project
    seen = set()
    for i, test in enumerate(cfg.get("test", [])):
        target = test["target"]
        kind = target.removeprefix(pkg["name"] + "/")
        if kind == target or not (kind == "lib" or re.fullmatch(r"test:[\w-]+", kind)):
            raise Problem("unsupported test target: " + target)
        case = strings([test["case"]], SYMBOL, "exact Rust case")[0]
        if (kind, case) in seen:
            raise Problem("duplicate test case: " + case)
        seen.add((kind, case))
        args = ["--lib"] if kind == "lib" else ["--test", kind[5:]]

        def execute(folder, args=args, case=case, target=target):
            argv = [
                tool(p.cfg, "cargo"),
                "test",
                "-p",
                pkg["name"],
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

        job.stage("test-" + str(i), [base, target, case], execute)


def verify(
    project, uid, cfg, pkg, source_inputs, lean_inputs, common, env, dep_results
):
    module = project.lean_name(uid)
    job = Job(project, uid, bool(common["environment_id"]))
    handwritten = project.unitdir(uid)
    roots = strings(cfg.get("extract", {}).get("roots", []), SYMBOL, "extraction roots")
    boundaries = {b["symbol"]: b["contract"] for b in cfg.get("boundary", [])}
    strings(list(boundaries), SYMBOL, "boundary symbols")
    expected = [library(pkg)["name"].replace("-", "_"), *uid.split("::")[1:]]
    for root in roots:
        if root.split("::")[:-1] != expected:
            raise Problem(f"{root} is outside the Rust module for {uid}")
    if len(boundaries) != len(cfg.get("boundary", [])):
        raise Problem("duplicate boundary symbol")
    native_tests(job, pkg, cfg, [common, source_inputs], env)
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
    folder, ir = extract(
        job,
        pkg,
        roots,
        boundaries,
        tools,
        [common, source_inputs, tool_ids["charon"], tool_ids.get("charon-driver")],
        env,
    )
    translated, mapping = translate(
        job,
        tools["aeneas"],
        folder / "Generated.llbc",
        module,
        [common, tool_ids["aeneas"]],
        roots,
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
    lean_project = Path(
        os.environ.get("QEDUP_LAKE_PROJECT", project.cfg.get("lake_project", "."))
    )
    lean_project = (project.root / lean_project).resolve()
    lake = tool(project.cfg, "lake")
    lean = tool(project.cfg, "lean")
    hand = {
        name: sha(handwritten / name)
        for name in ("Spec.lean", "Refines.lean", "Counterexamples.lean")
        if (handwritten / name).is_file()
    }
    dep_keys = [d["stages"][-1]["key"] for d in dep_results]
    if any(d["status"] != "checked" for d in dep_results):
        raise Problem("incomplete prerequisite for " + uid)

    def compile_pages(folder):
        page_dir = folder / module
        page_dir.mkdir()
        shutil.copyfile(translated / "Generated.lean", page_dir / "Generated.lean")
        for name in hand:
            shutil.copyfile(handwritten / name, page_dir / name)
        (page_dir / "Audit.lean").write_text(audit)
        # The selected Lake project supplies the actual compiled dependency paths.
        lean_env = os.environ.copy()
        path = (
            capture([lake, "env", "printenv", "LEAN_PATH"], lean_project)
            .decode()
            .strip()
        )
        imported = [
            str(project.cache / "units" / project.lean_name(d["unit"]) / "lean")
            for d in dep_results
        ]
        lean_env["LEAN_PATH"] = os.pathsep.join([str(folder), *imported, path])
        # Resolve the elan-selected compiler in the Lake project's toolchain context.
        if (
            Path(lean).name == "lean"
            and not os.environ.get("QEDUP_LEAN")
            and not project.cfg.get("tools", {}).get("lean")
        ):
            prefix = capture([lean, "--print-prefix"], lean_project).decode().strip()
            compiler = str(Path(prefix) / "bin/lean")
        else:
            compiler = lean
        pages = ["Generated", "Spec", "Refines"]
        if "Counterexamples.lean" in hand:
            pages.append("Counterexamples")
        pages.append("Audit")
        for name in pages:
            stem = page_dir / name
            job.command(
                [
                    compiler,
                    "-DwarningAsError=true",
                    "-j",
                    str(common["jobs"]),
                    "-o",
                    str(stem.with_suffix(".olean")),
                    str(stem.with_suffix(".lean")),
                ],
                folder,
                folder / (name + ".log"),
                lean_env,
            )
        return {
            "theorem": proof["theorem"],
            "spec": proof["spec"],
            "checked_pages": pages,
        }

    key = [
        common,
        lean_inputs,
        mapping["generated_sha256"],
        hand,
        audit,
        dep_keys,
        str(lean_project),
        capture([lean, "--version"], lean_project).decode(),
        capture([lake, "--version"], lean_project).decode(),
    ]
    _, verified = job.stage("lean", key, compile_pages)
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


def check(project, uid, jobs):
    graph = unit_graph(project)
    sequence = order(graph, [uid])
    pkgs = {p["name"]: p for p in packages(project)}
    ownership = Inputs(project, pkgs.values())
    project.pending = []
    extras = project.extra_inputs()
    names = project.files()
    proof_prefix = project.proofs.relative_to(project.root).as_posix() + "/"
    inputs = project.hashes(n for n in names if not n.startswith(proof_prefix))
    proof_inputs = project.hashes(n for n in names if n.startswith(proof_prefix))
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
    lean_inputs = digest(
        {
            n: h
            for n, h in (inputs | proof_inputs).items()
            if (n.endswith(".lean") and not n.startswith(proof_prefix))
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
        }
    )
    results = {}
    try:
        for n in sequence:
            prerequisites = order(graph, graph[n])
            pkg = n.split("::")[0]
            selected = (
                inputs
                if project.cfg.get("package_inputs") != "isolated"
                else {
                    path: h
                    for path, h in inputs.items()
                    if ownership.relevant(path, pkg)
                }
            )
            results[n] = verify(
                project,
                n,
                unit_config(project, n),
                pkgs[pkg],
                digest(selected),
                lean_inputs,
                common,
                env,
                [results[x] for x in prerequisites],
            )
    finally:
        after = project.files()
        if (
            project.hashes(n for n in after if not n.startswith(proof_prefix)) != inputs
            or project.hashes(n for n in after if n.startswith(proof_prefix))
            != proof_inputs
        ):
            # Artifacts produced from a moving tree must never become reusable.
            for n in sequence:
                for r in (project.cache / "units" / project.lean_name(n)).glob(
                    "*/receipt.json"
                ):
                    r.unlink(missing_ok=True)
            raise Problem("inputs changed during validation")
    if extras != project.extra_inputs():
        raise Problem("declared resources changed during validation")
    for path, receipt in project.pending:
        save_json(path, receipt)
    project.pending = None
    return {
        "unit": uid,
        "variant": project.variant(),
        "status": results[uid]["status"],
        "units": list(results.values()),
        "provenance": {
            "head": capture(["git", "rev-parse", "HEAD"], project.root)
            .decode()
            .strip(),
            "workspace_inputs": digest(inputs | proof_inputs),
        },
    }
