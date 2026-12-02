---
name: qedup-verify
description: Execute a qedup unit and interpret exact Rust test, LLBC, Aeneas translation and Lean kernel evidence for an agent or CI handoff.
---
Run `qedup check <unit> --jobs <budget> --json` in the configured trusted build environment. The default budget is one job. Leave receipt reuse disabled unless the environment provider supplies a valid immutable QEDUP_ENVIRONMENT_ID. Record source provenance, Rust variant, stage actions, evidence paths and boundary assumptions. Exit 2 denotes an incomplete unit; exit 1 denotes failure. A checked theorem certifies its actual statement, not every caller or the behavior of an external boundary. Preserve the log for a failure; fix the first failing stage before rechecking.
