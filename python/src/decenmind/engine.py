"""A model into a Godot or Unity project: the GLB is put where the engine's own importer takes it. No engine is started.

    python -m decenmind.engine <project folder> <name> <image> [--left X] [--back X] [--right X]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path, PurePosixPath
from typing import Any, List, Mapping, Optional, Union

from ._flow import free, invalid, write_whole
from .client import Client
from .errors import DecenMindError
from .types import Task

_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
#: Unity has no GLB importer of its own: one of these packages is.
UNITY_IMPORTERS = ("com.unity.cloud.gltfast", "com.atteneder.gltfast", "org.khronos.unitygltf")


def _engine(project: Path) -> str:
    if (project / "project.godot").is_file():
        return "godot"
    if (project / "ProjectSettings" / "ProjectVersion.txt").is_file():
        return "unity"
    raise invalid(f"{project} is neither a Godot project (project.godot) nor a Unity project (ProjectSettings)")


def _packages(project: Path) -> List[str]:
    try:
        d = json.loads((project / "Packages" / "manifest.json").read_text(encoding="utf-8-sig"))["dependencies"]
        return list(d) if isinstance(d, dict) else []
    except (OSError, ValueError, KeyError, TypeError):
        return []


def target(project: "Union[str, os.PathLike[str]]", name: str, *, folder: Optional[str] = None, overwrite: bool = False) -> Path:
    """Where the model ``name`` of a project goes, its folder made. ``E_INVALID`` when the engine would not import it
    there, or a file is there and not ``overwrite``. A file written over keeps what the engine keeps beside it (``.import``,
    ``.meta``), so scenes that use the model go on to."""
    root = Path(project).resolve()
    kind = _engine(root)
    if not _NAME.fullmatch(name) or name in ("con", "prn", "aux", "nul") or re.fullmatch(r"(com|lpt)[0-9]", name):
        raise invalid("a model's name is lower-case letters, digits and _, a letter first")
    parts = PurePosixPath((folder if folder is not None else "decenmind" if kind == "godot" else "Assets/DecenMind").replace("\\", "/"))
    if parts.is_absolute() or ".." in parts.parts or any(":" in p for p in parts.parts):
        raise invalid("the folder is one inside the project")
    where = (root / parts).resolve()
    if where != root and root not in where.parents:
        raise invalid("the folder is one inside the project")
    inside = where.relative_to(root).parts
    if kind == "unity":
        if not inside or inside[0] != "Assets":
            raise invalid("Unity imports only what is below Assets")
        hidden = [p for p in inside if p.startswith(".") or p.endswith("~") or p.lower() == "cvs"]
        if hidden:
            raise invalid(f"Unity does not import what is in a folder named {hidden[0]}")
        if not set(UNITY_IMPORTERS) & set(_packages(root)):
            raise invalid(f"this Unity project has no GLB importer: Package Manager > Add package by name > {UNITY_IMPORTERS[0]}")
    else:
        hidden = [p for p in inside if p.startswith(".")]
        if hidden:
            raise invalid(f"Godot does not import what is in a folder named {hidden[0]}")
        for n in range(len(inside) + 1):
            if root.joinpath(*inside[:n], ".gdignore").exists():
                raise invalid(f"Godot does not import what is in {root.joinpath(*inside[:n])}: it has a .gdignore")
    path = where / f"{name}.glb"
    free(path, overwrite)
    try:
        where.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise invalid(f"{where} cannot be made: {e.strerror or e}") from e
    return path


def note(path: Path, task: Task) -> Path:
    """Beside a model, where it is from: ``<name>.decenmind.json``."""
    p = path.with_name(f"{path.stem}.decenmind.json")
    d = {"task_id": task.id, "type": task.type, "ai_generated": task.ai_generated, "licence_url": task.licence_url, "completed_at": task.completed_at}
    write_whole(p, (json.dumps(d, indent=2) + "\n").encode(), True)
    return p


def make(client: Client, project: "Union[str, os.PathLike[str]]", name: str, image: Any, *, folder: Optional[str] = None, overwrite: bool = False, **options: Any) -> Path:
    """An image (or views) to a model in a project; the GLB's path. Everything is checked before the task costs anything.
    ``options``: those of ``Client.make``."""
    path = target(project, name, folder=folder, overwrite=overwrite)
    note(path, client.make(image, path, overwrite=overwrite, **options))
    return path


def main(argv: Optional[List[str]] = None) -> int:
    a = argparse.ArgumentParser(prog="python -m decenmind.engine", description="An image to a 3D model in a Godot or Unity project.")
    a.add_argument("project", help="the project's folder")
    a.add_argument("name", help="the model's name, like oak_chair")
    a.add_argument("image", help="PNG or JPEG file: the front view")
    for v in ("left", "back", "right"):
        a.add_argument(f"--{v}", help="a further view")
    a.add_argument("--folder", help="inside the project (else decenmind, or Assets/DecenMind)")
    a.add_argument("--no-texture", action="store_true", help="the shape alone")
    a.add_argument("--overwrite", action="store_true", help="write over a model of this name")
    a.add_argument("--dry-run", action="store_true", help="check, and say what it would cost")
    o = a.parse_args(argv)
    views: Mapping[str, str] = {k: v for k, v in (("front", o.image), ("left", o.left), ("back", o.back), ("right", o.right)) if v}
    image: Any = o.image if len(views) == 1 else views
    try:
        c = Client()
        if o.dry_run:
            path = target(o.project, o.name, folder=o.folder, overwrite=o.overwrite)
            e = c.estimate(image, texture=not o.no_texture)
            print(json.dumps({"path": str(path), "cost": e.cost, "free": e.free, "affordable": e.affordable}))
            return 0
        path = make(c, o.project, o.name, image, folder=o.folder, overwrite=o.overwrite, texture=not o.no_texture, on_update=lambda t: print(t.status, t.progress, file=sys.stderr))
        print(json.dumps({"path": str(path)}))
        return 0
    except DecenMindError as x:
        print(json.dumps({"error": x.code, "message": x.message, "task_id": x.task_id}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
