"""Named obligations with reviewed statements and concrete prerequisite theorems."""

import re
from pathlib import PurePosixPath

from .core import Problem, check_id, digest
from .scope import LEAN_HELPERS, audit_output

IDENT = r"[A-Za-z_][A-Za-z_0-9]*"
DECL = IDENT + r"(?:\." + IDENT + ")*"
SYMBOL = IDENT + r"(?:::" + IDENT + ")*"


def name(value, pattern, field):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise Problem(f"invalid property {field}: {value!r}")
    return value


def ref(value):
    if not isinstance(value, str) or value.count("#") != 1:
        raise Problem(f"expected unit#property reference: {value!r}")
    unit, pid = value.split("#")
    return check_id(unit), name(pid, IDENT, "id")


def references(row):
    return set(row.get("uses", [])) | {
        site["evidence"] for site in row.get("sites", []) if site.get("evidence")
    }


def validate(cfg):
    rows = cfg.get("property", [])
    if not isinstance(rows, list) or (
        "property" in cfg and (not rows or "proof" in cfg)
    ):
        raise Problem("choose named properties or a single legacy proof")
    seen, terms = set(), set()
    for p in rows:
        required = {"id", "page", "statement", "theorem", "roots"}
        if (
            not isinstance(p, dict)
            or not required <= p.keys()
            or p.keys() - required - {"contracts", "uses", "sites"}
        ):
            raise Problem("missing or unknown named property fields")
        pid = name(p["id"], IDENT, "id")
        page = name(p["page"], IDENT, "page")
        if page in {
            "Generated",
            "Approved",
            "Spec",
            "Audit",
            "Counterexamples",
        } or page.startswith("Audit_"):
            raise Problem(f"reserved proof page: {page}")
        for key in ("theorem", "statement"):
            name(p[key], DECL, key)
        if pid in seen or p["theorem"] in terms:
            raise Problem(f"duplicate property id or theorem: {pid}")
        seen.add(pid)
        terms.add(p["theorem"])
        for key in ("roots", "uses", "contracts", "sites"):
            if not isinstance(p.get(key, []), list):
                raise Problem(f"{key} must be an array")
        if not p["roots"]:
            raise Problem("each property requires a production extraction root")
        for sym in p["roots"]:
            name(sym, SYMBOL, "Rust root")
        for decl in p.get("contracts", []):
            name(decl, DECL, "contract")
        site_ids = set()
        for site in p.get("sites", []):
            if (
                not isinstance(site, dict)
                or not {"id", "source", "premise"} <= site.keys()
                or site.keys()
                - {
                    "id",
                    "source",
                    "premise",
                    "evidence",
                    "obligation",
                    "lemma",
                    "probe",
                    "caller",
                    "callee",
                }
            ):
                raise Problem("invalid call site")
            sid = name(site["id"], IDENT, "site id")
            path = PurePosixPath(site["source"])
            if (
                sid in site_ids
                or path.is_absolute()
                or ".." in path.parts
                or str(path) != site["source"]
                or path.suffix != ".rs"
                or not isinstance(site["premise"], str)
                or not site["premise"].strip()
            ):
                raise Problem(
                    f"invalid call site source, premise or duplicate id: {sid}"
                )
            if "probe" in site:
                probe = site["probe"]
                if (
                    not isinstance(probe, dict)
                    or probe.keys() != {"caller", "callee", "line"}
                    or any(
                        not isinstance(probe[key], str)
                        or not probe[key].startswith("probe:")
                        for key in ("caller", "callee")
                    )
                    or type(probe["line"]) is not int
                    or probe["line"] < 1
                ):
                    raise Problem("invalid probe-rust call-site binding")
            if "lemma" in site:
                if (
                    "evidence" in site
                    or not {"obligation", "caller", "callee"} <= site.keys()
                ):
                    raise Problem(
                        "local call-site lemma requires one registered edge and a complete obligation"
                    )
                name(site["lemma"], DECL, "local call-site lemma")
            for field in ("caller", "callee", "obligation"):
                if field in site:
                    name(
                        site[field],
                        DECL if field == "obligation" or "lemma" in site else SYMBOL,
                        field,
                    )
            site_ids.add(sid)
        for dep in references(p):
            ref(dep)
    return rows


