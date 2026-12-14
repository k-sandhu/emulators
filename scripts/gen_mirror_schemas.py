"""Bundle pinned MCP catalogs and HTTP operation metadata for offline installations."""

from __future__ import annotations

import json
import shutil
from pathlib import Path


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    package = root / "src/emulators"
    destination = package / "mcp"
    catalogs = {}
    for vendor in ("notion", "twilio", "xero"):
        directory = root / "docker/mcp" / vendor
        catalog = json.loads((directory / "contract.json").read_text(encoding="utf8"))
        catalogs[vendor] = catalog["tools"]["tools"]
        shutil.copyfile(directory / "LICENSE.upstream", destination / f"LICENSE.{vendor}")
    twilio = json.loads((package / "providers/twilio/api_v2010.json").read_text(encoding="utf8"))
    catalogs["routes"] = {name: [op["method"], op["path"]] for name, op in twilio["operations"].items()}
    (destination / "mirror_schemas.json").write_text(
        json.dumps(catalogs, indent=2, ensure_ascii=False) + "\n", encoding="utf8"
    )


if __name__ == "__main__":
    main()
