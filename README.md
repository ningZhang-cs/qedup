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
qedup check store::journal --jobs 1 --json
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

## Efficiency and limits

One job by default; a shared Cargo target, incremental rustdoc, streamed subprocess logs, bounded stage generations and input/output receipts. Cross-invocation verification reuse is opt-in for a controlled environment. Planning is conservative for unknown workspace inputs. v0.1 supports library modules and direct Rust free-function roots; it does not infer a business invariant or guarantee arbitrary external tools are hermetic.

[Backend, configuration, evidence and resource model](docs/backend.md) · [Chinese design and roadmap](docs/design.zh-CN.md). Report bugs with tool versions, command, minimal project and expected stage selection. Omit credentials and private logs.
