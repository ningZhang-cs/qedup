---
name: qedup-plan
description: Plan verification after a Git diff with qedup, including changed call sites, deleted units, proof consumers and unknown inputs.
---
Run `qedup affected --base <base> --json` with the actual review base. For each selected unit inspect reason and the dependency ordering. Include untracked candidate files and both sides of renames in your interpretation. Unchanged means no diff impact found, not a successful receipt. A broad plan is expected for unknown workspace inputs. Do not switch to isolated package inputs solely to reduce the plan. Identify new user-visible behavior that has no corresponding assertion; no build graph can infer a new business specification.
