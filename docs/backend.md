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
qedup verify --base HEAD --json
```

## Configuration

An optional qedup.toml in the Git root accepts `proof_root` (default proofs), `features`, `no_default_features`, `target`, `rust_toolchain`, `lake_project`, `extra_inputs` (exact workspace file paths, including ignored resources) and a [tools] table for executable paths. QEDUP_CARGO, QEDUP_RUSTC, QEDUP_CHARON, QEDUP_AENEAS, QEDUP_LAKE and QEDUP_LEAN override tool locations. Optional [pins] entries charon, charon-driver, aeneas must match binary SHA-256. Use native executables or approved toolchain selectors.

Rustdoc discovers inline and path-attributed modules in the chosen compiled library variant. Root selection v0.1 accepts transparent free functions with plain qualified names; unsupported impl roots, translated shapes or ambiguous entries require a different explicit root. Init chooses a single unambiguous function, or leaves roots empty. Choose fully qualified proof.theorem and proof.spec after writing the proof. Describe compilation with the actual feature set; a multi-package project should use package-qualified Cargo feature names if needed.

An optional top-level `requires = ["store::journal"]` makes one unit a prerequisite of another. To check a multi-layer property, select its real caller as the root of the composition unit and import/check its providers. Locating two files together does not prove the caller invokes the intended effect. Scope assertion and theorem quality are reviewed by the user. All tested entry points and declared boundaries refer to real symbols in the chosen LLBC. A configured boundary (`[[boundary]] symbol, contract`) must occur as opaque/foreign and the theorem statement must directly reference the contract. Unsupported opaque materialization fails; arbitrary external Lean axioms are rejected. Built-in axioms permitted in the audited theorem: propext, Classical.choice and Quot.sound. Handwritten Counterexamples.lean is compiled if present; native tests are selected by exact harness case and must produce a matching pass.

## Named properties and bounds

A named property has a stable ID in its Rust unit, one proof page, a fully qualified theorem, its fully qualified approved proposition and its extraction roots. Multiple properties can share a root. A property can refer to a checked provider using `unit#property`. The source for the complete proposition lives in `Approved.lean`. Include the allowed input and result conditions explicitly. Keep the theorem's implementation in the selected proof page. Use `[[boundary]]` for an opaque Rust symbol and its reviewed Lean contract. Use per-property `contracts` to show the specific declarations a property relies on. Each property in a shared extraction must disclose its unit’s configured opaque contracts.

A call-site entry records an ID, a workspace-relative Rust source path and a human-readable premise. A checked site also identifies the caller and callee Rust symbols, a reviewed Lean proposition in the consumer Approved module, and its provider property. Missing or unresolved evidence keeps the site unproved. The reviewer's job includes checking that the referenced formal proposition really expresses the human-readable premise for the source use. Writing a description or declaring a dependency does not discharge the obligation. The public [worked example](../examples/properties) contains the compilable declarations and proofs.

```toml
[[property]]
id = "public_replay"
page = "Replay"
theorem = "Q52b5e20f559958f3.Replay_ok"
statement = "Q52b5e20f559958f3.PublicReplay"
roots = ["store::revoke_on_replay"]
uses = ["store#wired_replay"]

[[property.sites]]
id = "decision"
source = "src/lib.rs"
caller = "store::revoke_on_replay"
callee = "store::journal::should_revoke"
obligation = "Q52b5e20f559958f3.PublicReplay"
premise = "The real caller delegates the old request and returns the keep decision."
evidence = "store#wired_replay"
```

In this example the journal exports two independently checked properties. The caller's wiring proof uses the journal's kept-request theorem. The public property uses the wiring proof. The call-site evidence must prove the approved obligation in the consumer unit; its root source and a unique direct call in the extracted Rust body must match the declaration. Function pointers, closures and ambiguous or unmatched calls can leave a registered site unproved. Each obligation remains visible with its own result and reason. Use the actual unit namespace reported by `init`. Read `qedup bounds [unit] --json` before editing a proof. Current declarations, the previous PR verification and the latest single-unit check are separate JSON fields. Historical records refer to the saved commit and working contents. Exit 0 from this inspection means the query succeeded. Run `qedup check <unit>` or `qedup verify --base <review-base>` for a current result. A property can be checked, failed or blocked. A failed prerequisite or a missing call-site proof prevents the consumer from passing. Legacy `[proof]` units remain available and show their originally declared boundaries.

### Reading the scope of a checked property

