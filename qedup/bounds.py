"""Inspect declarations and previously observed verification results without executing tools."""

import json
import time

from .core import Problem, save_json
from .plan import unit_config
from .verification import last_verification


def site_declaration(site):
    missing = [
        key
        for key in ("caller", "callee", "obligation", "evidence")
        if not (site.get(key) or (key == "evidence" and site.get("lemma")))
    ]
    if not missing:
        return {**site, "status": "declared"}
    status = "missing_binding" if site.get("evidence") else "missing_evidence"
    return {**site, "status": status, "reason": "missing " + ", ".join(missing)}


def declarations(project, selected=None):
    units = project.units()
    if selected is not None:
        if selected not in units:
            raise Problem(f"no configured unit: {selected}")
        units = [selected]
    rows = []
    for uid in units:
        cfg = unit_config(project, uid)
        properties = []
        for entry in cfg.get("property", []):
            sites = [site_declaration(site) for site in entry.get("sites", [])]
            properties.append({**entry, "sites": sites, "status": "declared"})
        rows.append(
            {
                "unit": uid,
                "properties": properties,
                "approved_source": str(
                    (project.unitdir(uid) / "Approved.lean").relative_to(project.root)
                )
                if properties
                else None,
                "boundaries": cfg.get("boundary", []),
                "legacy_proof": cfg.get("proof"),
            }
        )
    return rows


def query(project, selected=None):
    rows = declarations(project, selected)
    path = project.cache / "last-unit-check.json"
    previous_check = json.loads(path.read_bytes()) if path.is_file() else None
    return {
        "units": rows,
        "historical_verification": historical(last_verification(project), selected),
        "historical_check": historical(previous_check, selected),
    }


def historical(previous, selected):
    if not previous:
        return None
    return {
        "historical": True,
        "base": previous.get("base"),
        "candidate": previous.get("candidate"),
        "status": previous["status"],
        "error": previous.get("error"),
        "finished_ns": previous.get("finished_ns"),
        "units": [
            {
                "unit": unit["unit"],
                "properties": unit.get("properties", []),
                "status": unit.get("status"),
            }
            for unit in previous.get("units", [])
            if selected is None or selected == unit["unit"]
        ],
    }


def record_check(project, unit, status, result=None, error=None):
    """Diagnostics only. The caller owns the same lock as verify."""
    result = result or {}
    origin = result.get("provenance", {})
    record = {
        "target": unit,
        "status": status,
        "candidate": {
            "head": origin.get("head", "unknown"),
            "workspace": origin.get("workspace_inputs", "unknown"),
        },
        "units": [
            {
                "unit": row["unit"],
                "properties": row.get("properties", []),
                "status": row["status"],
            }
            for row in result.get("units", [])
        ],
    }
    if status != "started":
        record["finished_ns"] = time.time_ns()
    if error:
        record["error"] = str(error)
    save_json(project.cache / "last-unit-check.json", record)


def scope_lines(scope):
    lines = ["    audited scope  " + scope["declaration"]]
    if scope.get("doc"):
        lines.append("      author note  " + scope["doc"])
    if not scope["binders"]:
        lines.append("      no explicit inputs or premises at this level")
    for b in scope["binders"]:
        lines.append(f"      {b['role']}  [{b['path']}] {b['name']} : {b['type']}")
    return lines


def property_lines(properties):
    lines = []
    for row in properties:
        lines.append(f"  {row['id']}  {row['status']}")
        if statement := row.get("statement"):
            lines.append("    statement  " + statement)
        for contract in row.get("contract_details", []):
            lines.append(
                f"    audited contract  {contract['declaration']} : {contract['type']}"
            )
            if contract.get("definition"):
                lines.append("      definition  " + contract["definition"])
        for boundary in row.get("external_boundaries", []):
            lines.append(
                f"    external boundary  {boundary['symbol']} -> {boundary['contract']}"
            )
        for scope in row.get("scope", []):
            lines.extend(scope_lines(scope))
        if actual := row.get("statement_type"):
            lines.append("    approved proposition  " + actual)
        for field, label in (
            ("roots", "root"),
            ("contracts", "contract"),
            ("uses", "uses"),
        ):
            lines.extend(f"    {label}  {value}" for value in row.get(field, []))
        for site in row.get("sites", []):
            lines.append(
                f"    site {site['id']}  {site.get('status', 'unverified')}  {site['source']}"
            )
            lines.append("      premise  " + site["premise"])
            for field in ("caller", "callee", "obligation", "evidence"):
                value = site.get(field) or (
                    site.get("lemma") if field == "evidence" else None
                )
                lines.append(f"      {field}  {value or 'missing'}")
            if site.get("opaque_external"):
                lines.append(
                    "      external implementation outside extraction  "
                    + site["callee"]
                )
            if site.get("reason"):
                lines.append("      " + site["reason"])
        if row.get("reason"):
            lines.append("    " + row["reason"])
    return lines


def unit_lines(unit):
    lines = [
        f"  opaque boundary  {symbol} -> {contract}"
        for symbol, contract in unit.get("assumptions", {}).items()
    ]
    return lines + property_lines(unit.get("properties", []))


def declaration_lines(units):
    lines = []
    for unit in units:
        lines.append(unit["unit"])
        if source := unit.get("approved_source"):
            lines.append("  approved statement source  " + source)
        for boundary in unit.get("boundaries", []):
            lines.append(
                f"  opaque boundary  {boundary['symbol']} -> {boundary['contract']}"
            )
        if legacy := unit.get("legacy_proof"):
            lines.append("  legacy theorem  " + legacy.get("theorem", "(unconfigured)"))
        lines.extend(property_lines(unit.get("properties", [])))
    return lines


def format_bounds(result):
    lines = ["Current declarations", *declaration_lines(result["units"])]
    for label, previous in (
        ("Historical verification", result["historical_verification"]),
        ("Historical unit check", result["historical_check"]),
    ):
        if previous is None:
            continue
        candidate = previous.get("candidate") or {}
        lines.extend(
            [
                "",
                label
                + "  "
                + previous["status"]
                + "  commit "
                + candidate.get("head", "unknown")
                + "  workspace "
                + candidate.get("workspace", "unknown"),
            ]
        )
        for unit in previous["units"]:
            lines.append(f"{unit['unit']}  {unit['status']}")
            lines.extend(property_lines(unit["properties"]))
        if previous.get("error"):
            lines.append(previous["error"])
    if not result["historical_verification"] and not result["historical_check"]:
        lines.append("No saved verification results.")
    return "\n".join(lines)
