"""Roles (roles/<name>/ROLE.md) and skills (skills/<name>/SKILL.md, Agent Skills format)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def frontmatter(text: str) -> tuple[dict, str]:
    """The `---` header (flat keys, plus one nested level such as `metadata:`) and the body."""
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.S)
    if not m:
        return {}, text
    meta: dict = {}
    parent = None
    for line in m.group(1).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, _, value = line.strip().partition(":")
        value = value.strip().strip('"').strip("'")
        if line.startswith((" ", "\t")) and parent is not None:
            meta[parent][key.strip()] = value
        elif value == "":
            parent = key.strip()
            meta[parent] = {}
        else:
            parent = None
            meta[key.strip()] = value
    return meta, m.group(2).strip()


def _list(value: str) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    instructions: str
    renderer: str
    triggers: tuple[str, ...]
    schema: dict


@dataclass(frozen=True)
class Role:
    name: str
    title: str
    description: str
    instructions: str
    skills: tuple[str, ...]
    grounded: bool
    extra: dict = field(default_factory=dict, compare=False)
    keywords: tuple[str, ...] = ()


def load_skills(root: Path = ROOT / "skills") -> dict[str, Skill]:
    from .docgen import RENDERERS

    out = {}
    for f in sorted(root.glob("*/SKILL.md")):
        meta, body = frontmatter(f.read_text(encoding="utf-8"))
        name, extra = meta.get("name", ""), meta.get("metadata") or {}
        renderer = extra.get("kiwi.renderer", "docx")
        if name != f.parent.name or not NAME.match(name) or len(name) > 64 or renderer not in RENDERERS:
            continue  # not a valid skill folder: skipped rather than half-loaded
        schema_file = f.parent / extra.get("kiwi.schema", "assets/schema.json")
        try:
            schema = json.loads(schema_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out[name] = Skill(name, meta.get("description", "")[:1024], body, renderer,
                          tuple(t.casefold() for t in _list(extra.get("kiwi.triggers", ""))), schema)
    return out


def load_roles(root: Path = ROOT / "roles") -> dict[str, Role]:
    out = {}
    for f in sorted(root.glob("*/ROLE.md")):
        meta, body = frontmatter(f.read_text(encoding="utf-8"))
        name = meta.get("name", "")
        if name != f.parent.name or not NAME.match(name):
            continue
        out[name] = Role(name, meta.get("title", name), meta.get("description", ""), body,
                         tuple(_list(meta.get("skills", ""))), meta.get("grounded", "false").lower() == "true",
                         {k: v for k, v in meta.items() if k not in {"name", "title", "description", "skills", "grounded", "keywords"}},
                         tuple(k.casefold() for k in _list(meta.get("keywords", ""))))
    return out
