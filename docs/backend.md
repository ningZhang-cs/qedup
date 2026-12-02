# Backend and operational contract

## Setup

Use a POSIX Git workspace with an initial commit, a Cargo library and a resolved Cargo.lock. A normal virtualenv or pipx can install the package. No daemon, network service or database is required. Validated tool combination:

| Component | Version |
| --- | --- |
| Charon | b104e24fea7d721b71e6c39fd70f26ff20bc0980 |
| Aeneas | 505b6ca35217e7be5c96c3e2f8045edfbdf47291 |
| Rust extraction / rustdoc | nightly-2026-08-18 |
| Lean and Lake | leanprover/lean4:v4.31.0 |

Provision matching Charon (and its sibling charon-driver), Aeneas, Cargo/rustc and Lake/Lean. Rustdoc JSON requires nightly. Set QEDUP_CHARON and QEDUP_AENEAS to the executables if absent from PATH. A ready Lake project must supply compiled Aeneas imports; use the example lakefile.toml and lean-toolchain with `lake update` and `lake build Aeneas` during provisioning, or set QEDUP_LAKE_PROJECT to an already built matching project. Compile/check runs Cargo offline and locked. Discover and init dry-run may populate build caches; dry-run never writes proof sources.

To run the worked example without mixing it into another Git workspace:

```sh
python3 -m pip install .    # in an activated Python 3.11+ venv
demo=$(mktemp -d)
cp -R examples/store/. "$demo/"
cd "$demo"
git init -q
git add .
git commit -qm "example baseline"
qedup discover --json
qedup check store::journal --json
```

## Configuration

An optional qedup.toml in the Git root accepts `proof_root` (default proofs), `features`, `no_default_features`, `target`, `rust_toolchain`, `lake_project`, `extra_inputs` (exact workspace file paths, including ignored resources) and a [tools] table for executable paths. QEDUP_CARGO, QEDUP_RUSTC, QEDUP_CHARON, QEDUP_AENEAS, QEDUP_LAKE and QEDUP_LEAN override tool locations. Optional [pins] entries charon, charon-driver, aeneas must match binary SHA-256. Use native executables or approved toolchain selectors.

Rustdoc discovers inline and path-attributed modules in the chosen compiled library variant. Root selection v0.1 accepts transparent free functions with plain qualified names; unsupported impl roots, translated shapes or ambiguous entries require a different explicit root. Init chooses a single unambiguous function, or leaves roots empty. Choose fully qualified proof.theorem and proof.spec after writing the proof. Describe compilation with the actual feature set; a multi-package project should use package-qualified Cargo feature names if needed.

An optional top-level `requires = ["store::journal"]` makes one unit a prerequisite of another. To check a multi-layer property, select its real caller as the root of the composition unit and import/check its providers. Locating two files together does not prove the caller invokes the intended effect. Scope assertion and theorem quality are reviewed by the user. All tested entry points and declared boundaries refer to real symbols in the chosen LLBC. A configured boundary (`[[boundary]] symbol, contract`) must occur as opaque/foreign and the theorem statement must directly reference the contract. Unsupported opaque materialization fails; arbitrary external Lean axioms are rejected. Built-in axioms permitted in the audited theorem: propext, Classical.choice and Quot.sound. Handwritten Counterexamples.lean is compiled if present; native tests are selected by exact harness case and must produce a matching pass.

## Planning, caching and cost

