"""Workspace identity, bounded diagnostic output and atomic local evidence."""

import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from contextvars import ContextVar
from pathlib import Path

GIT_INPUTS = ["--", ".", ":(exclude).qedup", ":(exclude)target", ":(exclude).lake"]


class Problem(Exception):
    pass


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_toml(path):
    return tomllib.loads(path.read_text()) if path.is_file() else {}


def inside(root, path):
    resolved = (root / path).resolve()
    if not resolved.is_relative_to(root):
        raise Problem(f"path outside workspace: {path}")
    return resolved


_child_locks = ContextVar("qedup_child_locks", default=())


def inherited_fds():
    return _child_locks.get()


@contextlib.contextmanager
def child_holds(fd):
    """Keep the same flock alive if the verification driver dies before its tool."""
    token = _child_locks.set((*inherited_fds(), fd))
    try:
        yield
    finally:
        _child_locks.reset(token)


def capture(argv, cwd, env=None):
    p = subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        capture_output=True,
        check=False,
        pass_fds=inherited_fds(),
    )
    if p.returncode:
        raise Problem(
            f"{argv[0]} exited {p.returncode}: {p.stderr[-2400:].decode(errors='replace')}"
        )
    return p.stdout


def save_json(path, value):
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        json.dump(value, f, sort_keys=True)
        temp = Path(f.name)
    os.replace(temp, path)


@contextlib.contextmanager
def lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        with child_holds(f.fileno()):
            yield


def tool(cfg, name):
    value = os.environ.get(
        "QEDUP_" + name.upper(), cfg.get("tools", {}).get(name, name)
    )
    found = shutil.which(value)
    if not found:
        raise Problem(
            f"missing tool {name}; set QEDUP_{name.upper()} or [tools].{name}"
        )
    return str(Path(found).absolute())


def check_id(unit):
    if not re.fullmatch(r"[A-Za-z_][\w-]*(?:::[A-Za-z_]\w*)*", unit, re.ASCII):
        raise Problem(f"invalid unit id: {unit}")
    return unit


class Project:
    def __init__(self, cwd):
        self.root = Path(
            capture(["git", "rev-parse", "--show-toplevel"], cwd).decode().strip()
        ).resolve()
        self.cfg = read_toml(self.root / "qedup.toml")
        self.proofs = inside(self.root, self.cfg.get("proof_root", "proofs"))
        relative = self.proofs.relative_to(self.root)
        if not relative.parts or relative.parts[0] in {
            ".git",
            ".qedup",
            ".lake",
            "target",
        }:
            raise Problem("proof_root must be a dedicated source directory")
        self.cache = inside(self.root, ".qedup")
        self._hashes = {}
        self.pending = None

    def unitdir(self, uid):
        return inside(self.proofs, Path(*check_id(uid).split("::")))

    def units(self):
        result = set()
        for name in ("Spec.lean", "unit.toml"):
            for f in self.proofs.rglob(name):
                result.add(check_id("::".join(f.parent.relative_to(self.proofs).parts)))
        return sorted(result)

    def files(self):
        raw = capture(
            [
                "git",
                "ls-files",
                "-z",
                "--cached",
                "--others",
                "--exclude-standard",
                *GIT_INPUTS,
            ],
            self.root,
        )
        return sorted(
            {
                os.fsdecode(n)
                for n in raw.split(b"\0")
                if n
                and os.fsdecode(n).split("/")[0] not in {".qedup", "target", ".lake"}
            }
        )

    def extra_inputs(self):
        result = {}
        for name in self.cfg.get("extra_inputs", []):
            path = inside(self.root, name)
            if not path.is_file():
                raise Problem(f"missing declared resource: {name}")
            result[name] = self.hash_file(path)
        return result

    def hashes(self, names):
        result = {}
        for name in names:
            p = self.root / name
            if p.is_symlink():
                raise Problem(f"declare a workspace without symlinked inputs: {name}")
            if p.is_dir():
                raise Problem(f"nested repository needs a separate unit: {name}")
            if p.is_file():
                result[name] = self.hash_file(p)
        return result

    def lean_name(self, uid):
        return "Q" + digest(uid)[:16]

    def variant(self):
        return {
            k: self.cfg.get(k, default)
            for k, default in (
                ("features", []),
                ("no_default_features", False),
                ("target", ""),
            )
        }

    def cargo_flags(self):
        v = self.variant()
        flags = ["--offline", "--locked"]
        if v["features"]:
            flags += ["--features", ",".join(v["features"])]
        if v["no_default_features"]:
            flags.append("--no-default-features")
        if v["target"]:
            flags += ["--target", v["target"]]
        return flags

    def hash_file(self, p):
        st = p.stat()
        stamp = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        if self._hashes.get(p, (None,))[0] != stamp:
            self._hashes[p] = (stamp, sha(p))
        return self._hashes[p][1]
