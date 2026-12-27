"""Declarative extension profiles for cross-distro backup, dotfiles, and provisioning."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__
from .compat import detect_distro
from .models import Extension, HawkTuiError, NotFoundError

PROFILE_SCHEMA_VERSION = 1


def _dconf_dump(path: str) -> Optional[str]:
    if not shutil.which("dconf"):
        return None
    try:
        proc = subprocess.run(
            ["dconf", "dump", path],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def _dconf_load(path: str, content: str) -> bool:
    if not shutil.which("dconf"):
        return False
    try:
        proc = subprocess.run(
            ["dconf", "load", path],
            input=content,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def build_profile(
    extensions: List[Extension],
    master_enabled: Optional[bool],
    shell_version: Optional[str],
    include_settings: bool = False,
) -> Dict[str, Any]:
    """Build a portable JSON-serializable extension profile."""
    distro = detect_distro()
    items = []
    for ext in sorted(extensions, key=lambda e: e.uuid):
        entry: Dict[str, Any] = {
            "uuid": ext.uuid,
            "name": ext.name,
            "enabled": ext.enabled,
            "scope": ext.scope,
            "version": ext.version,
            "version_name": ext.version_name,
        }
        items.append(entry)

    profile: Dict[str, Any] = {
        "schema_version": PROFILE_SCHEMA_VERSION,
        "generated_by": f"hawktui/{__version__}",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "distro": distro.pretty_name,
        "gnome_shell_version": shell_version,
        "master_enabled": master_enabled,
        "enabled": [e.uuid for e in sorted(extensions, key=lambda x: x.uuid) if e.enabled],
        "disabled": [e.uuid for e in sorted(extensions, key=lambda x: x.uuid) if not e.enabled],
        "extensions": items,
    }

    if include_settings:
        dumped = _dconf_dump("/org/gnome/shell/extensions/")
        if dumped:
            profile["dconf_extensions"] = dumped

    return profile


def save_profile(profile: Dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(profile, indent=2) + "\n", encoding="utf-8")


def load_profile(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        raise NotFoundError(f"Profile file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise HawkTuiError(f"Invalid profile JSON ({path}): {exc}") from exc
    if not isinstance(data, dict):
        raise HawkTuiError(f"Profile must be a JSON object: {path}")
    return data


def apply_dconf_settings(profile: Dict[str, Any]) -> bool:
    dump = profile.get("dconf_extensions")
    if not dump or not isinstance(dump, str):
        return False
    return _dconf_load("/org/gnome/shell/extensions/", dump)
