"""Each distribution builds and installs without the other pack."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("directory,entry_name", [("logistics", "logistics"), ("b2b-saas", "b2b-saas")])
def test_wheel_installs_independently(tmp_path: Path, directory: str, entry_name: str) -> None:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is required for offline wheel-building integration")
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    for project in (ROOT, ROOT / "data-plugins" / directory):
        subprocess.run(
            [uv, "build", "--offline", "--wheel", "--out-dir", str(wheels), str(project)],
            check=True,
            capture_output=True,
            text=True,
        )
    core = next(wheels.glob("emulators-*.whl"))
    pack = next(wheels.glob("emulators_data_*.whl"))
    env_path = tmp_path / "venv"
    subprocess.run([uv, "venv", "--offline", str(env_path)], check=True, capture_output=True, text=True)
    python = env_path / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run(
        [uv, "pip", "install", "--offline", "--no-deps", "--python", str(python), str(core), str(pack)],
        check=True,
        capture_output=True,
        text=True,
    )
    code = """from importlib.metadata import entry_points
import json
eps = list(entry_points(group='emulators.data_plugins'))
print(json.dumps({'names': [ep.name for ep in eps], 'callable': callable(eps[0].load())}))
"""
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    result = subprocess.run(
        [str(python), "-c", code], cwd=tmp_path, env=env, check=True, capture_output=True, text=True
    )
    assert json.loads(result.stdout) == {"names": [entry_name], "callable": True}
