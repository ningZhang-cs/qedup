"""PR verification and content-addressed, repository-local baseline evidence."""

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import tomllib
from pathlib import Path, PurePosixPath

from .core import (
    GIT_INPUTS,
    Problem,
    Project,
    capture,
    check_id,
    digest,
    inside,
    lock,
    read_toml,
    save_json,
    sha,
)
from .plan import affected, unit_config

PIN_SCHEMA = 1
HASH = re.compile(r"[a-f0-9]{64}$")
PAGE_NAMES = ("Spec.lean", "Refines.lean", "Counterexamples.lean", "unit.toml")


def _git(project, *args):
    return capture(["git", *args], project.root)


def _coverage(uid, cfg, pages):
    """Coverage names survive source edits and are scoped by actual logical unit."""
    fields = {"unit": [uid], "root": cfg.get("extract", {}).get("roots", [])}
    for field in ("spec", "theorem"):
        val = cfg.get("proof", {}).get(field)
        fields[field] = [val] if val else []
    fields["test"] = [t["target"] + ":" + t["case"] for t in cfg.get("test", [])]
    fields["boundary"] = [
        b["symbol"] + " -> " + b["contract"] for b in cfg.get("boundary", [])
    ]
    fields["page"] = sorted(name for name in pages if name.endswith(".lean"))
    return sorted(
        f"{uid} | {kind} | {name}" for kind, values in fields.items() for name in values
    )


def _blobs(project, objects):
    """One Git process for all base configs, including files absent from the candidate."""
    ids = sorted(set(objects))
    if not ids:
        return {}
    proc = subprocess.run(
        ["git", "cat-file", "--batch"],
        cwd=project.root,
        input="".join(f"{oid}\n" for oid in ids).encode(),
        capture_output=True,
        check=True,
    )
    result, pos = {}, 0
    for expected in ids:
        end = proc.stdout.index(b"\n", pos)
        obj, kind, length = proc.stdout[pos:end].split()
        if obj.decode() != expected or kind != b"blob":
            raise Problem("unreadable Git baseline object: " + expected)
        pos = end + 1
        result[expected] = tomllib.loads(proc.stdout[pos : pos + int(length)].decode())
        pos += int(length) + 1
    return result


def _base_inventory(project, commit):
    tree = _git(project, "ls-tree", "-rz", commit, "--", "qedup.toml")
    cfg = {}
    if tree:
        oid = tree.split(b"\t", 1)[0].split()[-1].decode()
        cfg = _blobs(project, [oid])[oid]
    folder = PurePosixPath(cfg.get("proof_root", "proofs"))
    if folder.is_absolute() or ".." in folder.parts or not folder.parts:
        raise Problem("invalid baseline proof_root")
    pages, configs = {}, {}
    for entry in _git(project, "ls-tree", "-rz", commit, "--", str(folder)).split(
        b"\0"
    ):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        path = PurePosixPath(os.fsdecode(name))
        if path.name not in PAGE_NAMES or folder not in path.parents:
            continue
        uid = "::".join(path.relative_to(folder).parent.parts)
        if uid:
            pages.setdefault(check_id(uid), set()).add(path.name)
            if path.name == "unit.toml":
                configs[uid] = meta.split()[-1].decode()
    values = _blobs(project, configs.values())
    return cfg, {
        uid: _coverage(uid, values.get(configs.get(uid), {}), names)
        for uid, names in pages.items()
        if {"Spec.lean", "unit.toml"} & names
    }


def _inventory(project):
    return {
        u: _coverage(
            u,
            unit_config(project, u),
            [n for n in PAGE_NAMES if (project.unitdir(u) / n).is_file()],
        )
        for u in project.units()
    }


