"""Compare a reviewed finite suite against two versions of a Lean contract."""

import hashlib
import json

import os
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path, PurePosixPath

from .boundary_index import compare_scenarios
from .core import Problem, capture, inside, tool


def sha(data):
    return hashlib.sha256(data).hexdigest()


def local_path(value):
    if not isinstance(value, str):
        raise Problem("expected a repository-relative scenario suite path")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or not path.parts or str(path) != value:
        raise Problem(f"invalid scenario suite path: {value}")
    return value


def contract_region(source, declaration):
    begin = f"-- qedup:begin {declaration}"
    end = f"-- qedup:end {declaration}"
    lines = source.decode().splitlines(keepends=True)
    starts = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == begin]
    ends = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == end]
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise Problem(f"expected one marked Lean fragment for {declaration}")
    region = "".join(lines[starts[0] + 1 : ends[0]])
    if not re.match(rf"\s*def {re.escape(declaration)}(?=\s|\()", region):
        raise Problem(f"fragment must start with the Lean definition {declaration}")
    return region


def checks(cases):
    # Kernel reduction yields a Bool while avoiding generated tactic branches.
    return "".join(
        f'\n#reduce ("QEDUP_SCENARIO {i}", decide ({case["proposition"]}))\n'
        for i, (_, case) in enumerate(cases)
    )