* Discover calls Cargo metadata then rustdoc JSON, which reflects cfg and path resolution; compatible docs share a Cargo target per variant. Check shares one local Cargo target, serializes checks in a workspace, and defaults to one Cargo build job / Lean thread. Set `--jobs N` to change this worker budget (not a hard OS resource quota).
* Affected compares the requested base directly with the working tree, including untracked, non-ignored sources and both sides of renames. It emits candidate stages. Actual check may reuse fewer stages when tools, declared resources or environment also change. `unchanged` in a plan is never an attestation.
* The default Rust scope is conservative over workspace inputs. Set `package_inputs = "isolated"` only if workspace packages read inputs inside their own Cargo path-dependency closure or the shared root; include tests, fixtures and build-script reads. Changes to manifests still widen scope. Cross-unit proof references and explicit prerequisites propagate to consumers. The planner does not infer dynamic runtime calls or invent missing tests.
* By default every selected stage executes; Cargo still gets its normal incremental target. For reusable execution receipts, a trusted build environment provider sets `QEDUP_ENVIRONMENT_ID` to an immutable environment identity covering the complete compiler, dependencies, prebuilt Lean modules, external runner libraries, platform and runtime/test conditions. Disable receipt reuse for nondeterministic tests, unpinned system resources, ambient services, or untracked inputs. An arbitrary constant in a changing developer environment is insufficient. Add deterministic ignored fixture paths via extra_inputs. Only use reviewed project code and toolchains; qedup is a build tool for a trusted workspace, not a sandbox for hostile build scripts or Lean tactics.
* Each stage keys its true variant and input hashes. Extraction retains raw LLBC. Lean reuse requires exact generated source, handwritten pages, relevant dependency evidence, environment and audit inputs. No span stripping or equivalence by name. Output files and receipt integrity are checked on a hit. Receipts publish after the input snapshot is rechecked. Receipts are local evidence, not signatures or distributed attestations.
* Each unit/stage retains its latest result or partial diagnostic log. Proof sources are outside build output. Cargo targets may grow as normal; `.qedup/` is disposable when no jobs are using it. Archive receipts and referenced outputs separately if long-term revision history is required. Exact hashes are streamed; one process memoizes repeated file reads against file identity and change stamps. Raw LLBC and rustdoc JSON are presently decoded in memory. No hard cache-size limit or remote cache is implemented.

The design draws on [Cargo's shared build cache](https://doc.rust-lang.org/cargo/reference/build-cache.html), [Lake module targets and traces](https://lean-lang.org/doc/reference/latest/Build-Tools-and-Distribution/Lake/), [Ninja's compiler-discovered dependencies](https://ninja-build.org/manual.html#ref_headers) and [Bazel's separation of action keys and content digests](https://bazel.build/remote/caching). Qedup uses local receipts and the existing compilers; it does not implement Bazel's remote protocol.

## Reproduce acceptance

```sh
python -m unittest discover -s tests -v
python tests/toolchain_acceptance.py
```

The second command expects the toolchain above and QEDUP_LAKE_PROJECT pointing at a prepared project. It constructs two independent temporary Git workspaces; it checks the working example, a proof-only edit, an unrelated Rust declaration, a caller regression, zero matching tests, rejection of sorry, and a fresh path-attributed module in a differently named crate. It prints cold/warm wall time and file sizes; these are fixture measurements, not large-project benchmarks.

### Example measurements

One macOS arm64 run of the installed 0.1.0 wheel, one worker, one library unit, with the pinned tools and prebuilt Aeneas Lean library already installed. The initial workspace had an empty project cache. All three commands used the same trusted fixture environment ID.

| Change before check | Stages executed | Wall time | Maximum RSS reported by wait4 |
| --- | --- | ---: | ---: |
| Fresh workspace | Exact Rust test, Charon, Aeneas and Lean | 18.74 s | 2,106 MiB |
| Same inputs | Validate stored receipts and output hashes | 0.62 s | 52 MiB |
| Edit only a comment in Spec.lean | Lean pages and theorem audit | 6.72 s | 2,105 MiB |

The project cache after these three commands contained 1,921,737 logical file bytes, including 137,482 bytes of unit evidence. This excludes the installed compilers, the global Cargo cache and the prepared Lake library. The Darwin wait4 figure for each command is a process high-water observation, not a sum of simultaneous resident memory. Reuse cut time and memory on this fixture; a fresh Lean check still reached about 2.1 GiB. Measure your own workload before increasing parallelism.