def _snapshot(project):
    files = project.files()
    names = set(files)
    for uid in project.units():
        for file in project.unitdir(uid).glob("*"):
            if (
                file.name in PAGE_NAMES
                and str(file.relative_to(project.root)) not in names
            ):
                raise Problem(
                    f"ignored proof input {file}; add it to Git or remove the ignore rule"
                )
    config = project.root / "qedup.toml"
    if read_toml(config) != project.cfg:
        raise Problem(
            "verification configuration changed while taking the input snapshot"
        )
    if config.exists() and "qedup.toml" not in names:
        raise Problem("ignored qedup.toml must be included in Git inputs")
    entries = project.hashes(files)
    extras = project.extra_inputs()
    stats = {n: (project.root / n).stat() for n in entries.keys() | extras.keys()}
    # The action identity hashes bytes; file stamps additionally detect a write
    # and restoration of the original bytes while the command was running.
    guard = digest(
        {
            n: (st.st_dev, st.st_ino, st.st_mode, st.st_ctime_ns, st.st_mtime_ns)
            for n, st in stats.items()
        }
    )
    modes = {n: st.st_mode & 0o777 for n, st in stats.items()}
    flagged = any(
        rec and (rec[:1].islower() or rec.startswith(b"S "))
        for rec in _git(project, "ls-files", "-v", "-z", *GIT_INPUTS).split(b"\0")
    )
    changes = _git(
        project, "status", "--porcelain=v1", "-z", "--untracked-files=all", *GIT_INPUTS
    )
    staged = _git(
        project, "diff", "--cached", "--raw", "--no-abbrev", "-z", "HEAD", *GIT_INPUTS
    )
    return {
        "head": _git(project, "rev-parse", "HEAD").decode().strip(),
        "workspace": digest([entries, modes, extras]),
        "input_guard": guard,
        "dirty": bool(changes) or flagged,
        "git_visibility_limited": flagged,
        "index_delta": digest(staged.hex()),
    }


def _commit_mismatch(project, commit):
    """Pin actual checkout bytes and executable modes, even under Git clean filters."""
    algorithm = _git(project, "rev-parse", "--show-object-format").decode().strip()
    for entry in _git(project, "ls-tree", "-rz", commit).split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        mode, kind, oid = meta.split()
        path = Path(os.fsdecode(name))
        if path.parts[0] in {".qedup", ".lake", "target"}:
            continue
        source = project.root / path
        if kind != b"blob" or source.is_symlink() or not source.is_file():
            return str(path)
        st = source.stat()
        if (mode == b"100755") != bool(st.st_mode & 0o100):
            return str(path)
        h = hashlib.new(algorithm)
        h.update(f"blob {st.st_size}\0".encode())
        with source.open("rb") as f:
            hashlib.file_digest(f, lambda h=h: h)
        if h.hexdigest() != oid.decode():
            return str(path)
    return None


def _coverage_delta(old, new, base):
    before = {v for unit in old.values() for v in unit}
    after = {v for unit in new.values() for v in unit}
    removed, added = sorted(before - after), sorted(after - before)
    # A newly introduced assumption narrows what the project establishes.
    assumptions = [
        x for x in added if " | boundary | " in x and x.split(" | ", 1)[0] in old
    ]
    token = (
        digest([base, sorted(before), sorted(after)])
        if removed or assumptions
        else None
    )
    return {
        "added": added,
        "removed": removed,
        "new_assumptions": assumptions,
        "token": token,
        "policy_token": digest([sorted(before), sorted(after)]) if token else None,
        "migrations": [],
    }


def _policy(config):
    policy = config.get("coverage", {})
    if not isinstance(policy, dict):
        raise Problem("[coverage] must be a table")
    approvals = policy.get("approvals", [])
    if not isinstance(approvals, list) or not all(
        isinstance(x, str) and HASH.fullmatch(x) for x in approvals
    ):
        raise Problem("[coverage].approvals must contain exact coverage policy tokens")
    migrations = policy.get("migrations", [])
    if not isinstance(migrations, list) or not all(
        isinstance(m, dict)
        and set(m) == {"from", "to", "reason"}
        and all(isinstance(v, str) and v.strip() for v in m.values())
        for m in migrations
    ):
        raise Problem("coverage.migrations must contain from, to and reason strings")
    return approvals, migrations


