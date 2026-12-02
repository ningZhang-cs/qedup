"""Agent and human entry point."""

import argparse
import json
from pathlib import Path

from .backend import check
from .core import Problem, Project, lock
from .discovery import discover, scaffold
from .plan import affected, unit_config, unit_graph
from .skillpack_io import skills


def display(result):
    if "error" in result:
        return result["error"]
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
            lines.extend(unit.get("gaps", []))
        return "\n".join(lines)
    return json.dumps(result, ensure_ascii=False, indent=2)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="qedup", description="Discover, scaffold and verify Rust/Lean units"
    )
    parser.add_argument("--version", action="version", version="qedup 0.1.0")
    cmds = parser.add_subparsers(dest="cmd", required=True)
    for name in ("discover", "init", "explain", "affected", "check"):
        sub = cmds.add_parser(name)
        sub.add_argument("--json", action="store_true")
        sub.add_argument("--project", type=Path, default=Path.cwd())
        if name in ("init", "explain", "check"):
            sub.add_argument("unit")
        if name == "init":
            sub.add_argument("--dry-run", action="store_true")
        if name == "affected":
            sub.add_argument("--base", required=True)
        if name == "check":
            sub.add_argument("--jobs", type=int, default=1)
    pack = cmds.add_parser("skills", help="list or install the bundled agent skills")
    pack.add_argument("--install", type=Path, metavar="DIRECTORY")
    pack.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    result = {"schema_version": 1, "command": args.cmd}
    rc = 0
    try:
        if args.cmd == "skills":
            result.update(skills(args.install))
            print(
                json.dumps(result, ensure_ascii=False, indent=None if args.json else 2)
            )
            return 0
        project = Project(args.project)
        if args.cmd == "discover":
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
            result.update(
                unit=args.unit,
                variant=project.variant(),
                configuration=cfg,
                evidence=evidence,
                requires=unit_graph(project)[args.unit],
                gaps=[]
                if cfg.get("proof", {}).get("theorem")
                else ["refinement theorem not configured"],
            )
        elif args.cmd == "affected":
            result.update(affected(project, args.base))
            if result["gaps"]:
                rc = 2
        else:
            if args.jobs < 1:
                raise Problem("--jobs must be positive")
            with lock(project.cache / "check.lock"):
                result.update(check(project, args.unit, args.jobs))
            if result["status"] != "checked":
                rc = 2
    except (Problem, OSError, ValueError, KeyError, TypeError) as e:
        result.update(status="error", error=str(e))
        rc = 1
    print(json.dumps(result, ensure_ascii=False) if args.json else display(result))
    return rc