A fresh audit reads the approved Lean expression and each checked site obligation. In `bounds`, `input` identifies a universally bound value or type and `premise` identifies a binder whose domain is a proposition. Paths such as `statement.right` identify the relevant conjunct. The report walks explicit universal binders and conjunctions. Aliases, existential quantifiers and other expressions remain visible in the proposition. An empty binder list alone makes no claim about predicates called by the proposition. An optional Lean docstring on the approved statement appears as an author note.

`contract_details` shows the Lean type and definition, where available, of each declared contract. An opaque external callee in a registered call view is identified at the witnessed site. Additional model choices inside imported definitions still need review. Historical receipts produced before this diagnostic continue to display the information they originally recorded.

### Reverse lookup for an external contract

Use `qedup bounds --contract MyModule.commitContract` to list the properties
that declare the contract and consumers reached through registered property
references. The lookup spans units even when a positional unit filters the
regular declarations and history. It reports the current declarations.

Optionally generate a call graph with `probe-rust extract <crate>
--with-locations -o calls.json` and pass `--call-index calls.json --callee
'<exact probe code-name>'`. Use a fresh export from a clean Rust checkout
with the intended build configuration. The command checks the index commit
and refuses local Rust and Cargo changes. It displays indexed calls as
candidates. An export can include test code and omit calls it cannot resolve.

A call-site declaration can include
`probe = { caller = "probe:…", callee = "probe:…", line = 42 }`, using exact
code-names and the existing workspace-relative `source`. This explicitly
links the source location to the already declared proof obligation. The
index does not discharge the obligation. `missing_site_binding` means the
location has no linked declaration in the selected contract's dependents.
`missing_evidence` means a linked declaration lacks evidence or a required
binding. `bound_declaration` means the binding and declaration are present.
Check the separate verification results for the outcome on a specific
snapshot. A duplicate location or an edge without a line remains unresolved.

Pass `--cases old.json new.json` to compare observations for the same
contract. Each file has a `contract` string and a `scenarios` object keyed
by stable scenario ID. Each scenario has a `description` string and an
`allowed` boolean obtained from an independent check of its version of the
contract. The report lists newly excluded and newly allowed cases, as well
as missing or relabelled cases that it cannot compare. A difference marks
the registered reverse dependencies for revalidation. The comparison covers
the supplied cases and does not establish equivalence or grant proof reuse.
The report hashes the inputs for traceability.

### Existing project extraction providers

Projects that already have an approved extraction and Lean build pipeline may select a reviewed Python adapter in their unit configuration. The default backend invokes Charon and Aeneas directly. A provider executes project code with the privileges of the invoking verification process. Review the exact script and its recipe before running it.

```toml
[extract]
provider = "tools/verified_extraction.py"
provider_inputs = ["verification/recipe.json", "tools/check_translation.py"]
```

Paths are workspace-relative. List every project file used by the adapter to decide that an extraction is valid. The adapter runs from the workspace root with `--workspace <path> --output <private-stage-directory>`. It must check the candidate, pinned toolchain and original artifacts according to the project's registered procedure. It emits:

- `Generated.llbc` with the extraction roots and recorded opaque calls, plus a `Generated.lean` import page.
- `bindings.json`, a map from each configured Rust root to its exact Lean definition.
- `translation.json` with a `functions` array mapping `rust_name` to `lean_name` and `lean_file`. The matching row must represent one local transparent function (`is_local = true`, `is_opaque = false`). Include the mapped Lean source files in the output.
- `provider.json` with `files` mapping output-relative paths to their SHA-256 and `prebuilt` mapping Lean module names to records. Each prebuilt record includes the workspace-relative `source`, `source_sha256`, absolute `olean` path and `olean_sha256`. The configured Lake project must resolve each selected module to that exact compiled object.

Qedup checks the original LLBC, the exact set of bindings, the translation rows and source/object identities. A successful registered-extraction receipt can be reused only when its inputs and output hashes still match. Source and object hashes are checked again on reuse and Lake's chosen object is checked before compiling the proof. The project remains responsible for establishing that the registered files actually came from its approved original procedure. The provider script, declared recipe inputs and relevant project configuration contribute to approval of the named property baseline. Preserve the original provider evidence under the project's retention policy.

