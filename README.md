# qedup

**English** · [简体中文](README.zh-CN.md)

An agent-first shell CLI for Rust/Lean verification units. Discover compiled Rust modules, scaffold a mirrored proof directory, extract a function with Charon/Aeneas, and check a Lean theorem against the generated definition. The same CLI explains evidence and plans checks after a Git diff. Python 3.11+, POSIX, no third-party Python runtime dependencies. [MIT](LICENSE).

## Try it

From this repository, install the CLI in a virtual environment and list its agent skills:

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/qedup skills --json
```

The [worked example](examples/store) is a standalone project. Copy it to a new directory, initialize Git and commit its files. Use the installed CLI with that Git root as the current directory. The [backend guide](docs/backend.md) describes the pinned Rust nightly, Charon/Aeneas and Lean/Lake prerequisites. Installing the Python package alone supports planning and skill management; compilation uses your provisioned tools.

```sh
qedup discover --json
qedup init store::journal --dry-run --json
qedup init store::journal
qedup explain store::journal --json
qedup affected --base HEAD --json
qedup verify --base HEAD
```

The example checks both that historical requests preserve the current connection and that current requests revoke it. An exact native test exercises the caller. The kernel audit checks that the theorem lives in Refines, its statement directly mentions the generated production declaration and the specified predicate, and its axioms stay within the documented allowlist. A project still needs to review whether that statement expresses its intended behavior.

## Layout and agent workflow

```text
src/journal.rs
proofs/store/journal/
  Spec.lean          # Observable contract
  Refines.lean       # Theorem about generated code
  unit.toml          # Roots, theorem, boundaries and exact test cases
```

Build output and receipts live in `.qedup/`. Use `requires` for cross-unit checks; imports of qedup unit namespaces also select prerequisites. Queries output schema-versioned JSON with `--json`. Exit 0 is a completed command, 1 a failure and 2 an incomplete check or discovery/plan gap. A scaffold is reported as a scaffold. Historical evidence in explain is labelled accordingly.

Install the four bundled skills in an explicitly selected directory with `qedup skills --install /path/to/skills`. Existing differing instructions are preserved and reported as conflicts. The skills guide discovery, scaffolding, diff planning and verification without granting extra permissions.

## Review assumptions and call sites

Run `qedup bounds` to inspect all configured units or `qedup bounds store::journal --json` for one unit. Each named property lists its approved Lean statement, Rust roots, external contracts, prerequisite properties, and declared call-site obligations. A site without a proof reference is shown as missing evidence. Historical verification results have their own candidate and status. Run `verify` or `check` for a new verdict.

A unit can register multiple `[[property]]` entries with separate proof pages and a shared `Approved.lean`. Review the complete proposition and the definitions it uses. A proof that requires an extra premise must still inhabit that reviewed type. The [property example](examples/properties) demonstrates cross-module reuse. The [backend contract](docs/backend.md#named-properties-and-bounds) explains proof references and approval of changed statements.

## Verify a pull request

Run the command against the review base, using `--base HEAD` for a first run on a clean baseline. The JSON describes the candidate, coverage additions or losses, and fresh or reused stage results. Exit 0 means the configured checks passed. Exit 1 means failure. Exit 2 means evidence is incomplete or a coverage decision is required.

```sh
qedup verify --base origin/main
qedup verify --base origin/main --full --json
qedup cache stats --json
qedup cache gc --target-mib 1024 --json
```

The default handoff shows the changed paths, property outcomes, reused stages and remaining issues. From the same checkout, follow `qedup report --run <id> --property 'unit#property'` for one recorded result or `qedup report --run <id> --json` for the full saved evidence. Both reads avoid a rerun. The run ID detects replacement of the latest receipt. Use `verify --details` for the expanded display or `verify --json` for machine integration.

Use `--pin` to keep verified evidence for a clean commit. Configure a trusted, immutable `QEDUP_ENVIRONMENT_ID` to enable receipt reuse. For independent units, set `--workers` and an optional `--memory-mib` cap. `--jobs` controls threads per unit. Worktree sharing is opt-in. Cache GC previews changes unless `--apply` is supplied.

The current backend supports library modules and direct Rust free-function roots. Projects supply the business specifications and any external assumptions. [Backend and evidence contract](docs/backend.md) · [Chinese design](docs/design.zh-CN.md).