def audit(module, p, bindings, providers, witnesses=(), local_sites=()):
    statement, theorem = p["statement"], p["theorem"]
    checks = []
    for n in [*(bindings[s] for s in p["roots"]), *p.get("contracts", [])]:
        checks.append(
            f'  unless body.contains `{n} do throwError "approved statement must directly reference {n}"'
        )
    for n in providers:
        checks.append(
            f'  unless thm.value.getUsedConstants.contains `{n} do throwError "proof must use provider {n}"'
        )
    witnessed = []
    for obligation, provider in witnesses:
        witnessed.append(f"""  let some (.defnInfo obligation) := env.find? `{obligation} | throwError "missing approved site obligation"
  unless obligation.type.isProp && env.getModuleIdxFor? `{obligation} == env.getModuleIdx? `{module}.Approved do throwError "site obligation must be a Prop in Approved"
  let some (.thmInfo provider) := env.find? `{provider} | throwError "missing provider theorem"
  unless ← liftTermElabM (Meta.isDefEq provider.type obligation.value) do throwError "site evidence has wrong type for {obligation}" """)
    for site in local_sites:
        lemma, obligation = site["lemma"], site["obligation"]
        witnessed.append(f"""  let some (.thmInfo localProof) := env.find? `{lemma} | throwError "missing local site proof"
  unless env.getModuleIdxFor? `{lemma} == env.getModuleIdx? `{module}.{p["page"]} do throwError "site proof must come from selected proof page"
  let some (.defnInfo goal) := env.find? `{obligation} | throwError "missing approved site goal"
  unless goal.type.isProp && env.getModuleIdxFor? `{obligation} == env.getModuleIdx? `{module}.Approved do throwError "site goal must come from Approved"
  unless goal.value.getUsedConstants.contains `{site["caller"]} && goal.value.getUsedConstants.contains `{site["callee"]} do throwError "site goal must mention actual endpoints"
  unless ← liftTermElabM (Meta.isDefEq localProof.type goal.value) do throwError "callsite proof type mismatch"
  unless body.contains `{obligation} && thm.value.getUsedConstants.contains `{lemma} do throwError "main property must require and use the exact site proof" """)
    declarations = [
        statement,
        *(w[0] for w in witnesses),
        *(s["obligation"] for s in local_sites),
    ]
    return f"""import Lean
import {module}.Approved
import {module}.{p["page"]}
open Lean Elab Command
{LEAN_HELPERS}
example : {statement} := @{theorem}
run_cmd do
  let env ← getEnv
  let some (.defnInfo spec) := env.find? `{statement} | throwError "expected approved proposition definition"
  unless spec.type.isProp do throwError "approved statement must be a closed Prop"
  unless env.getModuleIdxFor? `{statement} == env.getModuleIdx? `{module}.Approved do throwError "statement must originate in Approved"
  let some (.thmInfo thm) := env.find? `{theorem} | throwError "expected theorem"
  unless env.getModuleIdxFor? `{theorem} == env.getModuleIdx? `{module}.{p["page"]} do throwError "unexpected theorem origin"
  unless ← liftTermElabM (Meta.isDefEq thm.type spec.value) do throwError "theorem type differs from approved statement"
  let body := spec.value.getUsedConstants
{chr(10).join(checks)}
{chr(10).join(witnessed)}
  let axs ← Lean.collectAxioms `{theorem}
  for ax in axs do
    unless #[``propext, ``Classical.choice, ``Quot.sound].contains ax do throwError "unapproved axiom: {{ax}}"
  let printed ← liftTermElabM <| Meta.ppExpr spec.value
{audit_output(declarations, p.get("contracts", []))}
"""


def audit_page(pid):
    return "Audit_" + digest(pid)[:20]