A reviewed provider can also supply a separate Charon call view for monomorphic closure implementations. Each entry in `provider.json.call_views` names a registered `llbc`, a `translation` registry, a `sources` prefix containing the original generated modules, and the selected `callers` by fully qualified Lean declaration. Source, definition ID, span, original generated source and compiled library identity are checked. The caller must have exactly one direct call to the selected callee. Indirect, missing and multiple calls do not qualify. When Aeneas emits relative names for opaque external declarations, set `external_namespace` to the enclosing namespace of the generated caller and external models.

For this form of site use `lemma` in place of `evidence`, with fully qualified Lean `caller` and `callee` names. A local proof must inhabit the complete approved site obligation, which directly references both actual declarations. The main statement must require the obligation, and its proof term must use the site lemma. The project is responsible for reviewing the obligation, including exact arguments, returned payloads and frame conditions. The archive, extraction adapter, external models and provider inputs are part of the existing approved trust boundary.


## PR verification and pinned evidence

Run `qedup verify --base <review-base> --json` from the candidate checkout. Each configured unit must have an applicable result. Git planning explains source changes, and stage input keys determine which checks must run. The report records the resolved base and candidate commit, the working contents and index identity, coverage, per-stage results and resource limits. A clean baseline can be pinned on first verification or explicitly with `--pin`. To select an exact retained record use `--baseline-manifest SHA256` with the same base commit. When an automatically selected baseline record is unavailable, the tool checks the current candidate and reports the unavailable history.

For an agent handoff start with plain `verify`. The summary prioritizes failed and blocked properties, followed by properties in selected units. Stage counts come from recorded stage actions. Longer lists and diagnostics have a bounded preview. Use `verify --details` for the expanded text or `verify --json` for the full verification response. Run IDs are integer nanosecond timestamps; preserve all digits when passing them back to the CLI.

`report --run <id>` reads the latest atomic verification record in this checkout. Add `--property 'unit#id'` for a single recorded property, `--details` for expanded text, or `--json` for a historical evidence envelope. A successful read exits zero even when the saved result is failed. A missing property, a replaced run or a missing receipt exits nonzero. A started record can represent an interrupted operation. Use the verification command’s exit code for CI. Keep its full JSON when handing results across worktrees or retaining multiple runs.

Coverage tracks the declared extraction roots, theorem and specification names, exact tests, proof pages and assumptions. A registered obligation removed or replaced requires an exact approval or an authorized migration. Review specification changes and the meaning of tests even when their names stay the same. The output provides the exact coverage delta and the approval token. Use `--accept-coverage TOKEN` after reviewing that delta. An approval already present in the base policy uses the separate `policy_token`. The current candidate cannot authorize its own loss of coverage. Removing every candidate unit leaves the run incomplete.

The `verify` JSON response uses schema version 2. `coverage.review_groups` separates declared contracts, production bindings, reviewed Lean inputs, Rust paths, build inputs and other coverage declarations. A shared input lists the unit’s properties under review. A matching Rust path identifies sites registered in that file. A short diff preview is available for up to six changed Lean sources of at most 64 KiB on each side. Exact before/after digests are retained for every changed reviewed source.

For clients upgrading from schema 1, the previous broad `new_assumptions` list is available as `review_required_additions`. In schema 2 `new_assumptions` contains added explicit contract or boundary declarations. Editing an existing predicate can strengthen a premise without adding a declaration. Use `approval`, the exact token and the complete coverage delta to decide whether review is required.

A pinned record retains the receipts and original referenced stage files in the repository's Git common directory. Version 0.1 receipts do not have the current per-page and input identities. The first 0.2 check regenerates that evidence. Pinned evidence remains separate from worktree builds and cache GC protects it. Pinned records and shared objects belong to the same trusted local operator. Use `--full` to execute every qedup stage for a comparison. Cargo's own normal incremental build remains available.

## Planning, caching and cost

