"""Agent and human entry point."""

import argparse
import json
import subprocess
from pathlib import Path

from . import bounds, handoff, review
from .backend import check
from .core import Problem, Project, lock
from .discovery import discover, scaffold
from .plan import affected, unit_config, unit_graph
from .resources import BudgetUnavailable, storage
from .skillpack_io import skills
from .verification import last_verification, verify_pr


def display(result, *, details=False):
    if result["command"] == "report" and "receipt" in result:
        receipt = result["receipt"]
        heading = f"Saved verification  {receipt.get('status')}  run {receipt.get('started_ns')}"
        if result.get("property"):
            candidate = receipt.get("candidate", {})
            heading += f"  candidate {candidate.get('head', 'unknown')[:12]}  workspace {candidate.get('workspace', 'unknown')[:12]}"
            return "\n".join(
                [heading, result["property"], *bounds.unit_lines(result["unit"])]
            )
        return (
            heading + "\n" + display({**receipt, "command": "verify"}, details=details)
        )
    if result["command"] == "verify":
        if not details:
            return handoff.render(result)
        lines = [f"{result['status']}  ({result['mode']})"] if "mode" in result else []
        if "candidate" in result:
            lines.append(
                f"base {result['base'][:12]}   candidate {result['candidate']['head'][:12]}"
            )
        lines.extend(review.lines(result.get("coverage", {}).get("review_groups", {})))
        for unit in result.get("units", []):
            actions = ", ".join(
                f"{stage['stage']}={stage['action']}" for stage in unit["stages"]
            )
            lines.append(f"{unit['unit']}  {unit['status']}  {actions}")
            lines.extend(bounds.unit_lines(unit))
        if "declarations" in result:
            lines.extend(
                [
                    "Current declarations",
                    *bounds.declaration_lines(result["declarations"]),
                ]
            )
        lines.extend(result.get("gaps", []))
        lines.extend(result[k] for k in ("error", "next") if k in result)
        return "\n".join(lines)
    if "error" in result:
        return result["error"]
    if result["command"] == "bounds":
        return bounds.format_bounds(result)
    if "plan" in result:
        return "\n".join(
            [
                f"{r['action']:9} {r['unit']}  {', '.join(r['reason'])}"
                for r in result["plan"]
            ]
            + result["gaps"]
        )
    if result["command"] == "discover":
        return "\n".join(
            [f"{r['unit']}  {r['source']}" for r in result["units"]] + result["gaps"]
        )
    if result["command"] == "check":
        lines = []
        for unit in result["units"]:
            lines.append(unit["unit"] + "  " + unit["status"])
            lines.extend(
                f"  {s['action']:5} {s['stage']}  {s['elapsed_s']:.3f}s  {s['evidence']}"
                for s in unit["stages"]
            )
            lines.extend(bounds.unit_lines(unit))
            lines.extend(unit.get("gaps", []))
        lines.extend(result.get("gaps", []))
        return "\n".join(lines)
    return json.dumps(result, ensure_ascii=False, indent=2)


