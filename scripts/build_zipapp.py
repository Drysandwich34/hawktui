#!/usr/bin/env python3
"""Build a single-file portable HawkTui executable (Python zipapp).

The resulting `dist/hawktui` binary runs on any Linux distro with Python 3.9+
and requires zero external dependencies (works even on immutable distros).
"""

from __future__ import annotations

import shutil
import stat
import tempfile
import zipapp
from pathlib import Path


def main() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    src_pkg = repo_root / "src" / "hawktui"
    dist_dir = repo_root / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    out_file = dist_dir / "hawktui"

    with tempfile.TemporaryDirectory(prefix="hawktui-build-") as tmp:
        stage = Path(tmp) / "app"
        shutil.copytree(
            src_pkg,
            stage / "hawktui",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
        )
        (stage / "__main__.py").write_text(
            "import sys\nfrom hawktui.cli import main\nsys.exit(main())\n",
            encoding="utf-8",
        )
        zipapp.create_archive(
            stage,
            target=out_file,
            interpreter="/usr/bin/env python3",
            compressed=True,
        )

    mode = out_file.stat().st_mode
    out_file.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print(f"Built portable executable: {out_file} ({out_file.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