def run(job, uid, cfg, ir, generated, mapping, deps, common, lean_inputs):
    from .pages import check_pages
    from .plan import order

    project = job.project
    module = project.lean_name(uid)
    rows = {p["id"]: p for p in cfg["property"]}
    graph = {
        pid: [ref(r)[1] for r in references(p) if ref(r)[0] == uid]
        for pid, p in rows.items()
    }
    providers = {
        u["unit"] + "#" + p["id"]: p for u in deps for p in u.get("properties", [])
    }
    result, pages = [], {}
    for pid in order(graph, rows):
        p = rows[pid]
        key = uid + "#" + pid
        sites = [dict(s, status="unproved") for s in p.get("sites", [])]
        row = dict(
            p,
            sites=sites,
            external_boundaries=[
                b
                for b in cfg.get("boundary", [])
                if b["contract"] in p.get("contracts", [])
            ],
            status="blocked",
            direct_calls={k: ir["direct_calls"].get(k, []) for k in p["roots"]},
            root_sources={k: ir["root_sources"].get(k) for k in p["roots"]},
        )
        providers[key] = row
        result.append(row)
        missing = [
            r
            for r in sorted(references(p))
            if providers.get(r, {}).get("status") != "checked"
        ]
        if missing:
            row["reason"] = "unverified prerequisite: " + ", ".join(missing)
            continue
        witnesses = []
        local_sites = []
        for s in sites:
            if s.get("lemma"):
                edge = mapping.get("call_views", {}).get(s["caller"], {})
                if edge.get("source") == s["source"] and edge.get("calls") == [
                    s["callee"]
                ]:
                    local_sites.append(s)
                    s.update(
                        status="awaiting_audit",
                        llbc=edge["llbc"],
                        translation=edge["translation"],
                        opaque_external=s["callee"] in edge["opaque_external"],
                    )
                else:
                    s["reason"] = (
                        "original registered body must directly call the expected callee exactly once"
                    )
                continue
            witness = providers.get(s.get("evidence"))
            caller = s.get("caller")
            if (
                witness
                and s.get("obligation")
                and caller
                and s.get("callee")
                and witness["root_sources"].get(caller) == s["source"]
                and witness["direct_calls"].get(caller, []).count(s["callee"]) == 1
            ):
                witnesses.append((s["obligation"], witness["theorem"]))
                s["status"] = "awaiting_audit"
            else:
                s["reason"] = (
                    "requires evidence for an approved proposition and one identified direct call in the witnessed Rust root"
                )
        used = [providers[r]["theorem"] for r in sorted(references(p))]
        # A sibling proof may be compiled in the same unit before this obligation.
        available = [*deps, {"unit": uid, "proof": {"pages": pages}}]
        try:
            proof = check_pages(
                job,
                module,
                generated,
                project.unitdir(uid),
                audit(module, p, mapping["bindings"], used, witnesses, local_sites),
                p,
                available,
                common,
                lean_inputs,
                prop=p,
                prebuilt=mapping.get("prebuilt"),
            )
        except (Problem, OSError) as exc:
            for site in sites:
                site["status"] = "unproved"
            row.update(status="failed", reason=str(exc))
            continue
        pages.update(proof["pages"])
        audit_record = pages[module + "." + audit_page(pid)]
        row["statement_type"] = audit_record["statement_type"]
        row["scope"] = audit_record["scope"]
        row["contract_details"] = audit_record["contract_details"]
        row["theorem_checked"] = True
        for site in sites:
            if site["status"] == "awaiting_audit":
                site["status"] = "checked"
        if any(s["status"] == "unproved" for s in sites):
            row["reason"] = (
                "call-site premise lacks a checked property for its production source"
            )
        else:
            row["status"] = "checked"
            for s in sites:
                s["status"] = "checked"
    status = (
        "failed"
        if any(p["status"] == "failed" for p in result)
        else (
            "checked" if all(p["status"] == "checked" for p in result) else "incomplete"
        )
    )
    return {
        "unit": uid,
        "status": status,
        "properties": result,
        "proof": {"pages": pages},
        "extraction": ir,
        "translation": mapping,
        "stages": job.stages,
        "assumptions": {b["symbol"]: b["contract"] for b in cfg.get("boundary", [])},
        "gaps": [p["reason"] for p in result if "reason" in p],
    }


def direct_calls(ir, roots):
    """Report direct regular calls of transparent roots in the structured LLBC."""
    functions = ir["translated"]["fun_decls"]
    names = {}
    for index, function in enumerate(functions):
        if function:
            parts = function["item_meta"]["name"]
            if all("Ident" in part and part["Ident"][1] == 0 for part in parts):
                names[index] = "::".join(part["Ident"][0] for part in parts)
    result = {root: [] for root in roots}
    for index, caller in names.items():
        if caller not in result:
            continue
        todo = [functions[index]["body"]]
        while todo:
            node = todo.pop()
            if isinstance(node, list):
                todo.extend(node)
            elif isinstance(node, dict):
                call = node.get("kind")
                if isinstance(call, dict) and "Call" in call:
                    target = (
                        call["Call"]["call"]["func"]
                        .get("Regular", {})
                        .get("kind", {})
                        .get("Fun")
                    )
                    if isinstance(target, int) and target in names:
                        result[caller].append(names[target])
                todo.extend(node.values())
    return result
