---
name: qedup-scaffold
description: Create a mirrored Rust verification unit in qedup, select concrete extraction roots, and configure an observable property and exact test cases.
---
Use discover to select a compiled module. Preview `qedup init <unit> --dry-run --json`; if creation is requested run the same command without --dry-run. Preserve handwritten files. Use the returned lean_module for imports. Choose a concrete free function from roots, write a predicate in Spec and a theorem directly relating it to the generated definition in Refines. Configure both fully qualified names. Exceptional opaque boundaries need an explicit contract referenced in the statement. Use exact Cargo test names; use a caller test for effects outside the function. Report unfinished obligations rather than inserting placeholders.
