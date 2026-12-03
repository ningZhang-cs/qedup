---
name: qedup-verify
description: Verify a Rust and Lean pull request with qedup, interpret tested properties and reusable evidence, or rerun an individual unit for diagnosis.
---

Inspect `qedup bounds [unit] --json` for the external contracts, approved statements and call-site premises. Report a missing evidence reference explicitly. Use the separately labeled historical verification only for diagnosis.

Run `qedup verify --base <review-base> --json` from the candidate checkout. Use the actual review base. Preserve the candidate identity, scope, coverage delta, stage actions and evidence references from that result.

- Exit 0 means all configured checks passed for that candidate. Exit 1 means a check failed. Exit 2 means verification needs more evidence or a coverage decision. Read `next`, `gaps` and the failing stage output.
- A coverage change may need an exact approval token. Describe the property or test affected. Use a token only with explicit approval. A removed proof is a change in coverage even when the Rust is unchanged.
- Use `qedup check <unit> --json` to diagnose one unit. Use `verify --full` when comparing against a fresh execution of every stage on the same inputs. A clean verified commit can be retained with `verify --pin`.
- Use cross-run receipts only in a controlled environment with a valid immutable `QEDUP_ENVIRONMENT_ID`. For parallel jobs distinguish `--workers` from per-unit `--jobs` and keep the memory reservation within the host budget.
