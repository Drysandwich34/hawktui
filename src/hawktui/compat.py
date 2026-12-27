"""Cross-distro OS detection, XDG paths, and GNOME Shell version matching."""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from .models import DistroInfo

_IMMUTABLE_IDS = {
    "silverblue",
    "kinoite",
    "sericea",
    "onyx",
    "bazzite",
    "aurora",
    "bluefin",
    "steamos",
    "nixos",
    "microos",
    "aeon",
    "kalpa",
    "vanilla",
    "blendos",
    "immutable",
}

_VERSION_RE = re.compile(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?")


def parse_os_release(path: Path = Path("/etc/os-release")) -> Dict[str, str]:
    """Parse key=value pairs from an os-release file safely."""
    data: Dict[str, str] = {}
    if not path.is_file():
        return data
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return data
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        val = val.strip()
        if len(val) >= 2 and ((val[0] == val[-1] == '"') or (val[0] == val[-1] == "'")):
            val = val[1:-1]
        data[key.strip()] = val
    return data


def detect_distro(os_release_path: Optional[Path] = None) -> DistroInfo:
    """Detect current Linux distribution or host OS without distro-specific tools."""
    sys_name = platform.system()
    if os_release_path is None:
        candidates = [Path("/etc/os-release"), Path("/usr/lib/os-release")]
        os_release_path = next((p for p in candidates if p.is_file()), Path("/etc/os-release"))

    info = parse_os_release(os_release_path)
    if info:
        distro_id = info.get("ID", "linux").lower()
        variant_id = info.get("VARIANT_ID", "").lower()
        id_like = info.get("ID_LIKE", "").lower()
        name = info.get("NAME", distro_id)
        version = info.get("VERSION_ID") or info.get("VERSION", "")
        pretty = info.get("PRETTY_NAME") or f"{name} {version}".strip()
        tokens = {distro_id, variant_id} | set(id_like.split())
        is_immutable = bool(tokens & _IMMUTABLE_IDS) or Path("/run/ostree-booted").exists()
        return DistroInfo(
            name=name,
            distro_id=distro_id,
            version=version,
            pretty_name=pretty,
            platform=sys_name,
            is_immutable_hint=is_immutable,
        )

    pretty = f"{sys_name} {platform.release()}".strip()
    return DistroInfo(
        name=sys_name or "Unknown",
        distro_id=(sys_name or "unknown").lower(),
        version=platform.release(),
        pretty_name=pretty,
        platform=sys_name,
        is_immutable_hint=False,
    )


def get_xdg_data_home() -> Path:
    val = os.environ.get("XDG_DATA_HOME")
    if val:
        return Path(val).expanduser()
    return Path.home() / ".local" / "share"


def get_xdg_config_home() -> Path:
    val = os.environ.get("XDG_CONFIG_HOME")
    if val:
        return Path(val).expanduser()
    return Path.home() / ".config"


def get_xdg_cache_home() -> Path:
    val = os.environ.get("XDG_CACHE_HOME")
    if val:
        return Path(val).expanduser()
    return Path.home() / ".cache"


def get_user_extensions_dir() -> Path:
    return get_xdg_data_home() / "gnome-shell" / "extensions"


def get_system_extensions_dirs() -> List[Path]:
    """Return deduplicated system GNOME Shell extension dirs respecting XDG_DATA_DIRS."""
    raw = os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share")
    dirs: List[Path] = []
    seen = set()
    user_resolved = str(get_user_extensions_dir().resolve(strict=False))

    candidates = [Path(p) / "gnome-shell" / "extensions" for p in raw.split(os.pathsep) if p]
    # Also include standard Linux fallbacks if not already in XDG_DATA_DIRS
    for fallback in (
        Path("/usr/share/gnome-shell/extensions"),
        Path("/usr/local/share/gnome-shell/extensions"),
    ):
        if fallback not in candidates:
            candidates.append(fallback)

    for candidate in candidates:
        key = str(candidate.resolve(strict=False))
        if key == user_resolved or key in seen:
            continue
        seen.add(key)
        dirs.append(candidate)
    return dirs


def detect_session_type() -> str:
    sess = os.environ.get("XDG_SESSION_TYPE", "").strip().lower()
    if sess:
        return sess
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if os.environ.get("DISPLAY"):
        return "x11"
    return "headless"


def detect_desktop() -> str:
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").strip()
    if desktop:
        return desktop
    return os.environ.get("DESKTOP_SESSION", "").strip() or "unknown"


def has_dbus_session() -> bool:
    if os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        return True
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    if runtime_dir and (Path(runtime_dir) / "bus").exists():
        return True
    return False


def detect_tools() -> Dict[str, Optional[str]]:
    names = [
        "gnome-extensions",
        "gnome-shell",
        "gdbus",
        "gsettings",
        "dconf",
        "glib-compile-schemas",
    ]
    return {name: shutil.which(name) for name in names}


def normalize_shell_version(raw: str) -> Optional[str]:
    """Normalize GNOME Shell version string (e.g. 'GNOME Shell 47.2' -> '47.2')."""
    if not raw:
        return None
    m = _VERSION_RE.search(raw.strip())
    if not m:
        return None
    parts = [p for p in m.groups() if p is not None]
    if not parts:
        return None
    return ".".join(parts)


def parse_version_tuple(raw: str) -> Optional[Tuple[int, ...]]:
    m = _VERSION_RE.search((raw or "").strip())
    if not m:
        return None
    return tuple(int(p) for p in m.groups() if p is not None)


def shell_version_key(raw: str) -> Optional[str]:
    """Return the canonical compatibility key for a GNOME Shell version.

    - GNOME 40+: major version string (e.g. '45', '46', '47', '48').
    - GNOME 3.x: major.minor (e.g. '3.36', '3.38').
    """
    parsed = parse_version_tuple(raw)
    if not parsed:
        return None
    if parsed[0] >= 40:
        return str(parsed[0])
    if len(parsed) >= 2:
        return f"{parsed[0]}.{parsed[1]}"
    return str(parsed[0])


def is_shell_compatible(shell_version: Optional[str], supported: Iterable[str]) -> Optional[bool]:
    """Check whether a target GNOME Shell version is compatible with supported list."""
    supported_list = [str(v).strip() for v in supported if str(v).strip()]
    if not shell_version or not supported_list:
        return None

    target_key = shell_version_key(shell_version)
    target_norm = normalize_shell_version(shell_version)
    if not target_key:
        return None

    for entry in supported_list:
        if entry == target_norm or entry == shell_version:
            return True
        if shell_version_key(entry) == target_key:
            return True
        # Handle entries like "45.alpha" or "45.beta" or "47.rc"
        if entry.startswith(f"{target_key}."):
            return True
    return False


def match_shell_version_entry(
    shell_version: Optional[str],
    shell_version_map: Dict[str, Dict],
) -> Tuple[Optional[str], Optional[Dict]]:
    """Select the best matching entry from extensions.gnome.org shell_version_map."""
    if not shell_version_map:
        return None, None

    if shell_version:
        norm = normalize_shell_version(shell_version)
        key = shell_version_key(shell_version)
        if norm and norm in shell_version_map:
            return norm, shell_version_map[norm]
        if key and key in shell_version_map:
            return key, shell_version_map[key]
        # Try any entry with the same major (or 3.x major.minor) key
        if key:
            matches = [
                k for k in shell_version_map.keys() if shell_version_key(k) == key
            ]
            if matches:
                best = sorted(matches, key=lambda s: parse_version_tuple(s) or (0,), reverse=True)[0]
                return best, shell_version_map[best]
        return None, None

    # No shell version known: return newest listed entry as informational fallback
    best = sorted(
        shell_version_map.keys(),
        key=lambda s: parse_version_tuple(s) or (0,),
        reverse=True,
    )[0]
    return best, shell_version_map[best]


def detect_gnome_shell_version(override: Optional[str] = None) -> Tuple[Optional[str], str]:
    """Detect GNOME Shell version via override, env var, CLI, or D-Bus."""
    if override:
        norm = normalize_shell_version(override)
        return norm or override.strip(), "flag"

    env_ver = os.environ.get("HAWKTUI_SHELL_VERSION", "").strip()
    if env_ver:
        norm = normalize_shell_version(env_ver)
        return norm or env_ver, "env"

    if shutil.which("gnome-shell"):
        try:
            proc = subprocess.run(
                ["gnome-shell", "--version"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                norm = normalize_shell_version(proc.stdout)
                if norm:
                    return norm, "gnome-shell"
        except (OSError, subprocess.SubprocessError):
            pass

    if shutil.which("gdbus") and has_dbus_session():
        try:
            proc = subprocess.run(
                [
                    "gdbus",
                    "call",
                    "--session",
                    "--dest",
                    "org.gnome.Shell",
                    "--object-path",
                    "/org/gnome/Shell",
                    "--method",
                    "org.freedesktop.DBus.Properties.Get",
                    "org.gnome.Shell",
                    "ShellVersion",
                ],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                norm = normalize_shell_version(proc.stdout)
                if norm:
                    return norm, "gdbus"
        except (OSError, subprocess.SubprocessError):
            pass

    return None, "unavailable"


def is_dir_writable(path: Path) -> bool:
    """Check if a directory exists and is writable, or its nearest parent is."""
    check = path
    while not check.exists() and check != check.parent:
        check = check.parent
    return os.access(check, os.W_OK)


def compare_versions(current: Optional[str], candidate: Optional[str]) -> int:
    """Compare extension versions numerically when possible.

    Returns: -1 if current < candidate, 0 if equal, 1 if current > candidate.
    """
    cur_s = ("" if current is None else str(current)).strip()
    cand_s = ("" if candidate is None else str(candidate)).strip()
    if cur_s == cand_s:
        return 0
    if not cur_s:
        return -1
    if not cand_s:
        return 1
    try:
        cur_f = tuple(int(p) for p in cur_s.lstrip("vV").split("."))
        cand_f = tuple(int(p) for p in cand_s.lstrip("vV").split("."))
        if cur_f < cand_f:
            return -1
        if cur_f > cand_f:
            return 1
        return 0
    except ValueError:
        pass

    cur_t = parse_version_tuple(cur_s)
    cand_t = parse_version_tuple(cand_s)
    if cur_t and cand_t:
        if cur_t < cand_t:
            return -1
        if cur_t > cand_t:
            return 1
        return 0
    return -1 if cur_s < cand_s else 1