* Discover calls Cargo metadata and rustdoc JSON. Compatible targets share a Cargo documentation target per variant. A verification request defaults to one running unit and one build job or Lean thread per unit. `--workers` sets independent unit concurrency, `--jobs` sets threads per unit, and `--memory-mib` sets a total scheduling cap. Dependency units execute once per request. Configure `unit_memory_mib` using measurements of the project's expensive jobs. Reservations are admission estimates and the OS can be configured to enforce a separate hard limit.
* Affected compares the requested base directly with the working tree, including untracked, non-ignored sources and both sides of renames. It emits candidate stages. Actual check may reuse fewer stages when tools, declared resources or environment also change. `unchanged` in a plan is never an attestation.
* The default Rust scope is conservative over workspace inputs. Set `package_inputs = "isolated"` only if workspace packages read inputs inside their own Cargo path-dependency closure or the shared root; include tests, fixtures and build-script reads. Changes to manifests still widen scope. Cross-unit proof references and explicit prerequisites propagate to consumers. An exact native case uses `package/lib`, `package/test:name` or `package/bin:name`. A test in another package is valid and binds that package's inputs as well. The planner does not infer dynamic runtime calls or invent missing tests.
* By default every selected stage executes; Cargo still gets its normal incremental target. For reusable execution receipts, a trusted build environment provider sets `QEDUP_ENVIRONMENT_ID` to an immutable environment identity covering the complete compiler, dependencies, prebuilt Lean modules, external runner libraries, platform and runtime/test conditions. Disable receipt reuse for nondeterministic tests, unpinned system resources, ambient services, or untracked inputs. An arbitrary constant in a changing developer environment is insufficient. Add deterministic ignored fixture paths via extra_inputs. Only use reviewed project code and toolchains; qedup is a build tool for a trusted workspace, not a sandbox for hostile build scripts or Lean tactics.
* Each stage keys its variant and input hashes. Extraction retains raw LLBC. Lean reads its actual import headers and keys each page by the exact source and dependency artifacts it consumes. Set `lean_source_roots` for local Lean sources beyond the standard unit pages. Output contents and receipt integrity are checked on a hit. Receipts publish after the input snapshot is rechecked. These records are local evidence under the trusted operator model. `explain` can also display prior PR stage decisions as historical records.
* Each worktree stage retains its latest result or partial diagnostic log. Enable eligible shared stages with `shared_cache = true` or `QEDUP_SHARED_CACHE=1` and a controlled environment ID. Normal Rust build and raw extraction can depend on the checkout path and remain local. Translation can share exact LLBC inputs. Tracked input permissions also participate in the checks. Worktrees created with different umasks can require a fresh result even when Git reports equal contents. Generated Lean leaves can share exact source and tool inputs. To share an additional detached leaf, declare it in `portable_lean_pages` only after checking that its inputs are confined to the page and immutable libraries. Inspect logical bytes across registered worktrees with `qedup cache stats --json`. Preview a reclamation plan with `qedup cache gc --target-mib N --json`; add `--apply` to reclaim. Activity locks and pinned evidence restrict removals. The cap is a reclamation target. Cargo builds may grow between maintenance runs.

