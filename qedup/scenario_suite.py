"""Compare a reviewed finite suite against two self-contained Lean fragments."""

import hashlib
import os
import re
import subprocess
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
    pages = []
    for i, (_, case) in enumerate(cases):
        prop = f"({case['proposition']})"
        pages.append(f"""
example : {prop} ∨ ¬ {prop} := by
  first
  | have h : {prop} := by decide
    trace "QEDUP_SCENARIO {i} true"
    exact Or.inl h
  | have h : ¬ {prop} := by decide
    trace "QEDUP_SCENARIO {i} false"
    exact Or.inr h
""")
    return "".join(pages)


def run_lean(command, path, program, cases):
    path.write_bytes(program)
    env = os.environ.copy()
    for key in ("LEAN_PATH", "LEAN_SRC_PATH"):
        env.pop(key, None)
    run = subprocess.run(
        [*command, "-DwarningAsError=true", path.name],
        cwd=path.parent,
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
        match = re.fullmatch(r"QEDUP_SCENARIO (\d+) (true|false)", line)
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


def run_suite(project, contract, suite_path, base):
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
    if set(config) != {
        "contract",
        "source",
        "declaration",
        "harness",
        "lean_toolchain",
        "scenarios",
    }:
        raise Problem("invalid scenario suite fields")
    if config["contract"] != contract:
        raise Problem(f"scenario suite must declare {contract}")
    source = local_path(config["source"])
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
    baseline, candidate = original(source), current(source)
    old_region = contract_region(baseline, declaration)
    new_region = contract_region(candidate, declaration)
    verification = checks(cases)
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
        "base": commit,
        "source": source,
        "source_sha256": {"baseline": sha(baseline), "candidate": sha(candidate)},
        "contract_region_changed": old_region != new_region,
        "suite": suite_path,
        "suite_sha256": sha(suite_data),
        "harness_sha256": sha(harness),
        "lean_toolchain": version,
        "baseline_scenarios": before,
        "candidate_scenarios": after,
    }
