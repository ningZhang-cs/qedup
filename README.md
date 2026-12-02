# ProofUnit

**English** · [简体中文](README.zh-CN.md)

ProofUnit is a design for a reusable, agent-first command-line tool for projects that implement software in Rust and verify parts of it with Charon, Aeneas, and Lean 4. Its unit of work is a Rust module, its production entry points, and the specifications, proofs, and tests that support a claim about them. An agent should be able to find that unit, scaffold it, check it on its own, and explain what needs to run after a change.

**Project status: design review.** This repository currently contains the bilingual introduction, a [detailed design in Chinese](docs/design.zh-CN.md), and the [MIT license](LICENSE). The commands and skills below describe the proposed interface. There is no installable CLI or released skill pack yet.

## The problem

Suppose a store correctly recognizes an old request, but a caller still performs a side effect after receiving the historical response. Rebuilding the store's proof alone says little about the caller. Conversely, moving a Rust declaration can change source locations while leaving its extracted behavior unchanged. A verifier that uses one repository-wide fingerprint for every decision makes both changes expensive to understand.

ProofUnit would keep the original sources and tool identities for provenance, discover dependencies from the build, and explain separately what changed in the model, its connection to production, and its tests.

## A verification unit

For a package named `store`, the Rust module `journal::recording` would have a stable home:

```text
crates/store/src/journal/recording.rs
proofs/store/journal/recording/
  Spec.lean              # User-visible contract
  Refines.lean           # Theorem referring to an extracted production entry
  Counterexamples.lean   # Optional negative cases
  unit.toml              # Optional overrides or boundary declarations
```

The resolved Cargo package and Rust module determine the directory. Targets, features, and tool versions distinguish build variants. Generated Lean files live in build output. Shared contracts can be imported by several units. A separate composition unit can cover a guarantee that crosses a caller, a store, and an external effect.

## Proposed shell workflow

| Command | What an agent gets |
| --- | --- |
| `proofunit discover --json` | Units, resolved modules, targets, and ambiguous or unsupported cases |
| `proofunit init store::journal::recording --dry-run --json` | A proposed directory and minimal configuration for review |
| `proofunit init store::journal::recording` | New skeleton files; existing handwritten proofs are preserved |
| `proofunit explain store::journal::recording --json` | Production entries, generated declarations, proof dependencies, assumptions, tests, and missing links |
| `proofunit affected --base origin/main --json` | An ordered plan with a reason for every run, reuse, or unresolved dependency |
| `proofunit check store::journal::recording --json` | Execution results and evidence for the selected unit and its prerequisites |

A model can pass while its production connection remains open. The CLI should report both facts. An incomplete extraction, a missing artifact, or a test that selected zero cases must never produce a verified production claim.

## Agent skills

The proposed skill pack has four workflows: discover and explain a project, scaffold a unit, plan checks after a diff, and execute checks and interpret evidence. Skills use the same CLI and versioned JSON as developers and CI. Agents write the intended behavior and review exceptional trust assumptions. The CLI resolves symbols, computes dependencies, and validates results. A skill cannot mark a check as passed.

## Portability and reuse

The first backend targets Cargo → Charon → Aeneas → Lean/Lake. Repository-specific paths, tool pins, build profiles, and test targets belong in project configuration. A backend declares which inputs it can track and which claims its evidence supports. Unknown dependencies widen the plan or leave an explicit gap. Original artifacts and negative cases remain available for inspection.

Design feedback is welcome through an issue. Include a minimal module layout, the change, and which checks you expected to run or reuse. See the [Chinese design](docs/design.zh-CN.md) for the proposed boundaries, result model, and MVP acceptance cases.
