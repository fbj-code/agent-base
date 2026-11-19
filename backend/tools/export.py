"""python -m tools.export /private/path/tools.json (normally called by the manager)."""

import json
import os
import sys
from pathlib import Path

from tools.registry import manifest


def export_manifest(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(manifest(), ensure_ascii=False), encoding="utf-8")
    temporary.chmod(0o600)
    os.replace(temporary, path)


if __name__ == "__main__":
    export_manifest(Path(sys.argv[1]).resolve())
