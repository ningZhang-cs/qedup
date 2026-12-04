"""Diagnostic reverse indexes for declared contracts and Rust call candidates."""

import hashlib
import json
import re
from collections import Counter, defaultdict, deque
from pathlib import PurePosixPath

from . import properties
from .core import Problem, capture


def contract_dependents(units, contract):
    direct, consumers, entries = set(), defaultdict(set), {}
    for unit in units:
        uid = unit["unit"]
        for row in unit["properties"]:
            ref = f"{uid}#{row['id']}"
            entries[ref] = row
            if contract in row.get("contracts", []):
                direct.add(ref)
            for provider in properties.references(row):
                consumers[provider].add(ref)
        if unit["legacy_proof"] and any(
            b["contract"] == contract for b in unit["boundaries"]
        ):
            direct.add(uid)

    affected = set(direct)
    pending = deque(sorted(direct))
    while pending:
        for consumer in consumers[pending.popleft()] - affected:
            affected.add(consumer)
            pending.append(consumer)
    return [
        {
            "property": ref,
            "relation": "direct" if ref in direct else "transitive",
            "sites": entries.get(ref, {}).get("sites", []),
        }
        for ref in sorted(affected)
    ]


def read_export(path):
    raw = path.read_bytes()
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise Problem(f"expected a JSON object: {path}")
    return data, hashlib.sha256(raw).hexdigest()


def probe_calls(project, path, callee, dependents):
    index, sha = read_export(path)
    tool, origin = index.get("tool"), index.get("source")
    if (
        index.get("schema") != "probe-rust/extract"
        or not re.fullmatch(r"[23]\.\d+", str(index.get("schema-version")))
        or not isinstance(tool, dict)
        or tool.get("name") != "probe-rust"
        or not isinstance(origin, dict)
        or not isinstance(index.get("data"), dict)
    ):
        raise Problem("expected a probe-rust/extract schema 2.x or 3.x export")

    head = capture(["git", "rev-parse", "HEAD"], project.root).decode().strip()
    commit = origin.get("commit")
    if commit != head:
        raise Problem(f"probe-rust index commit {commit!r} does not match HEAD {head}")
    rust_inputs = [
        "*.rs",
        "Cargo.toml",
        "Cargo.lock",
        "rust-toolchain*",
        ".cargo/config*",
    ]
    modified = capture(
        ["git", "diff", "--name-only", "-z", head, "--", *rust_inputs], project.root
    )
    untracked = capture(
        ["git", "ls-files", "--others", "--exclude-standard", "-z", "--", *rust_inputs],
        project.root,
    )
    if modified or untracked:
        raise Problem(
            "probe-rust index requires a clean Rust source and Cargo snapshot"
        )
    package_path = PurePosixPath(origin.get("package-path") or ".")
    if package_path.is_absolute() or ".." in package_path.parts:
        raise Problem("invalid probe-rust package path")
    atoms = index["data"]
    target = atoms.get(callee)
    if not isinstance(target, dict):
        raise Problem(f"callee missing from probe-rust index: {callee}")

    bindings = defaultdict(list)
    for row in dependents:
        for site in row["sites"]:
            if probe := site.get("probe"):
                key = (site["source"], probe["caller"], probe["callee"], probe["line"])
                bindings[key].append({"property": row["property"], **site})

    rows = []
    for caller, atom in atoms.items():
        if not isinstance(atom, dict):
            raise Problem(f"invalid probe-rust atom: {caller}")
        if atom.get("language") != "rust" or not atom.get("code-path"):
            continue
        if callee not in atom.get("dependencies", []):
            continue
        source = atom["code-path"]
        rel = PurePosixPath(source)
        if rel.is_absolute() or ".." in rel.parts or rel.suffix != ".rs":
            raise Problem(f"invalid Rust source path in probe-rust index: {source}")
        source = (package_path / rel).as_posix()
        lines = [
            loc["line"]
            for loc in atom.get("dependencies-with-locations", [])
            if loc.get("code-name") == callee
        ]
        if any(type(line) is not int or line < 1 for line in lines):
            raise Problem(f"invalid call line in probe-rust index: {caller}")
        counts = Counter(lines)
        for line in sorted(counts) or [None]:
            sites = bindings[(source, caller, callee, line)]
            if line is None:
                status = "missing_location"
            elif counts[line] > 1:
                status = "ambiguous_location"
                sites = []
            elif not sites:
                status = "missing_site_binding"
            elif any(site["status"] != "declared" for site in sites):
                status = "missing_evidence"
            else:
                status = "bound_declaration"
            rows.append(
                {
                    "caller": caller,
                    "source": source,
                    "line": line,
                    "status": status,
                    "sites": sites,
                }
            )
    return {
        "callee": callee,
        "commit": commit,
        "index_sha256": sha,
        "tool_version": tool.get("version"),
        "scope": "indexed candidates; use a fresh export from the selected Rust build",
        "calls": sorted(
            rows, key=lambda row: (row["source"], row["line"] or 0, row["caller"])
        ),
    }


def scenario_delta(contract, paths):
    """Compare finite observations; unknown or removed scenarios remain unclassified."""
    observations = []
    for path in paths:
        report, sha = read_export(path)
        rows = report.get("scenarios")
        if report.get("contract") != contract or not isinstance(rows, dict):
            raise Problem(f"expected scenarios for {contract}: {path}")
        for key, row in rows.items():
            if (
                not key
                or not isinstance(row, dict)
                or not isinstance(row.get("description"), str)
                or not row["description"].strip()
                or type(row.get("allowed")) is not bool
            ):
                raise Problem(f"invalid scenario {key!r}: {path}")
        observations.append((rows, sha))
    (before, before_sha), (after, after_sha) = observations
    return compare_scenarios(before, after, before_sha, after_sha)


def compare_scenarios(before, after, before_sha, after_sha):

    lost, gained, incomparable = [], [], []
    for key in sorted(before.keys() | after.keys()):
        old, new = before.get(key), after.get(key)
        if old is None or new is None or old["description"] != new["description"]:
            incomparable.append(key)
        elif old["allowed"] != new["allowed"]:
            (lost if old["allowed"] else gained).append(
                {"id": key, "description": old["description"]}
            )
    return {
        "scope": "supplied finite scenarios",
        "baseline_sha256": before_sha,
        "candidate_sha256": after_sha,
        "newly_excluded": lost,
        "newly_allowed": gained,
        "incomparable": incomparable,
    }
