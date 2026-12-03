"""Emit diagnostic metadata from the same Lean environment that audits the theorem."""

# Walk the approved expression without unfolding arbitrary application heads.
# Paths preserve the distinction between a premise of a conjunct and one that
# applies to the entire statement.
LEAN_HELPERS = """
private partial def qedupBinders (e : Expr) (path : String) : MetaM (Array Json) := do
  match e.consumeMData with
  | .forallE n domain body info =>
    let role := if ← Meta.isProp domain then "premise" else "input"
    Meta.withLocalDecl n info domain fun localVar => do
      let item := Json.mkObj [("role", toJson role), ("path", toJson path),
        ("name", toJson (← Meta.ppExpr localVar).pretty),
        ("type", toJson (← Meta.ppExpr domain).pretty)]
      return #[item] ++ (← qedupBinders (body.instantiate1 localVar) path)
  | .app (.app (.const ``And _) left) right =>
    return (← qedupBinders left (path ++ ".left")) ++
      (← qedupBinders right (path ++ ".right"))
  | _ => return #[]

private def qedupReadScope (decl : Name) : MetaM Json := do
  let info ← getConstInfoDefn decl
  let note ← findDocString? (← getEnv) decl
  return Json.mkObj [("declaration", toJson decl.toString),
    ("binders", toJson (← qedupBinders info.value "statement")), ("doc", toJson note)]

private def qedupReadContract (decl : Name) : MetaM Json := do
  let info ← getConstInfo decl
  let body : Option String ← match info with
    | .defnInfo defn => pure (some (← Meta.ppExpr defn.value).pretty)
    | _ => pure none
  return Json.mkObj [("declaration", toJson decl.toString),
    ("type", toJson (← Meta.ppExpr info.type).pretty), ("definition", toJson body)]
"""


def audit_output(declarations, contracts):
    # Only inspect approved site definitions actually checked in this audit.
    decls = ", ".join("`" + name for name in dict.fromkeys(declarations))
    contract_names = ", ".join("`" + name for name in dict.fromkeys(contracts))
    return f"""  let scopes ← liftTermElabM <| (#[{decls}].mapM qedupReadScope : MetaM (Array Json))
  let contracts ← liftTermElabM <| (#[{contract_names}].mapM qedupReadContract : MetaM (Array Json))
  let payload := Json.mkObj [("scopes", toJson scopes), ("contracts", toJson contracts), ("proposition", toJson printed.pretty)]
  logInfo m!"QEDUP_AUDIT_JSON {{payload.compress}}" """
