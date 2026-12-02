---
name: qedup-plan
description: Plan verification from a Git diff with qedup and explain changed call sites, deleted units, proof consumers and unknown inputs.
---

Run `qedup affected --base <base> --json` with the actual review base. Read reasons and dependency order. The plan includes untracked candidate files and both sides of renames. Unknown inputs can select many units. Keep that conservative selection until package isolation is established.

Use `qedup verify --base <base> --json` when a delivery decision is needed. It checks current evidence even for units marked unchanged by the plan. Identify new user-observable behavior that still needs a property or test.
