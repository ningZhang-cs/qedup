"""Local, single-user resource management for one Git repository and its worktrees."""

import contextlib
import ctypes
import errno
import fcntl
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import copy_context
from pathlib import Path

from .core import Problem, capture, child_holds, digest, lock, save_json, sha


def store_root(project):
    cached = getattr(project, "_shared_root", None)
    if cached is None:
        path = capture(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            project.root,
        )
        cached = Path(os.fsdecode(path.rstrip(b"\n"))) / "qedup-v2"
        if cached.is_symlink():
            raise Problem("shared store may not be a symlink")
        project._shared_root = cached
    return cached


def shared_enabled(project):
    flag = os.environ.get("QEDUP_SHARED_CACHE")
    if flag is None:
        flag = project.cfg.get("shared_cache", False)
        if not isinstance(flag, bool):
            raise Problem("shared_cache must be a boolean")
    elif flag not in {"0", "1"}:
        raise Problem("QEDUP_SHARED_CACHE must be 0 or 1")
    return flag in {True, "1"} and bool(os.environ.get("QEDUP_ENVIRONMENT_ID"))


@contextlib.contextmanager
def gate(path, *, exclusive=True, block=True):
    """Never unlink an inode used as a named lock. SIGKILL releases flock."""
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    with path.open("a") as handle:
        try:
            fcntl.flock(handle, mode if block else mode | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            with child_holds(handle.fileno()):
                yield True


def _linux_controller(name):
    # Unified cgroup mounts may expose the process group as the mount root.
    base = Path("/sys/fs/cgroup")
    groups = [base]
    try:
        for line in Path("/proc/self/cgroup").read_text().splitlines():
            if line.startswith("0::"):
                group = (base / line[3:].lstrip("/")).resolve()
                if group.is_relative_to(base):
                    groups.extend(
                        p for p in [group, *group.parents] if p.is_relative_to(base)
                    )
    except OSError:
        pass
    for parent in set(groups):
        try:
            yield (parent / name).read_text().strip(), parent
        except OSError:
            continue


def host_capacity():
    cpus = (
        len(os.sched_getaffinity(0))
        if hasattr(os, "sched_getaffinity")
        else (os.cpu_count() or 1)
    )
    memory = None
    if sys.platform.startswith("linux"):
        for value, _ in _linux_controller("cpu.max"):
            quota, period = value.split()
            if quota != "max":
                cpus = min(cpus, max(1, int(quota) // int(period)))
        meminfo = Path("/proc/meminfo").read_text()
        match = re.search(r"^MemAvailable:\s*(\d+) kB", meminfo, re.MULTILINE)
        if match:
            memory = int(match[1]) // 1024
        for value, directory in _linux_controller("memory.max"):
            if value != "max":
                current = int((directory / "memory.current").read_text())
                headroom = max(0, int(value) - current) // (1024 * 1024)
                memory = headroom if memory is None else min(memory, headroom)
    elif sys.platform == "darwin":
        stats = subprocess.run(
            ["/usr/bin/vm_stat"], capture_output=True, text=True, check=False
        ).stdout
        pagesize = re.search(r"page size of (\d+) bytes", stats)
        pages = re.findall(r"^Pages (?:free|inactive):\s*(\d+)", stats, re.MULTILINE)
        if pagesize and pages:
            memory = sum(map(int, pages)) * int(pagesize[1]) // (1024 * 1024)
    return cpus, memory


class BudgetUnavailable(Problem):
    """A unit cannot be admitted using the currently available resources."""


def budget(jobs, workers, memory_mib, unit_mib):
    for name, value in {
        "jobs": jobs,
        "workers": workers,
        "unit_memory_mib": unit_mib,
    }.items():
        if type(value) is not int or value < 1:
            raise Problem(f"{name} must be a positive integer")
    if memory_mib is not None and (type(memory_mib) is not int or memory_mib < 1):
        raise Problem("memory_mib must be a positive integer")
    cpus, free = host_capacity()
    memory = memory_mib
    if free is not None:
        memory = free if memory is None else min(memory, free)
    if memory is None:
        # Unknown kernel headroom: conservative single-slot admission.
        memory = unit_mib
    slots = min(workers, cpus // jobs, memory // unit_mib)
    if slots < 1:
        raise BudgetUnavailable(
            f"one unit reserves {jobs} CPUs and {unit_mib} MiB; available budget "
            f"is {cpus} CPUs and {memory} MiB. Adjust threads or the measured unit reservation."
        )
    return {
        "requested_workers": workers,
        "workers": slots,
        "threads_per_worker": jobs,
        "cpu_budget": cpus,
        "memory_budget_mib": memory,
        "unit_memory_mib": unit_mib,
    }


@contextlib.contextmanager
def reservation(project, uid, limits):
    """Coordinate admissions from concurrently running worktrees of the same repo."""
    if project is None:
        yield
        return
    directory = store_root(project) / "leases"
    directory.mkdir(parents=True, exist_ok=True)
    guard = directory / "registry.lock"
    owned = None
    while owned is None:
        with lock(guard):
            cpu = used_memory = 0
            for name in directory.glob("*.lease"):
                with name.open("r") as f:
                    try:
                        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        info = json.load(f)
                        cpu += info["threads"]
                        used_memory += info["memory_mib"]
                    else:
                        name.unlink()
            threads, memory = limits["threads_per_worker"], limits["unit_memory_mib"]
            if (
                cpu + threads <= limits["cpu_budget"]
                and used_memory + memory <= limits["memory_budget_mib"]
            ):
                owned = tempfile.NamedTemporaryFile(  # noqa: SIM115 - held across the yielded action
                    dir=directory, suffix=".lease", mode="w", delete=False
                )
                fcntl.flock(owned, fcntl.LOCK_EX)
                json.dump(
                    {
                        "pid": os.getpid(),
                        "unit": uid,
                        "threads": threads,
                        "memory_mib": memory,
                    },
                    owned,
                )
                owned.flush()
        if owned is None:
            time.sleep(0.10)
    try:
        with child_holds(owned.fileno()):
            yield
    finally:
        with lock(guard):
            Path(owned.name).unlink(missing_ok=True)
            owned.close()


def run_units(
    graph,
    goals,
    run_unit,
    *,
    jobs=1,
    workers=1,
    memory_mib=None,
    unit_mib=2304,
    project=None,
):
    """Schedule the union of prerequisite DAGs once. Only ready nodes occupy slots."""
    from .plan import order  # discovery also uses gate()

    if project is not None:
        unit_mib = project.cfg.get("unit_memory_mib", unit_mib)
    limits = budget(jobs, workers, memory_mib, unit_mib)
    sequence = order(graph, goals)
    outputs = {}
    if not sequence:
        return outputs, limits
    pending = {u: len(set(graph[u])) for u in sequence}
    children = {u: [] for u in sequence}
    for u in sequence:
        for dep in set(graph[u]):
            children[dep].append(u)
    ready = deque(u for u in sequence if not pending[u])
    active = {}

    def execute(uid, ancestors):
        with reservation(project, uid, limits):
            return run_unit(uid, ancestors)

    with ThreadPoolExecutor(max_workers=limits["workers"]) as pool:
        while ready or active:
            while ready and len(active) < limits["workers"]:
                u = ready.popleft()
                deps = [outputs[k] for k in order(graph, graph[u])]
                active[pool.submit(copy_context().run, execute, u, deps)] = u
            done, _ = wait(active, return_when=FIRST_COMPLETED)
            for future in done:
                u = active.pop(future)
                outputs[u] = future.result()
                for child in children[u]:
                    pending[child] -= 1
                    if not pending[child]:
                        ready.append(child)
    return {u: outputs[u] for u in sequence}, limits


def _action_lock(root, key):
    # Only 256 durable lock inodes; an uncommon collision just serializes producers.
    if not re.fullmatch("[0-9a-f]{64}", key):
        raise Problem("invalid shared action key")
    return root / "locks" / key[:2]


def _manifest(folder):
    files = {}
    for path in sorted(folder.rglob("*")):
        if path.is_symlink():
            raise Problem("shared output contains symlink: " + str(path))
        if path.is_file():
            files[path.relative_to(folder).as_posix()] = sha(path)
        elif not path.is_dir():
            raise Problem("unsupported shared output: " + str(path))
    return files


def _read_object(folder, key):
    try:
        record = json.loads((folder / "record.json").read_text())
        seal = record.pop("integrity")
        if (
            record["key"] == key
            and digest(record) == seal
            and record["files"]
            and _manifest(folder / "data") == record["files"]
        ):
            return record
    except (Problem, ValueError, KeyError, TypeError, OSError):
        pass
    return None


def copy_private_file(source, target):
    """Prefer filesystem copy-on-write. Both resulting names can be mutated safely."""
    fallback = {
        errno.EXDEV,
        errno.ENOSYS,
        errno.ENOTTY,
        errno.EINVAL,
        errno.EOPNOTSUPP,
        errno.EPERM,
        errno.EACCES,
    }
    if sys.platform == "darwin":
        clone = getattr(ctypes.CDLL(None, use_errno=True), "clonefile", None)
        if clone is not None:
            if clone(os.fsencode(source), os.fsencode(target), 0) == 0:
                return target
            error = ctypes.get_errno()
            if error not in fallback:
                raise OSError(error, os.strerror(error), target)
    elif sys.platform.startswith("linux"):
        with open(source, "rb") as src, open(target, "xb") as dst:
            try:
                fcntl.ioctl(dst, 0x40049409, src.fileno())  # Linux FICLONE
            except OSError as exc:
                if exc.errno not in fallback:
                    raise
            else:
                shutil.copystat(source, target)
                return target
        Path(target).unlink()
    return shutil.copy2(source, target)


def shared_stage(project, key, local_folder, run):
    """Run a closed, relocatable action once. Never expose writable CAS hard links.

    The caller must hash or snapshot all inputs consumed by run before returning
    successfully. Mutable Rust tests and extra-workspace observations stay local.
    """
    if not shared_enabled(project):
        raise Problem("a shared action requires opt-in and a trusted environment ID")
    root = store_root(project)
    entry = root / "objects" / key
    work = root / "pending" / key
    with lock(_action_lock(root, key)):
        record = _read_object(entry, key)
        hit = record is not None
        if not hit:
            if entry.exists():
                shutil.rmtree(entry)
            if work.exists():
                shutil.rmtree(work)
            data = work / "data"
            data.mkdir(parents=True)
            try:
                detail = run(data)
                files = _manifest(data)
                if not files:
                    raise Problem("shared action produced no files")
                record = {
                    "key": key,
                    "files": files,
                    "detail": detail,
                    "producer": str(project.root),
                }
                save_json(work / "record.json", {**record, "integrity": digest(record)})
                entry.parent.mkdir(parents=True, exist_ok=True)
                work.rename(entry)
            finally:
                if work.exists():
                    shutil.rmtree(work)
        # Populate a fresh private stage; the caller seals its own receipt only
        # after the candidate input snapshot has been rechecked.
        if local_folder.exists() and any(local_folder.iterdir()):
            raise Problem("shared action destination must be an empty private stage")
        shutil.copytree(
            entry / "data",
            local_folder,
            dirs_exist_ok=True,
            copy_function=copy_private_file,
        )
        if _manifest(local_folder) != record["files"]:
            raise Problem("shared payload failed verification during materialization")
        os.utime(entry, None)
        return record["detail"], hit, record["producer"]


def _size(path):
    """Logical file bytes, counting each named file once; never follow links."""
    try:
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode):
            return info.st_size
        size = 0
        for parent, _, files in os.walk(path, followlinks=False):
            for name in files:
                try:
                    size += (Path(parent) / name).lstat().st_size
                except FileNotFoundError:
                    pass
        return size
    except FileNotFoundError:
        return 0


def _worktrees(project):
    raw = capture(["git", "worktree", "list", "--porcelain", "-z"], project.root)
    return [
        Path(os.fsdecode(row[9:]))
        for row in raw.split(b"\0")
        if row.startswith(b"worktree ")
    ]


def _children(path):
    if path.is_symlink():
        return []
    try:
        return list(path.iterdir())
    except (FileNotFoundError, NotADirectoryError):
        return []


def _inventory(project):
    root = store_root(project)
    rows = []

    def add(path, kind, guards=(), reason=None):
        if path.is_symlink():
            reason = "symlink retained"
        try:
            age = path.lstat().st_mtime_ns
        except FileNotFoundError:
            return
        rows.append(
            {
                "path": str(path),
                "kind": kind,
                "bytes": _size(path),
                "modified_ns": age,
                "guards": guards,
                "retain": reason,
            }
        )

    for name in ("objects", "pending"):
        node = root / name
        if node.is_symlink():
            add(node, "other", reason="symlink retained")
            continue
        for entry in _children(node):
            if re.fullmatch("[0-9a-f]{64}", entry.name):
                add(
                    entry,
                    "shared" if name == "objects" else "unfinished_shared",
                    [_action_lock(root, entry.name)],
                )
            else:
                add(entry, "other", reason="unknown shared object")
    add(root / "baselines", "baselines", reason="fixed baseline evidence")
    for entry in _children(root):
        if entry.name not in {"objects", "pending", "baselines"}:
            add(entry, "metadata", reason="lock, index or independent store metadata")
    for tree in _worktrees(project):
        local = tree / ".qedup"
        if local.is_symlink():
            add(local, "other", reason="symlink retained")
            continue
        guards = [local / "check.lock", local / "outputs.lock"]
        for entry in _children(local):
            if (
                entry.name in {"units", "doc"}
                and entry.is_dir()
                and not entry.is_symlink()
            ):
                for item in _children(entry):
                    add(
                        item,
                        "unit_artifacts" if entry.name == "units" else "rustdoc",
                        guards,
                    )
            elif entry.name == "cargo":
                add(entry, "cargo", guards)
            elif entry.name == "baselines":
                add(entry, "baselines", reason="fixed baseline evidence")
            else:
                add(
                    entry,
                    "metadata",
                    reason="lock, index or independent workspace metadata",
                )
    return rows


def storage(project, *, target_bytes=None, apply=False):
    """Inventory/evict generated data in the current repo's registered worktrees.

    An explicit target is for logical bytes across all categories. An action
    holds both the owning writer lock and its GC guard throughout deletion.
    """
    if target_bytes is not None and (type(target_bytes) is not int or target_bytes < 0):
        raise Problem("cache target must be a nonnegative number of bytes")
    if apply and target_bytes is None:
        raise Problem("cache eviction requires a target")
    rows = _inventory(project)
    totals = {}
    for row in rows:
        totals[row["kind"]] = totals.get(row["kind"], 0) + row["bytes"]
    before = sum(totals.values())
    result = {
        "store": str(store_root(project)),
        "bytes_by_kind": totals,
        "logical_bytes": before,
        "target_bytes": target_bytes,
        "applied": apply,
        "selected": [],
        "retained": [],
        "basis": "logical file bytes across registered worktrees",
    }
    if target_bytes is None:
        return result
    remaining = before
    for row in sorted(rows, key=lambda item: (item["modified_ns"], item["path"])):
        if remaining <= target_bytes:
            break
        if not row["bytes"]:
            continue
        path = Path(row["path"])
        reason = row["retain"]
        with contextlib.ExitStack() as stack:
            if not reason:
                for guard in row["guards"]:
                    if not stack.enter_context(gate(guard, block=False)):
                        reason = "active producer, validation or reader: " + str(guard)
                        break
            if reason:
                result["retained"].append(
                    {"path": str(path), "reason": reason, "bytes": row["bytes"]}
                )
                continue
            size = _size(path)
            if apply and size:
                if path.is_symlink():
                    raise Problem("cache path changed to a symlink: " + str(path))
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink(missing_ok=True)
            result["selected"].append(
                {"path": str(path), "kind": row["kind"], "bytes": size}
            )
            remaining -= size
    remaining = max(0, remaining)
    if apply:
        remaining = sum(row["bytes"] for row in _inventory(project))
    result.update(remaining_bytes=remaining, target_met=remaining <= target_bytes)
    return result