def positive(text):
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="qedup", description="Discover, scaffold and verify Rust/Lean units"
    )
    parser.add_argument("--version", action="version", version="qedup 0.3.0")
    cmds = parser.add_subparsers(dest="cmd", required=True)
    for name in (
        "discover",
        "init",
        "explain",
        "affected",
        "check",
        "verify",
        "report",
        "bounds",
    ):
        sub = cmds.add_parser(name)
        sub.add_argument("--json", action="store_true")
        sub.add_argument("--project", type=Path, default=Path.cwd())
        if name in ("verify", "report"):
            sub.add_argument(
                "--details",
                action="store_true",
                help="include individual scopes and stage actions",
            )
        if name == "report":
            sub.add_argument(
                "--run", type=int, help="require the original verification run ID"
            )
            sub.add_argument(
                "--property", metavar="UNIT#ID", help="read one recorded property"
            )
        if name in ("init", "explain", "check"):
            sub.add_argument("unit")
        if name == "bounds":
            sub.add_argument(
                "unit", nargs="?", help="optional unit id, defaults to all units"
            )
            sub.add_argument(
                "--contract", help="reverse lookup by exact Lean contract name"
            )
            sub.add_argument(
                "--baseline-project",
                type=Path,
                help="prepared checkout for a project module suite",
            )
            sub.add_argument("--call-index", type=Path, help="probe-rust extract JSON")
            sub.add_argument(
                "--base", help="Git baseline for the reviewed Lean scenario suite"
            )
            sub.add_argument(
                "--scenario-suite", help="repository-relative scenario suite TOML"
            )
            sub.add_argument("--callee", help="exact probe-rust callee code-name")
            sub.add_argument(
                "--cases",
                type=Path,
                nargs=2,
                metavar=("BASELINE", "CANDIDATE"),
                help="compare finite contract scenario observations",
            )
        if name == "init":
            sub.add_argument("--dry-run", action="store_true")
        if name in ("affected", "verify"):
            sub.add_argument("--base", required=True)
        if name == "check":
            sub.add_argument("--jobs", type=positive, default=1)
        if name == "verify":
            sub.add_argument(
                "--jobs", type=positive, default=1, help="threads per running unit"
            )
            sub.add_argument(
                "--workers", type=positive, default=1, help="maximum concurrent units"
            )
            sub.add_argument(
                "--memory-mib", type=positive, help="total scheduling budget"
            )
            sub.add_argument(
                "--full", action="store_true", help="execute all qedup stages"
            )
            sub.add_argument(
                "--pin",
                action="store_true",
                help="retain evidence for the clean candidate commit",
            )
            sub.add_argument(
                "--baseline-manifest",
                metavar="SHA256",
                help="use this exact pinned baseline manifest",
            )
            sub.add_argument(
                "--accept-coverage",
                metavar="TOKEN",
                help="acknowledge the exact reported coverage change",
            )
    cache = cmds.add_parser(
        "cache", help="inspect and reclaim local verification storage"
    )
    modes = cache.add_subparsers(dest="cache_action", required=True)
    for action in ("stats", "gc"):
        m = modes.add_parser(action)
        m.add_argument("--project", type=Path, default=Path.cwd())
        m.add_argument("--json", action="store_true")
        if action == "gc":
            m.add_argument("--target-mib", type=int, required=True)
            m.add_argument(
                "--apply", action="store_true", help="apply the proposed removal"
            )
    pack = cmds.add_parser("skills", help="list or install the bundled agent skills")
    pack.add_argument("--install", type=Path, metavar="DIRECTORY")
    pack.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    result = {"schema_version": 2 if args.cmd == "verify" else 1, "command": args.cmd}
    rc = 0
    try:
        if args.cmd == "skills":
            result.update(skills(args.install))
            print(
                json.dumps(result, ensure_ascii=False, indent=None if args.json else 2)
            )
            return 0
        project = Project(args.project)
        if args.cmd == "verify":
            result.update(
                verify_pr(
                    project,
                    args.base,
                    jobs=args.jobs,
                    workers=args.workers,
                    memory_mib=args.memory_mib,
                    full=args.full,
                    pin=args.pin,
                    accept_coverage=args.accept_coverage,
                    baseline_manifest=args.baseline_manifest,
                )
            )
            rc = {"passed": 0, "failed": 1, "incomplete": 2}[result["status"]]
            if not result["units"]:
                result["declarations"] = bounds.declarations(project)
        elif args.cmd == "report":
            receipt = last_verification(project)
            if not receipt:
                raise Problem("no saved verification in this workspace")
            if args.run is not None and receipt.get("started_ns") != args.run:
                raise Problem(
                    "the saved verification has been replaced; requested run is unavailable"
                )
            if args.property:
                unit = handoff.property_report(receipt, args.property)
                receipt = {
                    k: receipt[k]
                    for k in (
                        "candidate",
                        "base",
                        "status",
                        "started_ns",
                        "finished_ns",
                    )
                    if k in receipt
                }
                result.update(property=args.property, unit=unit)
            result.update(historical=True, receipt=receipt)
        elif args.cmd == "bounds":
            result.update(
                bounds.query(
                    project,
                    args.unit,
                    contract=args.contract,
                    call_index=args.call_index,
                    callee=args.callee,
                    cases=args.cases,
                    scenario_suite=args.scenario_suite,
                    base=args.base,
                    baseline_project=args.baseline_project,
                )
            )
        elif args.cmd == "cache":
            target = getattr(args, "target_mib", None)
            if target is not None and target < 0:
                raise Problem("--target-mib must be nonnegative")
            result.update(
                storage(
                    project,
                    target_bytes=None if target is None else target * 1024**2,
                    apply=getattr(args, "apply", False),
                )
            )
            if result.get("target_met") is False:
                rc = 2
        elif args.cmd == "discover":
            rows, gaps = discover(project)
            result.update(units=list(rows.values()), gaps=gaps)
            if gaps:
                rc = 2
        elif args.cmd == "init":
            result.update(scaffold(project, args.unit, args.dry_run))
        elif args.cmd == "explain":
            if args.unit not in project.units():
                raise Problem("no configured unit: " + args.unit)
            folder = project.cache / "units" / project.lean_name(args.unit)
            evidence = []
            for p in sorted(folder.glob("*/receipt.json")):
                r = json.loads(p.read_bytes())
                evidence.append(
                    {
                        "stage": p.parent.name,
                        "key": r["key"],
                        "detail": r["detail"],
                        "historical": True,
                    }
                )
            cfg = unit_config(project, args.unit)
            previous = last_verification(project)
            if previous:
                result["pr_verification"] = {
                    "historical": True,
                    "status": previous["status"],
                    "base": previous.get("base"),
                    "candidate": previous.get("candidate"),
                    "stages": next(
                        (
                            unit["stages"]
                            for unit in previous.get("units", [])
                            if unit["unit"] == args.unit
                        ),
                        [],
                    ),
                }
            result.update(
                unit=args.unit,
                variant=project.variant(),
                configuration=cfg,
                evidence=evidence,
                requires=unit_graph(project)[args.unit],
                gaps=[]
                if cfg.get("property") or cfg.get("proof", {}).get("theorem")
                else ["refinement theorem not configured"],
            )
        elif args.cmd == "affected":
            result.update(affected(project, args.base))
            if result["gaps"]:
                rc = 2
        else:
            with lock(project.cache / "check.lock"):
                bounds.record_check(project, args.unit, "started")
                try:
                    result.update(check(project, args.unit, args.jobs))
                except BudgetUnavailable as exc:
                    bounds.record_check(project, args.unit, "incomplete", error=exc)
                    result.update(status="incomplete", units=[], gaps=[str(exc)])
                except (
                    Problem,
                    OSError,
                    ValueError,
                    KeyError,
                    TypeError,
                    subprocess.SubprocessError,
                ) as exc:
                    bounds.record_check(project, args.unit, "failed", error=exc)
                    raise
                else:
                    bounds.record_check(
                        project, args.unit, result["status"], result=result
                    )
            rc = {"checked": 0, "failed": 1, "incomplete": 2}[result["status"]]
    except (
        Problem,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as e:
        result.update(status="error", error=str(e))
        rc = 1
    print(
        json.dumps(result, ensure_ascii=False)
        if args.json
        else display(result, details=getattr(args, "details", False))
    )
    return rc
