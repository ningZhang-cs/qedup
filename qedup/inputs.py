"""Conservative Cargo path-dependency closures shared by planning and execution."""

from pathlib import Path


class Inputs:
    def __init__(self, project, packages):
        self.project = project
        self.folders = {
            p["name"]: Path(p["manifest_path"]).parent.resolve() for p in packages
        }
        self._closures = {}
        self._owners = {}
        by_path = {v: k for k, v in self.folders.items()}
        self.by_path = by_path
        self.edges = {}
        for p in packages:
            deps = set()
            for dep in p["dependencies"]:
                if dep.get("path"):
                    path = Path(dep["path"]).resolve()
                    if path not in by_path:
                        # Out-of-workspace build inputs need an explicit immutable environment.
                        self.edges[p["name"]] = set(self.folders)
                        break
                    deps.add(by_path[path])
            else:
                self.edges[p["name"]] = deps

    def closure(self, package):
        if package in self._closures:
            return self._closures[package]
        selected, todo = set(), [package]
        while todo:
            item = todo.pop()
            if item not in selected:
                selected.add(item)
                todo.extend(self.edges.get(item, ()))
        self._closures[package] = selected
        return selected

    def owner(self, name):
        directory = (self.project.root / name).parent
        if directory not in self._owners:
            owner = None
            for folder in (directory, *directory.parents):
                # Files at the workspace root may configure every member, even
                # when the root itself is also a Cargo package.
                if folder == self.project.root:
                    break
                if folder in self.by_path:
                    owner = self.by_path[folder]
                    break
            self._owners[directory] = owner
        return self._owners[directory]

    def relevant(self, name, package):
        # Build configuration can change the graph itself. Re-evaluate every unit.
        if Path(name).name in {
            "Cargo.toml",
            "Cargo.lock",
            "qedup.toml",
            "rust-toolchain",
            "rust-toolchain.toml",
        }:
            return True
        owner = self.owner(name)
        return owner is None or owner in self.closure(package)
