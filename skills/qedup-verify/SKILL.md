---
name: qedup-verify
description: Verify a Rust and Lean pull request with qedup, interpret tested properties and reusable evidence, or rerun an individual unit for diagnosis.
---

For a PR status or handoff, start with `qedup verify --base <review-base>` in the candidate checkout. Use its verdict, changed inputs, property outcomes, stage reuse counts and open issues for the handoff.

When the request already names a proof and asks for its inputs or contract, go directly to its property report using the known run ID. If a fresh verdict and full scopes are both needed, use `verify --details` in the first call. For follow-up questions, use the printed run ID. `qedup report --run <id> --property 'unit#property'` reads one stored proof and its premises. `qedup report --run <id> --json` reads the full record without running checks. A replaced record requires identifying the correct evidence before relying on it. Use `qedup bounds [unit]` for a separate inventory of declarations and historical checks.

- Exit 0 means all configured checks passed for that candidate. Exit 1 means a check failed. Exit 2 means verification needs more evidence or a coverage decision. Read `next`, `gaps` and the failing stage output.
- A coverage change may need an exact approval token. Describe the property or test affected. Use a token only with explicit approval. A removed proof is a change in coverage even when the Rust is unchanged.
- Use `qedup check <unit> --json` to diagnose one unit. Use `verify --full` when comparing against a fresh execution of every stage on the same inputs. A clean verified commit can be retained with `verify --pin`.
- Use cross-run receipts only in a controlled environment with a valid immutable `QEDUP_ENVIRONMENT_ID`. For parallel jobs distinguish `--workers` from per-unit `--jobs` and keep the memory reservation within the host budget.
