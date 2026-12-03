"""Group the exact coverage inventory change for human review."""

import difflib
import json
from pathlib import PurePosixPath

from .core import capture, inside


def category(kind, subject):
    if kind == "approved-source":
        filename = subject.rsplit(" ", 1)[0]
        if (
            PurePosixPath(filename).suffix == ".lean"
            and PurePosixPath(filename).name != "lakefile.lean"
        ):
            return "reviewed_lean"
        return "build_inputs"
    if kind in {"boundary", "property-contracts"}:
        return "declared_contracts"
    if kind in {"property-site", "property-uses", "property-roots", "root"}:
        return "production_bindings"
    return "coverage"


def changes(added, removed, paths=(), inventory=()):
    properties = {}
    registered_sites = {}
    for entry in inventory:
        unit, kind, value = entry.split(" | ", 2)
        if kind == "property":
            properties.setdefault(unit, set()).add(value.split()[0])
        if kind == "property-site":
            pid, declaration = value.split(" ", 1)
            site = json.loads(declaration)
            registered_sites.setdefault(site["source"], set()).add(
                f"{unit}#{pid}/{site['id']}"
            )
    groups = {}
    for action, rows in (("added", added), ("removed", removed)):
        for entry in rows:
            unit, kind, value = entry.split(" | ", 2)
            group = category(kind, value)
            # Source digests can be paired even if the path contains whitespace.
            name, detail = (
                value.rsplit(" ", 1) if kind == "approved-source" else (value, None)
            )
            item = groups.setdefault((group, unit, kind, name), {})
            item[action] = detail
    result = {}
    for (group, unit, kind, name), sides in sorted(groups.items()):
        row = {
            "unit": unit,
            "kind": kind,
            "subject": name,
            "action": "changed" if len(sides) == 2 else next(iter(sides)),
        }
        if kind == "property" or kind.startswith("property-"):
            row["declared_property"] = name.split()[0]
        if kind == "approved-source":
            row["unit_properties_to_review"] = sorted(properties.get(unit, ()))
            row.update(
                {
                    k: v
                    for k, v in (
                        ("before", sides.get("removed")),
                        ("after", sides.get("added")),
                    )
                    if v
                }
            )
        result.setdefault(group, []).append(row)
    for path in paths:
        if PurePosixPath(path).suffix == ".rs":
            result.setdefault("rust_source_files", []).append(
                {
                    "subject": path,
                    "action": "in_diff",
                    "registered_sites_in_file": sorted(registered_sites.get(path, ())),
                }
            )
    return result


def add_statement_previews(groups, project, base):
    """Bound git reads and diff cost; paths and full digests remain available."""
    rows = groups.get("reviewed_lean", [])
    paths = sorted(
        {row["subject"] for row in rows if row["action"] == "changed"},
        key=lambda n: (PurePosixPath(n).name != "Approved.lean", n),
    )
    previews = {}
    for name in paths[:6]:
        obj = base + ":" + name
        limit = 64 * 1024
        path = inside(project.root, name)
        if path.stat().st_size > limit:
            continue
        if int(capture(["git", "cat-file", "-s", obj], project.root)) > limit:
            continue
        previous = capture(["git", "cat-file", "blob", obj], project.root)
        current = path.read_bytes()
        diff = difflib.unified_diff(
            previous.decode().splitlines(),
            current.decode().splitlines(),
            n=0,
            lineterm="",
        )
        excerpt = []
        for i, line in enumerate(diff):
            if i < 2:
                continue
            if len(excerpt) == 8:
                excerpt.append("…")
                break
            excerpt.append(line[:240] + ("…" if len(line) > 240 else ""))
        previews[name] = excerpt
    for row in rows:
        if row["action"] == "changed" and row["subject"] in previews:
            row["diff_preview"] = previews[row["subject"]]


def lines(groups):
    labels = {
        "declared_contracts": "Declared contracts and boundaries",
        "production_bindings": "Rust roots, call sites and proof dependencies",
        "reviewed_lean": "Reviewed Lean sources (statement, model or import)",
        "rust_source_files": "Rust source paths in Git diff",
        "build_inputs": "Extraction and build inputs",
        "coverage": "Coverage declarations",
    }
    output = []
    for group, label in labels.items():
        if entries := groups.get(group):
            output.append(label)
            seen_units = set()
            for row in entries:
                if (
                    row.get("unit_properties_to_review")
                    and row["unit"] not in seen_units
                ):
                    seen_units.add(row["unit"])
                    output.append(
                        "  shared inputs of "
                        + row["unit"]
                        + " ("
                        + ", ".join(row["unit_properties_to_review"])
                        + ")"
                    )
                unit = row.get("unit", "")
                output.append(f"  {row['action']}  {unit}  {row['subject']}")
                output.extend(
                    "    site in file  " + site
                    for site in row.get("registered_sites_in_file", [])
                )
                output.extend("    " + line for line in row.get("diff_preview", []))
    return output
