"""Render a bounded first read of a verification receipt, without changing its verdict."""

import re
import shlex
from collections import Counter

from .core import Problem


def brief(values, limit=4):
    items = list(dict.fromkeys(values))
    shown = ", ".join(" ".join(v.split())[:180] for v in items[:limit])
    return shown + (f" (+{len(items) - limit} more)" if len(items) > limit else "")


def diagnostic(reason):
    if not reason:
        return ""
    # Drop the compiler invocation and temporary absolute paths from this preview.
    # The report keeps the complete original log location and diagnostic.
    if "error: " in reason:
        reason = reason.split("error: ", 1)[1]
        reason = re.split(
            r"\n[^\n]*\.lean:\d+:\d+: (?:error|warning):", reason, maxsplit=1
        )[0]
    return " ".join(reason.split())[:500]


def property_rows(report):
    for unit in report.get("units", []):
        for row in unit.get("properties", []):
            yield unit["unit"] + "#" + row["id"], row


def property_report(report, key):
    for name, row in property_rows(report):
        if key == name:
            return {"unit": key.rsplit("#", 1)[0], "properties": [row]}
    raise Problem("no recorded property result for " + key)


def render(report):
    status = report.get("status", "unknown")
    mode = report.get("mode")
    lines = [status + (f" ({mode})" if mode else "")]
    if candidate := report.get("candidate"):
        dirty = " dirty" if candidate.get("dirty") else ""
        lines.append(
            f"base {report['base'][:12]}  candidate {candidate['head'][:12]}{dirty}  workspace {candidate.get('workspace', 'unknown')[:12]}"
        )
    elif not mode and report.get("error"):
        lines.append(diagnostic(report["error"]))
        return "\n".join(lines)

    coverage = report.get("coverage", {})
    paths = [
        p
        for u in report.get("selection", [])
        for p in u.get("reason", [])
        if not p.startswith("prerequisite:")
    ]
    paths.extend(coverage.get("definition_inputs_changed", []))
    if paths:
        lines.append("Changed  " + brief(paths))
    groups = coverage.get("review_groups", {})
    required = coverage.get("approval") == "required"
    if required or coverage.get("token"):
        lines.append("Coverage review  " + coverage["approval"])
        for row in groups.get("reviewed_lean", [])[:2]:
            diff = [
                line
                for line in row.get("diff_preview", [])
                if line.startswith(("+", "-"))
            ]
            if diff:
                lines.append("  " + row["subject"] + "  " + brief(diff, 4))
        if removed := coverage.get("removed"):
            lost = [x for x in removed if " | approved-source | " not in x]
            if lost:
                lines.append("Removed declarations  " + brief(lost, 2))

    rows = list(property_rows(report))
    selected = {
        u["unit"] for u in report.get("selection", []) if u.get("action") == "check"
    }
    # Show failures first, then properties in units selected by the plan.
    ordered = sorted(
        rows,
        key=lambda entry: (
            entry[1]["status"] == "checked",
            entry[0].rsplit("#", 1)[0] not in selected,
        ),
    )
    if ordered:
        counts = Counter(row["status"] for _, row in rows)
        lines.append(
            "Properties  "
            + ", ".join(f"{count} {state}" for state, count in sorted(counts.items()))
        )
        for name, row in ordered[:4]:
            lines.append("  " + row["status"] + "  " + name)
        if len(ordered) > 4:
            lines.append(f"  +{len(ordered) - 4} more in report")
    elif required:
        affected = [
            r.get("declared_property") for entries in groups.values() for r in entries
        ]
        affected += [
            p
            for entries in groups.values()
            for r in entries
            for p in r.get("unit_properties_to_review", [])
        ]
        if names := brief(filter(None, affected)):
            lines.append("Properties to review (not run)  " + names)

    legacy = [u for u in report.get("units", []) if not u.get("properties")]
    if legacy:
        lines.append(
            "Units  "
            + brief(
                u["unit"]
                + " "
                + u["status"]
                + (
                    " " + u["proof"]["theorem"]
                    if u.get("proof", {}).get("theorem")
                    else ""
                )
                for u in legacy
            )
        )

    stages = [s for u in report.get("units", []) for s in u.get("stages", [])]
    reused = [s["stage"] for s in stages if s["action"] == "reuse"]
    if stages or required:
        runs = sum(s["action"] == "run" for s in stages)
        lines.append(
            f"Evidence  {runs} stages run, {len(reused)} reused"
            + (" (" + brief(reused) + ")" if reused else "")
        )
    issues = [
        diagnostic(row.get("reason"))
        for _, row in ordered
        if row["status"] != "checked"
    ]
    issues.extend(
        diagnostic(reason)
        for reason in [report.get("error"), *report.get("gaps", [])]
        if reason
    )
    issues.extend(diagnostic(gap) for unit in legacy for gap in unit.get("gaps", []))
    if note := report.get("pin_skipped"):
        issues.append("baseline pin skipped: " + diagnostic(note))
    for issue in list(dict.fromkeys(filter(None, issues)))[:2]:
        lines.append("Open  " + issue)
    if required:
        lines.append("Next  inspect the coverage changes before approving")
    elif nxt := report.get("next"):
        lines.append("Next  " + nxt)
    if run := report.get("started_ns"):
        cmd = f"qedup report --run {run}"
        if ordered and ordered[0][1]["status"] != "checked":
            lines.append(
                "Property evidence  "
                + cmd
                + " --property "
                + shlex.quote(ordered[0][0])
            )
        lines.append("Full receipt  " + cmd + " --json")
    return "\n".join(lines)