def _approval(project, base_config, changes, requested):
    token = changes["token"]
    if requested and requested != token:
        raise Problem("--accept-coverage does not match this base and coverage change")
    approved, baseline_moves = _policy(base_config)
    _, candidate_moves = _policy(project.cfg)
    seen_from, seen_to, trusted = set(), set(), set()
    for move in [*baseline_moves, *candidate_moves]:
        if move["from"] not in changes["removed"]:
            continue
        if any(
            all(record[k] == move[k] for k in move) for record in changes["migrations"]
        ):
            continue
        if (
            move["to"] not in changes["added"]
            or move["to"] in seen_to
            or move["from"] in seen_from
        ):
            raise Problem(
                "coverage migration must map a removed item to a unique added item"
            )
        if move["from"].split(" | ", 2)[1] != move["to"].split(" | ", 2)[1]:
            raise Problem("coverage migration must preserve the coverage kind")
        seen_from.add(move["from"])
        seen_to.add(move["to"])
        reviewed = move in baseline_moves
        if reviewed:
            trusted.add(move["from"])
        changes["migrations"].append({**move, "preapproved": reviewed})
    if token and requested == token:
        return "explicit-token"
    if token and changes["policy_token"] in approved:
        return "base-policy"
    if token and not changes["new_assumptions"] and trusted == set(changes["removed"]):
        return "base-migrations"
    return "required" if token else "unnecessary"


def _baseline_store(project):
    from .resources import store_root

    return store_root(project) / "baselines"


def _plain_member(name):
    path = PurePosixPath(name)
    return bool(
        path.parts
        and not path.is_absolute()
        and ".." not in path.parts
        and str(path) == name
        and path.name != "receipt.json"
    )


def _checked_receipt(raw, expected_key):
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise Problem("invalid stage receipt format")
    fields = {k: v for k, v in data.items() if k != "integrity"}
    if (
        data.get("integrity") != digest(fields)
        or data.get("key") != expected_key
        or not isinstance(data.get("files"), dict)
        or not data["files"]
        or any(
            not _plain_member(n) or not HASH.fullmatch(v)
            for n, v in data["files"].items()
        )
    ):
        raise Problem("invalid stage receipt or file inventory")
    return data


def _object(store, oid):
    if not isinstance(oid, str) or not HASH.fullmatch(oid):
        raise Problem("invalid baseline content address")
    return store / "objects" / oid[:2] / oid


def _archive(store, source, oid):
    dest = _object(store, oid)
    if dest.is_file() and not dest.is_symlink() and sha(dest) == oid:
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as f:
        tmp = Path(f.name)
    try:
        shutil.copyfile(source, tmp)
        if sha(tmp) != oid:
            raise Problem(
                "stage output changed before baseline publication: " + str(source)
            )
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def _read_pin(store, commit, variant, env_id, expected_coverage, requested):
    latest = store / "refs" / commit
    if requested is None and not latest.exists():
        return None, {"status": "absent", "commit": commit}
    slot = digest([variant, env_id])
    path = latest / slot
    if not path.is_file():
        path = latest / "latest"
    try:
        ref = (
            requested
            if requested is not None
            else json.loads(path.read_bytes())["manifest"]
        )
        if not HASH.fullmatch(ref):
            raise Problem("invalid baseline reference")
        rec = json.loads((store / "manifests" / (ref + ".json")).read_bytes())
        if (
            digest(rec) != ref
            or rec["schema"] != PIN_SCHEMA
            or rec["commit"] != commit
            or rec["coverage"] != expected_coverage
            or set(rec["stages"]) != set(expected_coverage)
        ):
            raise Problem("baseline identity, schema or Git inventory mismatch")
        checked = set()
        for uid, stages in rec["stages"].items():
            check_id(uid)
            if not isinstance(stages, dict) or not stages:
                raise Problem("baseline misses checked stages for " + uid)
            for name, entry in stages.items():
                if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
                    raise Problem("invalid baseline stage name")
                receipt = _object(store, entry["receipt"])
                if receipt.is_symlink() or sha(receipt) != entry["receipt"]:
                    raise Problem("baseline receipt digest mismatch")
                data = _checked_receipt(receipt.read_bytes(), entry["key"])
                for oid in set(data["files"].values()) - checked:
                    obj = _object(store, oid)
                    if obj.is_symlink() or sha(obj) != oid:
                        raise Problem("baseline artifact digest mismatch")
                    checked.add(oid)
        return rec, {
            "status": "verified",
            "commit": commit,
            "manifest": ref,
            "environment_matches": rec["environment"] == env_id and bool(env_id),
            "variant_matches": rec["variant"] == variant,
        }
    except (
        FileNotFoundError,
        KeyError,
        TypeError,
        ValueError,
        OSError,
        Problem,
    ) as exc:
        return None, {"status": "unverifiable", "commit": commit, "reason": str(exc)}