def run_lean(command, path, program, cases, *, project=None):
    path.write_bytes(program)
    env = os.environ.copy()
    for key in ("LEAN_PATH", "LEAN_SRC_PATH"):
        env.pop(key, None)
    run = subprocess.run(
        [*command, "-DwarningAsError=true", str(path) if project else path.name],
        cwd=project or path.parent,
        check=False,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if run.returncode:
        diagnostic = (run.stdout + run.stderr).strip()
        raise Problem(f"{path.stem} scenario check failed:\n{diagnostic[-3200:]}")
    values = {}
    for line in run.stdout.splitlines():
        match = re.fullmatch(r'\("QEDUP_SCENARIO (\d+)", (true|false)\)', line)
        if not match:
            continue
        index = int(match[1])
        if index in values:
            raise Problem(f"{path.stem} scenario check returned duplicate case {index}")
        values[index] = match[2] == "true"
    if values.keys() != set(range(len(cases))):
        raise Problem(
            f"{path.stem} scenario check did not return exactly one result per case"
        )
    return {
        key: {"description": case["description"], "allowed": values[i]}
        for i, (key, case) in enumerate(cases)
    }


def run_suite(project, contract, suite_path, base, baseline_project=None):
    commit = (
        capture(
            ["git", "rev-parse", "--verify", "--end-of-options", base + "^{commit}"],
            project.root,
        )
        .decode()
        .strip()
    )

    def original(path):
        return capture(["git", "cat-file", "blob", f"{commit}:{path}"], project.root)

    def current(path):
        return inside(project.root, path).read_bytes()

    def reviewed(path):
        data = original(path)
        if current(path) != data:
            raise Problem(f"scenario suite input changed since baseline: {path}")
        return data

    suite_path = local_path(suite_path)
    suite_data = reviewed(suite_path)
    config = tomllib.loads(suite_data.decode())
    fragment_fields = {
        "contract",
        "source",
        "declaration",
        "harness",
        "lean_toolchain",
        "scenarios",
    }
    module_fields = {
        "contract",
        "source",
        "module",
        "build_script",
        "proofs",
        "scenarios",
    }
    module_mode = set(config) in (module_fields, module_fields | {"scope_module"})
    if not module_mode and set(config) != fragment_fields:
        raise Problem("invalid scenario suite fields")
    if module_mode != (baseline_project is not None):
        raise Problem(
            "a module scenario suite requires a separate --baseline-project checkout"
        )
    if config["contract"] != contract:
        raise Problem(f"scenario suite must declare {contract}")
    source = local_path(config["source"])
    rows = config["scenarios"]
    if not isinstance(rows, dict) or not rows:
        raise Problem("scenario suite requires at least one case")
    for key, row in rows.items():
        if (
            not re.fullmatch(r"[a-zA-Z0-9_-]+", key)
            or not isinstance(row, dict)
            or set(row) != {"description", "proposition"}
            or not all(
                isinstance(value, str) and value.strip() for value in row.values()
            )
        ):
            raise Problem(f"invalid scenario suite case: {key}")
    cases = sorted(rows.items())
    baseline, candidate = original(source), current(source)
    verification = checks(cases)
    common = {
        "base": commit,
        "source": source,
        "source_sha256": {"baseline": sha(baseline), "candidate": sha(candidate)},
        "suite": suite_path,
        "suite_sha256": sha(suite_data),
    }
    if module_mode:
        build_script = local_path(config["build_script"])
        pinned = {
            path: reviewed(path)
            for path in (
                build_script,
                "lean-toolchain",
                "lakefile.toml",
                "lake-manifest.json",
            )
        }
        if "scope_module" in config:
            scope_module = config["scope_module"]
            if not isinstance(scope_module, str) or not re.fullmatch(
                r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", scope_module
            ):
                raise Problem("invalid scenario scope module")
            scope_path = scope_module.replace(".", "/") + ".py"
            pinned[scope_path] = reviewed(scope_path)
        result = run_module_suite(
            project,
            baseline_project,
            source,
            baseline,
            candidate,
            commit,
            config,
            pinned,
            verification,
            cases,
            suite_path,
        )
        if current(suite_path) != suite_data or any(
            current(p) != raw for p, raw in pinned.items()
        ):
            raise Problem("scenario suite inputs changed during comparison")
        return {**common, **result}

    harness_path = local_path(config["harness"])
    declaration, version = config["declaration"], config["lean_toolchain"]
    if not isinstance(declaration, str) or not re.fullmatch(
        r"[A-Za-z_]\w*", declaration
    ):
        raise Problem("expected an unqualified Lean scenario definition name")
    if not isinstance(version, str) or not re.fullmatch(
        r"leanprover/lean4:v\d+\.\d+\.\d+(?:-rc\d+)?", version
    ):
        raise Problem("expected a pinned Lean release for the scenario suite")
    harness = reviewed(harness_path)
    marker = b"-- qedup:contract"
    harness_lines = harness.splitlines(keepends=True)
    locations = [
        i for i, line in enumerate(harness_lines) if line.rstrip(b"\r\n") == marker
    ]
    if len(locations) != 1:
        raise Problem("scenario harness needs one -- qedup:contract line")
    insertion = locations[0]
    before_region = b"".join(harness_lines[:insertion])
    after_region = b"".join(harness_lines[insertion + 1 :])
    old_region = contract_region(baseline, declaration)
    new_region = contract_region(candidate, declaration)
    command = [tool(project.cfg, "lean"), "+" + version]

    with tempfile.TemporaryDirectory(prefix="qedup-scenarios-") as directory:
        folder = Path(directory)
        before_program = (
            before_region + old_region.encode() + after_region + verification.encode()
        )
        after_program = (
            before_region + new_region.encode() + after_region + verification.encode()
        )
        before = run_lean(command, folder / "Baseline.lean", before_program, cases)
        after = run_lean(command, folder / "Candidate.lean", after_program, cases)
    if any(
        current(path) != raw
        for path, raw in (
            (suite_path, suite_data),
            (harness_path, harness),
            (source, candidate),
        )
    ):
        raise Problem("scenario suite inputs changed during Lean comparison")

    result = compare_scenarios(before, after, sha(before_program), sha(after_program))
    return {
        **result,
        "scope": "Lean-checked finite scenarios on a marked contract fragment",
        **common,
        "contract_region_changed": old_region != new_region,
        "harness_sha256": sha(harness),
        "lean_toolchain": version,
        "baseline_scenarios": before,
        "candidate_scenarios": after,
    }


def run_module_suite(
    project,
    baseline_root,
    source,
    baseline,
    candidate,
    commit,
    config,
    pinned,
    verification,
    cases,
    suite_path,
):
    module = config["module"]
    if (
        not isinstance(module, str)
        or not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", module)
        or source != module.replace(".", "/") + ".lean"
    ):
        raise Problem(
            "module suite requires a matching project-root Lean module and source"
        )
    proofs = config["proofs"]
    if not isinstance(proofs, dict) or not proofs:
        raise Problem("module suite requires registered proof pages")
    for prop, path in proofs.items():
        if not prop.strip() or not local_path(path).endswith(".lean"):
            raise Problem("invalid module suite proof registration")
        if not inside(project.root, path).is_file():
            raise Problem(f"registered proof page missing: {path}")

    baseline_root = baseline_root.resolve()

    def git(*args):
        return capture(["git", *args], baseline_root).decode().strip()

    if (
        baseline_root == project.root
        or git("rev-parse", "--show-toplevel") != str(baseline_root)
        or git("rev-parse", "HEAD") != commit
        or git("status", "--porcelain")
    ):
        raise Problem("expected a separate clean checkout at the exact Git baseline")
    if any(
        inside(baseline_root, path).read_bytes() != raw
        for path, raw in {source: baseline, **pinned}.items()
    ):
        raise Problem(
            "module scenario baseline inputs do not match the reviewed commit"
        )

    def candidate_inputs():
        changed = capture(
            ["git", "diff", "--no-renames", "--name-only", "-z", commit, "--"], project.root
        ).split(b"\0")
        paths = {os.fsdecode(path) for path in changed if path}
        untracked = capture(
            ["git", "ls-files", "-z", "--others", "--exclude-standard"], project.root
        )
        if untracked:
            raise Problem("scenario comparison requires original PR acceptance for untracked inputs")
        if scope_module := config.get("scope_module"):
            plan = json.loads(capture(
                [sys.executable, "-m", scope_module, "--base", commit,
                 "--suite", suite_path, "--json-plan"],
                project.root,
            ))
            if plan["fallback"] or set(plan["affected_inputs"]) != paths or (
                paths and set(plan["lean"]) != set(proofs.values())
            ):
                raise Problem("scenario comparison requires original PR acceptance for unresolved inputs")
        elif paths - {source}:
            raise Problem("module scenario suite requires a contract-only diff")
        return {path: sha(inside(project.root, path).read_bytes()) for path in sorted(paths)}

    inputs = candidate_inputs()

    program = (f"import {module}\n" + verification).encode()
    lake = [tool(project.cfg, "lake"), "env", "lean"]
    observations = []
    with tempfile.TemporaryDirectory(prefix="qedup-module-scenarios-") as directory:
        for label, root in (("Baseline", baseline_root), ("Candidate", project.root)):
            try:
                capture(["bash", config["build_script"], module], root)
            except Problem as exc:
                raise Problem(f"{label} module build failed: {exc}") from exc
            observations.append(
                run_lean(
                    lake,
                    Path(directory) / f"{label}.lean",
                    program,
                    cases,
                    project=root,
                )
            )
    if (
        candidate_inputs() != inputs
        or git("status", "--porcelain")
        or inside(project.root, source).read_bytes() != candidate
    ):
        raise Problem("module scenario sources changed during Lean comparison")
    before, after = observations
    return {
        **compare_scenarios(before, after, sha(baseline), sha(candidate)),
        "scope": "Lean-checked finite scenarios importing the project module",
        "lean_module": module,
        "lean_toolchain": pinned["lean-toolchain"].decode().strip(),
        "build_script": config["build_script"],
        "program_sha256": sha(program),
        "contract_region_changed": bool(inputs),
        "affected_inputs": inputs,
        "registered_proofs": proofs,
        "baseline_scenarios": before,
        "candidate_scenarios": after,
    }
