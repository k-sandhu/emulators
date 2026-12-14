"""Build a standalone, installable subset Python package containing only selected emulators.

Usage::

    uv run emulators subset --profile warehouse,logistics --output ./dist/emulators-supply-chain
    uv pip install ./dist/emulators-supply-chain

Automatically includes shared private provider helpers (``_fhir`` for ``epic``/``cerner``,
``_vfs`` for ``filesystem``/``sftp``) and generates a minimal ``pyproject.toml``.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from emulators.core.hub import discover_providers
from emulators.core.profiles import expand_provider_selection

_PRIVATE_DEPS: dict[str, tuple[str, ...]] = {
    "epic": ("_fhir",),
    "cerner": ("_fhir",),
    "filesystem": ("_vfs",),
    "sftp": ("_vfs",),
}


def _ignore_pycache(_directory: str, names: list[str]) -> set[str]:
    return {n for n in names if n == "__pycache__" or n.endswith((".pyc", ".pyo"))}


def build_subset_package(
    *,
    providers: Iterable[str] | None = None,
    profiles: Iterable[str] | None = None,
    output_dir: str | Path,
    package_name: str = "emulators",
    include_mcp: bool = True,
) -> dict[str, Any]:
    """Copy core, world, testing, optional MCP, and only the requested provider packages."""
    selected = expand_provider_selection(providers, profiles=profiles)
    if not selected:
        raise ValueError("Select at least one provider or profile for a subset package.")
    available = discover_providers(selected)
    unknown = sorted(set(selected) - set(available))
    if unknown:
        raise ValueError(f"Unknown provider(s): {unknown}")

    src_root = Path(__file__).resolve().parents[1]  # src/emulators
    out = Path(output_dir).resolve()
    pkg_dst = out / "src" / "emulators"
    if out.exists():
        shutil.rmtree(out)
    pkg_dst.mkdir(parents=True, exist_ok=True)

    # Top-level modules (__init__.py, cli.py)
    for top_file in ("__init__.py", "cli.py"):
        src_file = src_root / top_file
        if src_file.is_file():
            shutil.copy2(src_file, pkg_dst / top_file)

    # Core, world, testing, and optionally mcp
    base_dirs = ["core", "world", "testing"]
    if include_mcp and (src_root / "mcp").is_dir():
        base_dirs.append("mcp")
    for sub in base_dirs:
        shutil.copytree(src_root / sub, pkg_dst / sub, ignore=_ignore_pycache)

    # Only selected providers + any required shared private helpers (_fhir, _vfs)
    prov_dst = pkg_dst / "providers"
    prov_dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_root / "providers" / "__init__.py", prov_dst / "__init__.py")

    needed_private: set[str] = set()
    for name in selected:
        needed_private.update(_PRIVATE_DEPS.get(name, ()))

    copied_packages: list[str] = []
    for pkg in [*sorted(needed_private), *selected]:
        src_pkg = src_root / "providers" / pkg
        if src_pkg.is_dir():
            shutil.copytree(src_pkg, prov_dst / pkg, ignore=_ignore_pycache)
            copied_packages.append(pkg)

    pyproject = f"""[project]
name = "{package_name}"
version = "0.1.0"
description = "Subset emulators bundle ({", ".join(selected)})"
requires-python = ">=3.12"
dependencies = [
    "fastapi>=0.110",
    "uvicorn>=0.29",
    "httpx>=0.27",
    "pyjwt[crypto]>=2.8",
    "cryptography>=42",
    "python-multipart>=0.0.9",
    "tzdata>=2024.1",
    "python-dateutil>=2.8",
    "jsonschema>=4.23",
    "graphql-core>=3.2.6,<3.3",
    "pydantic>=2.7",
]

[project.scripts]
emulators = "emulators.cli:main"

[project.entry-points.pytest11]
emulators = "emulators.testing.pytest_plugin"

[build-system]
requires = ["hatchling>=1.25"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/emulators"]
"""
    (out / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    return {
        "output_dir": str(out),
        "package_name": package_name,
        "providers": list(selected),
        "included_private_helpers": sorted(needed_private),
        "include_mcp": include_mcp,
        "copied_packages": copied_packages,
    }