def _seed(project, store, rec):
    """Seed missing local stages only; the backend still checks the current key and every byte."""
    if not rec or rec["origin_workspace"] != str(project.root):
        return set()
    seeded = set()
    current = set(project.units())
    for uid, stages in rec["stages"].items():
        if uid not in current:
            continue
        home = project.cache / "units" / project.lean_name(uid)
        for name, entry in stages.items():
            target = home / name
            if target.exists():
                continue
            receipt = _object(store, entry["receipt"])
            data = _checked_receipt(receipt.read_bytes(), entry["key"])
            home.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=home) as tmp:
                folder = Path(tmp) / "stage"
                folder.mkdir()
                for filename, oid in data["files"].items():
                    dest = inside(folder, filename)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(_object(store, oid), dest)
                shutil.copyfile(receipt, folder / "receipt.json")
                folder.rename(target)
            seeded.add((uid, name, entry["key"]))
    return seeded


def _make_pin(project, store, snapshot, inventory, rows):
    stages = {}
    for unit in rows:
        uid = unit["unit"]
        stages[uid] = {}
        for stage in unit["stages"]:
            receipt = Path(stage["evidence"])
            if receipt.is_symlink() or receipt.name != "receipt.json":
                raise Problem("expected local atomic stage receipt")
            data = _checked_receipt(receipt.read_bytes(), stage["key"])
            for filename, oid in data["files"].items():
                source = inside(receipt.parent, filename)
                _archive(store, source, oid)
            oid = sha(receipt)
            _archive(store, receipt, oid)
            stages[uid][stage["stage"]] = {"key": stage["key"], "receipt": oid}
        if not stages[uid]:
            raise Problem("checked unit has no stage evidence: " + uid)
    if set(stages) != set(inventory):
        raise Problem("cannot pin incomplete coverage inventory")
    return {
        "schema": PIN_SCHEMA,
        "commit": snapshot["head"],
        "candidate": snapshot,
        "origin_workspace": str(project.root),
        "environment": os.getenv("QEDUP_ENVIRONMENT_ID", ""),
        "variant": project.variant(),
        "coverage": inventory,
        "stages": stages,
    }


def verify_pr(
    project,
    base,
    *,
    jobs=1,
    workers=1,
    memory_mib=None,
    full=False,
    pin=False,
    accept_coverage=None,
    baseline_manifest=None,
):
    """Serialize reports with workspace checks. An interrupted start remains visible."""
    with lock(project.cache / "check.lock"):
        # Another operation may have held the lock while the PR updated its configuration.
        project = Project(project.root)
        path = project.cache / "last-verification.json"
        start = {
            "base_ref": base,
            "status": "started",
            "pid": os.getpid(),
            "started_ns": time.time_ns(),
        }
        save_json(path, start)
        try:
            report = _verify_locked(
                project,
                base,
                jobs=jobs,
                workers=workers,
                memory_mib=memory_mib,
                full=full,
                pin=pin,
                accept_coverage=accept_coverage,
                baseline_manifest=baseline_manifest,
            )
        except (
            Problem,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            subprocess.SubprocessError,
        ) as exc:
            save_json(
                path,
                {
                    **start,
                    "status": "failed",
                    "finished_ns": time.time_ns(),
                    "error": str(exc),
                },
            )
            raise
        save_json(path, {**start, **report, "finished_ns": time.time_ns()})
        return report


def last_verification(project):
    """Historical diagnostic only. It never grants current verification status."""
    path = project.cache / "last-verification.json"
    if not path.is_file():
        return None
    return json.loads(path.read_bytes())


