---
name: qedup-discover
description: Find the compiled Rust module for a proposed proof or explain an existing qedup unit, its production roots, assumptions and prior evidence.
---
Run `qedup discover --json` in the workspace. Match the package and compiled variant; a filesystem path may name several inline modules. For a configured unit run `qedup explain <unit> --json`. Report the actual Rust roots, generated Lean bindings, checked theorem and boundary contracts separately. Explain receipts are historical; use check for a current result. Surface unresolved modules or missing tools explicitly.