The design draws on [Cargo's shared build cache](https://doc.rust-lang.org/cargo/reference/build-cache.html), [Lake module targets and traces](https://lean-lang.org/doc/reference/latest/Build-Tools-and-Distribution/Lake/), [Ninja's compiler-discovered dependencies](https://ninja-build.org/manual.html#ref_headers) and [Bazel's separation of action keys and content digests](https://bazel.build/remote/caching). Qedup uses local receipts and the existing compilers; it does not implement Bazel's remote protocol.

## Reproduce acceptance

```sh
python -m unittest discover -s tests -v
python tests/toolchain_acceptance.py
python tests/property_acceptance.py
python tests/worktree_acceptance.py
```

The second command expects the toolchain above and QEDUP_LAKE_PROJECT pointing at a prepared project. It constructs two independent temporary Git workspaces; it checks the working example, a proof-only edit, an unrelated Rust declaration, a caller regression, zero matching tests, rejection of sorry, and a fresh path-attributed module in a differently named crate. It prints cold/warm wall time and file sizes; these are fixture measurements, not large-project benchmarks.

### v0.1 example measurements

One macOS arm64 run of the installed 0.1.0 wheel, one worker, one library unit, with the pinned tools and prebuilt Aeneas Lean library already installed. The initial workspace had an empty project cache. All three commands used the same trusted fixture environment ID.

| Change before check | Stages executed | Wall time | Maximum RSS reported by wait4 |
| --- | --- | ---: | ---: |
| Fresh workspace | Exact Rust test, Charon, Aeneas and Lean | 18.74 s | 2,106 MiB |
| Same inputs | Validate stored receipts and output hashes | 0.62 s | 52 MiB |
| Edit only a comment in Spec.lean | Lean pages and theorem audit | 6.72 s | 2,105 MiB |

The project cache after these three commands contained 1,921,737 logical file bytes, including 137,482 bytes of unit evidence. This excludes the installed compilers, the global Cargo cache and the prepared Lake library. The Darwin wait4 figure for each command is a process high-water observation, not a sum of simultaneous resident memory. Reuse cut time and memory on this fixture; a fresh Lean check still reached about 2.1 GiB. Measure your own workload before increasing parallelism.

### v0.2 acceptance measurements

The private Sandproof pilot on Linux selected one existing production numeric helper, the native boundary test and a native test in the controller package that calls it. The corresponding Lean statement was adapted to import the direct extraction. Sandproof's existing conditional proof dependencies and project checks are still tracked separately. Its existing targeted runner passed both Rust cases and the original Lean page.

Three paired runs used matching candidate snapshots and the same provisioned environment. `--full` bypassed qedup receipts. Both modes retained Cargo's standard build cache and the fixed prebuilt Lean libraries.

| Scenario | Incremental | Full |
| --- | ---: | ---: |
| Edit only the refinement page, median across three pairs | 3.33 s, 2 stages executed | 7.11 s, 8 stages executed |
| Maximum RSS on the same page edits | about 2.41 GiB | about 2.41 GiB |
| GNU time filesystem output count per paired run | 192 | 33,488 |

The page edit saved 3.78 seconds at the median, or 53%. Unchanged inputs took 1.22 seconds with all eight stages reused in the same checkout. An intentionally wrong conversion factor failed the original native boundary assertion under both modes. A rehearsal of an actual Sandproof PR also passed both modes for the configured numeric property. That property is a subset of the full project validation. The preceding paired page-edit runs provide the controlled comparison.

In the standalone worktree fixture on macOS, the first check took 19.33 seconds, repeat verification took 1.39 seconds, and a second worktree took 8.62 seconds with two Lean leaves reused. Two simultaneous requests for the same new leaves caused each eligible leaf to execute once. Available memory admitted one heavy worker at a time in that run. In the same fixture, cache GC reclaimed 5,490,154 logical bytes. All seven stages reused valid evidence after restoring the pinned origin. The Sandproof pilot reclaimed about 1.20 GiB of allocated workspace and cache blocks, measured immediately after GC. Explicit baseline verification after reclamation passed. Disk writes, allocated storage and peak process RSS are different measurements.

### Run a reviewed Lean scenario suite

For a small self-contained contract fragment, register the source, a Lean
harness, and decidable propositions in a repository TOML file. The Lean
source puts `-- qedup:begin allows` and `-- qedup:end allows` on their own
lines around the `def allows` declaration. The harness supplies the types and decidability instances around a single
`-- qedup:contract` line, where the tool inserts the fragment.

```toml
contract = "MyModule.commitContract"
source = "proofs/Commit.lean"
declaration = "allows"
harness = "proofs/CommitHarness.lean"
lean_toolchain = "leanprover/lean4:v4.31.0"

[scenarios.error_applied]
description = "Commit returned an error after applying the transaction"
proposition = "allows true (.Err ⟨1⟩)"
```

Commit the suite and harness to the reviewed base. With the corresponding
Lean release installed in elan, run:

```sh
qedup bounds --contract MyModule.commitContract --base <reviewed-commit> \
  --scenario-suite proofs/commit-scenarios.toml --json
```

The check copies the exact marked source from the base and the working tree
into two temporary Lean files. Both programs use the same harness and
propositions read from Git. Changing the suite or its harness requires
reviewing a new base. Each case must be decided by Lean, and a failed build
or incomplete result stops the comparison. The report identifies both source
and program digests. Any change to the marked fragment puts the registered
reverse dependencies on the revalidation list, even if the examples agree.

This runs finite checks in the suite's supplied model. The marked fragment
and harness need to be self-contained in Lean's installed libraries. Teams
still run their normal project proof workflow for end-to-end properties.

### Run scenarios that import a registered project module

A module suite uses the project's pinned Lake environment. Its TOML fields
are `contract`, `source`, `module`, `build_script`, `proofs`, and
`scenarios`. Point `build_script` at the repository's existing incremental
Lean entry, which must accept the selected module name. Use `proofs` to map
stable obligation names to the project's existing Lean pages. The source
is a project-root module, for example `Project/Contract.lean` for
`Project.Contract`. Scenarios can reference imported definitions by name.

Pass `--baseline-project <prepared-checkout>` in addition to `--base`. This
mode expects two separately prepared checkouts with the pinned packages
already installed and only the registered contract source modified. The
reviewed suite, build script, Lake configuration and lockfile must be
identical. The same generated Lean cases import the real built module in
each checkout. Output includes the registered `lean_pages` for a project
CI runner to check. The mapping is reviewed project input. A broader PR
needs the project's normal impact analysis.