def _verify_locked(
    project,
    base,
    *,
    jobs,
    workers,
    memory_mib,
    full,
    pin,
    accept_coverage,
    baseline_manifest,
):
    from .backend import check_many
    from .resources import BudgetUnavailable

    begin = _snapshot(project)
    plan = affected(project, base)
    commit = plan["base"]
    base_config, old = _base_inventory(project, commit)
    current = _inventory(project)
    delta = _coverage_delta(old, current, commit)
    delta["approval"] = _approval(project, base_config, delta, accept_coverage)
    delta["definition_inputs_changed"] = [
        name
        for name in plan["changes"]
        if PurePosixPath(name).suffix in {".rs", ".lean", ".toml"}
        or PurePosixPath(name).name
        in {"Cargo.lock", "lean-toolchain", "rust-toolchain", "lake-manifest.json"}
    ]
    delta["review_note"] = (
        "Compare changed production and proof statements with the intended user property; "
        "stable declaration names do not establish semantic equivalence."
    )
    store = _baseline_store(project)
    env_id = os.getenv("QEDUP_ENVIRONMENT_ID", "")
    rec, history = _read_pin(
        store, commit, project.variant(), env_id, old, baseline_manifest
    )
    report = {
        "base": commit,
        "base_ref": base,
        "candidate": begin,
        "baseline": history,
        "scope": current,
        "coverage": delta,
        "selection": plan["plan"],
        "units": [],
        "status": "incomplete",
        "mode": "full" if full else "incremental",
        "gaps": [],
    }
    if baseline_manifest is not None and not rec:
        report["gaps"].append(
            "the explicitly requested baseline manifest could not be verified against the selected commit"
        )
    if not current:
        report["gaps"].append(
            "no candidate verification units; add a unit and its property"
        )
    if delta["approval"] == "required":
        report["gaps"].append("coverage loss or new assumptions need review")
        report["next"] = (
            f"qedup verify --base {shlex.quote(base)} --accept-coverage {delta['token']} --json"
        )
    if pin and begin["dirty"]:
        report["gaps"].append("--pin requires a clean committed candidate")
    if report["gaps"]:
        return report
    seeded = set()
    if (
        not full
        and rec
        and history["environment_matches"]
        and history["variant_matches"]
    ):
        seeded = _seed(project, store, rec)
    try:
        result = check_many(
            project,
            sorted(current),
            jobs,
            full=full,
            workers=workers,
            memory_mib=memory_mib,
        )
    except BudgetUnavailable as exc:
        report["gaps"].append(str(exc))
        report["next"] = (
            "free the reported resources or adjust the CPU and memory budget, then repeat verify"
        )
        return report
    except Problem as exc:
        report.update(
            status="failed",
            error=str(exc),
            next="inspect the first failing stage and its log",
        )
        return report
    report["units"] = result["units"]
    report["execution"] = {
        k: v for k, v in result.items() if k not in {"units", "status"}
    }
    for unit in report["units"]:
        for stage in unit["stages"]:
            if (unit["unit"], stage["stage"], stage["key"]) in seeded and stage[
                "action"
            ] == "reuse":
                stage["source_baseline"] = history["manifest"]
    if result["status"] != "checked" or {u["unit"] for u in result["units"]} != set(
        current
    ):
        report["gaps"].append("one or more configured units lack a successful check")
        return report
    archive = None
    want_pin = pin or (
        begin["head"] == commit
        and not begin["dirty"]
        and (
            not rec
            or rec["variant"] != project.variant()
            or rec["environment"] != env_id
        )
    )
    if want_pin and (mismatch := _commit_mismatch(project, begin["head"])):
        report["pin_skipped"] = (
            f"checkout differs from Git blob or executable mode: {mismatch}"
        )
        if pin:
            report["gaps"].append(report["pin_skipped"])
            return report
        want_pin = False
    if want_pin:
        archive = _make_pin(project, store, begin, current, result["units"])
    if _snapshot(project) != begin:
        raise Problem(
            "candidate changed during PR verification; retry on a stable tree"
        )
    if archive:
        fingerprint = digest(archive)
        save_json(store / "manifests" / (fingerprint + ".json"), archive)
        slot = digest([project.variant(), env_id])
        refs = store / "refs" / begin["head"]
        for name in (slot, "latest"):
            save_json(refs / name, {"manifest": fingerprint})
        report["pinned"] = {"commit": begin["head"], "manifest": fingerprint}
    report["status"] = "passed"
    return report
