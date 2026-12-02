"""Expose identical skills in a source checkout and an installed wheel."""

import importlib.resources
from pathlib import Path

from .core import Problem


def skills(destination):
    try:
        root = importlib.resources.files("qedup.skillpack")
    except ModuleNotFoundError:
        root = Path(__file__).resolve().parents[1] / "skills"
    names = sorted(
        p.name for p in root.iterdir() if p.name.startswith("qedup-") and p.is_dir()
    )
    if not names:
        raise Problem("skill pack missing from installation")
    if destination is None:
        return {"skills": names}
    destination = destination.resolve()
    files = []
    for name in names:
        for relative in ("SKILL.md", "agents/openai.yaml"):
            path = destination / name / relative
            data = root.joinpath(name).joinpath(relative).read_bytes()
            if path.is_symlink() or not path.resolve().is_relative_to(destination):
                raise Problem("unsafe skill destination: " + str(path))
            if path.exists() and path.read_bytes() != data:
                raise Problem("existing skill differs: " + str(path))
            files.append((path, data))
    for path, data in files:
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(data)
    return {"skills": names, "destination": str(destination)}
