"""Multi-backend GNOME Shell extension integration with graceful cross-distro fallback.

Supported backends (auto-selected in priority order):
1. cli       - `gnome-extensions` CLI (plus filesystem metadata enrichment)
2. gdbus     - `org.gnome.Shell.Extensions` D-Bus interface via `gdbus`
3. gsettings - `org.gnome.shell` GSettings keys + filesystem metadata scan
4. fs        - Direct read-only/file-based scan of `metadata.json` (headless/SSH/container)
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .compat import (
    get_system_extensions_dirs,
    get_user_extensions_dir,
    has_dbus_session,
    is_shell_compatible,
)
from .models import (
    ActionResult,
    Extension,
    HawkTuiError,
    NotFoundError,
    PermissionDeniedError,
    UnsupportedError,
)

VALID_BACKENDS = ("auto", "cli", "gdbus", "gsettings", "fs")

_STATE_MAP = {
    "1": "ENABLED",
    "2": "DISABLED",
    "3": "ERROR",
    "4": "OUT_OF_DATE",
    "5": "DOWNLOADING",
    "6": "INITIALIZED",
    "99": "UNINSTALLED",
    "ACTIVE": "ENABLED",
    "ENABLED": "ENABLED",
    "INACTIVE": "DISABLED",
    "DISABLED": "DISABLED",
    "ERROR": "ERROR",
    "OUT OF DATE": "OUT_OF_DATE",
    "OUT_OF_DATE": "OUT_OF_DATE",
    "DOWNLOADING": "DOWNLOADING",
    "INITIALIZED": "INITIALIZED",
    "UNINSTALLED": "UNINSTALLED",
}


def _normalize_state(raw: Any) -> str:
    if raw is None:
        return "UNKNOWN"
    text = str(raw).strip().upper()
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    return _STATE_MAP.get(text, text or "UNKNOWN")


def _run_cmd(args: Sequence[str], timeout: int = 8) -> subprocess.CompletedProcess:
    return subprocess.run(
        list(args),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _read_metadata_file(ext_dir: Path) -> Optional[Dict[str, Any]]:
    meta_path = ext_dir / "metadata.json"
    if not meta_path.is_file():
        return None
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8", errors="replace"))
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        return None
    return None


def _parse_gvariant_str_list(raw: str) -> List[str]:
    """Parse a GVariant string array like `['a@b', 'c@d']` or `@as []`."""
    text = (raw or "").strip()
    if not text or text == "@as []" or text == "[]":
        return []
    if text.startswith("@as "):
        text = text[4:].strip()
    try:
        parsed = ast.literal_eval(text)
        if isinstance(parsed, (list, tuple)):
            return [str(x) for x in parsed]
    except (ValueError, SyntaxError):
        pass
    return re.findall(r"'([^']+)'|\"([^\"]+)\"", text) and [
        a or b for a, b in re.findall(r"'([^']+)'|\"([^\"]+)\"", text)
    ]


def _format_gvariant_str_list(items: Sequence[str]) -> str:
    if not items:
        return "[]"
    escaped = []
    for item in items:
        s = str(item).replace("\\", "\\\\").replace("'", "\\'")
        escaped.append(f"'{s}'")
    return "[" + ", ".join(escaped) + "]"


def _parse_gnome_extensions_info(output: str, fallback_uuid: str = "") -> Dict[str, Any]:
    """Parse `gnome-extensions info <uuid>` output across GNOME 3.36–48+."""
    lines = output.splitlines()
    data: Dict[str, Any] = {}
    if lines:
        header = lines[0].strip()
        if header and ":" not in header:
            data["uuid"] = header
    if fallback_uuid and "uuid" not in data:
        data["uuid"] = fallback_uuid

    key_map = {
        "name": "name",
        "description": "description",
        "path": "path",
        "url": "url",
        "version": "version",
        "version name": "version_name",
        "version-name": "version_name",
        "state": "state",
        "enabled": "enabled",
        "error": "error",
        "update available": "update_available",
    }

    current_key: Optional[str] = None
    for line in lines[1:]:
        stripped = line.strip()
        if not stripped:
            continue
        if ":" in line and line.startswith("  ") and not line.startswith("    "):
            k, v = stripped.split(":", 1)
            norm_k = key_map.get(k.strip().lower())
            if norm_k:
                data[norm_k] = v.strip()
                current_key = norm_k
                continue
        elif ":" in stripped and line[:1] != " ":
            k, v = stripped.split(":", 1)
            norm_k = key_map.get(k.strip().lower())
            if norm_k:
                data[norm_k] = v.strip()
                current_key = norm_k
                continue
        if current_key == "description":
            data["description"] = (data.get("description", "") + "\n" + stripped).strip()
        elif current_key == "error":
            data["error"] = (data.get("error", "") + "\n" + stripped).strip()
    return data


def _extract_gvariant_field_str(block: str, key: str) -> Optional[str]:
    pattern = rf"'{re.escape(key)}':\s*<(?:'((?:\\.|[^'\\])*)'|\"((?:\\.|[^\"\\])*)\")>"
    m = re.search(pattern, block)
    if not m:
        return None
    raw = m.group(1) if m.group(1) is not None else m.group(2)
    return raw.replace("\\'", "'").replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\")


def _extract_gvariant_field_num(block: str, key: str) -> Optional[str]:
    pattern = rf"'{re.escape(key)}':\s*<(?:(?:double|int32|int64|uint32|uint64)\s+)?(-?\d+(?:\.\d+)?)>"
    m = re.search(pattern, block)
    return m.group(1) if m else None


def _extract_gvariant_field_bool(block: str, key: str) -> Optional[bool]:
    pattern = rf"'{re.escape(key)}':\s*<(true|false)>"
    m = re.search(pattern, block)
    if not m:
        return None
    return m.group(1) == "true"


def _split_gvariant_top_entries(text: str) -> List[Tuple[str, str]]:
    """Split `({'uuid1': {...}, 'uuid2': {...}},)` into (uuid, dict_body) pairs."""
    s = text.strip()
    if s.startswith("(") and s.endswith(")"):
        s = s[1:-1].strip()
    if s.endswith(","):
        s = s[:-1].strip()
    if s.startswith("{") and s.endswith("}"):
        s = s[1:-1]

    entries: List[Tuple[str, str]] = []
    i = 0
    n = len(s)
    while i < n:
        while i < n and s[i] in " ,\n\r\t":
            i += 1
        if i >= n or s[i] not in ("'", '"'):
            break
        quote = s[i]
        i += 1
        key_chars: List[str] = []
        while i < n:
            ch = s[i]
            if ch == "\\" and i + 1 < n:
                key_chars.append(s[i + 1])
                i += 2
                continue
            if ch == quote:
                i += 1
                break
            key_chars.append(ch)
            i += 1
        uuid = "".join(key_chars)
        while i < n and s[i] != "{":
            i += 1
        if i >= n:
            break
        depth = 0
        start = i
        in_str: Optional[str] = None
        while i < n:
            ch = s[i]
            if in_str:
                if ch == "\\" and i + 1 < n:
                    i += 2
                    continue
                if ch == in_str:
                    in_str = None
            else:
                if ch in ("'", '"'):
                    in_str = ch
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        i += 1
                        entries.append((uuid, s[start:i]))
                        break
            i += 1
    return entries


def scan_filesystem_extensions(shell_version: Optional[str] = None) -> Dict[str, Extension]:
    """Scan user and system GNOME Shell extension dirs directly."""
    found: Dict[str, Extension] = {}

    # Scan system first so user extensions override system ones (matching GNOME Shell).
    dirs_with_scope: List[Tuple[Path, str]] = [
        (d, "system") for d in get_system_extensions_dirs()
    ]
    dirs_with_scope.append((get_user_extensions_dir(), "user"))

    for base_dir, scope in dirs_with_scope:
        if not base_dir.is_dir():
            continue
        try:
            children = sorted(base_dir.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for child in children:
            if not child.is_dir():
                continue
            meta = _read_metadata_file(child)
            if not meta:
                continue
            uuid = str(meta.get("uuid") or child.name).strip()
            if not uuid:
                continue
            shell_vers = [str(v) for v in (meta.get("shell-version") or [])]
            ver_raw = meta.get("version")
            ver_name_raw = meta.get("version-name")
            ext = Extension(
                uuid=uuid,
                name=str(meta.get("name") or uuid),
                description=str(meta.get("description") or ""),
                version=None if ver_raw is None else str(ver_raw),
                version_name=None if ver_name_raw is None else str(ver_name_raw),
                state="UNKNOWN",
                enabled=False,
                scope=scope,
                path=child,
                url=str(meta.get("url") or ""),
                shell_versions=shell_vers,
                settings_schema=str(meta.get("settings-schema") or ""),
                gettext_domain=str(meta.get("gettext-domain") or ""),
                has_prefs=(child / "prefs.js").is_file(),
                can_change=(scope == "user"),
                compatible=is_shell_compatible(shell_version, shell_vers),
                raw_type=2 if scope == "user" else 1,
            )
            found[uuid] = ext
    return found


def enrich_extension(ext: Extension, fs_map: Dict[str, Extension], shell_version: Optional[str]) -> Extension:
    """Merge filesystem metadata into a live backend extension record."""
    fs_ext = fs_map.get(ext.uuid)
    if fs_ext:
        if not ext.name or ext.name == ext.uuid:
            ext.name = fs_ext.name
        if not ext.description:
            ext.description = fs_ext.description
        if not ext.version and fs_ext.version:
            ext.version = fs_ext.version
        if not ext.version_name and fs_ext.version_name:
            ext.version_name = fs_ext.version_name
        if not ext.url:
            ext.url = fs_ext.url
        if not ext.path:
            ext.path = fs_ext.path
        if not ext.shell_versions:
            ext.shell_versions = list(fs_ext.shell_versions)
        if not ext.settings_schema:
            ext.settings_schema = fs_ext.settings_schema
        if not ext.gettext_domain:
            ext.gettext_domain = fs_ext.gettext_domain
        ext.has_prefs = ext.has_prefs or fs_ext.has_prefs
        if ext.scope == "unknown":
            ext.scope = fs_ext.scope
    ext.compatible = is_shell_compatible(shell_version, ext.shell_versions)
    return ext


class ExtensionBackend:
    """Abstract base interface for GNOME extension management backends."""

    name: str = "base"

    def is_available(self) -> bool:
        raise NotImplementedError

    def list_extensions(self, shell_version: Optional[str] = None) -> List[Extension]:
        raise NotImplementedError

    def get_info(self, uuid: str, shell_version: Optional[str] = None) -> Extension:
        for ext in self.list_extensions(shell_version):
            if ext.uuid == uuid:
                return ext
        raise NotFoundError(f"Extension not installed: {uuid}")

    def get_errors(self, uuid: str) -> List[str]:
        return []

    def enable(self, uuid: str) -> ActionResult:
        raise NotImplementedError

    def disable(self, uuid: str) -> ActionResult:
        raise NotImplementedError

    def uninstall(self, uuid: str) -> ActionResult:
        raise NotImplementedError

    def open_prefs(self, uuid: str) -> ActionResult:
        raise UnsupportedError(f"Backend '{self.name}' cannot open extension preferences GUI.")

    def reset(self, uuid: str) -> ActionResult:
        raise UnsupportedError(f"Backend '{self.name}' cannot reset extension settings.")

    def get_master_enabled(self) -> Optional[bool]:
        return _gsettings_get_master_enabled()

    def set_master_enabled(self, enabled: bool) -> ActionResult:
        return _gsettings_set_master_enabled(enabled)


def _gsettings_get_master_enabled() -> Optional[bool]:
    if not shutil.which("gsettings"):
        return None
    try:
        proc = _run_cmd(["gsettings", "get", "org.gnome.shell", "disable-user-extensions"])
        if proc.returncode == 0:
            val = proc.stdout.strip().lower()
            if val == "true":
                return False
            if val == "false":
                return True
    except (OSError, subprocess.SubprocessError):
        return None
    return None


def _gsettings_set_master_enabled(enabled: bool) -> ActionResult:
    if not shutil.which("gsettings"):
        raise UnsupportedError("`gsettings` is not installed; cannot change master extension toggle.")
    disable_val = "false" if enabled else "true"
    proc = _run_cmd(["gsettings", "set", "org.gnome.shell", "disable-user-extensions", disable_val])
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip() or "gsettings failed"
        raise HawkTuiError(f"Failed to update disable-user-extensions: {err}")
    state_word = "enabled" if enabled else "disabled"
    return ActionResult(
        action="master",
        target="user-extensions",
        ok=True,
        message=f"User extensions {state_word}.",
        backend="gsettings",
    )


def _remove_user_extension_dir(uuid: str, backend_name: str) -> ActionResult:
    user_dir = get_user_extensions_dir()
    target = user_dir / uuid
    if target.exists() or target.is_symlink():
        if target.is_symlink() or target.is_file():
            target.unlink()
        else:
            shutil.rmtree(target)
        # Also clean from gsettings lists if available so state stays tidy
        if shutil.which("gsettings"):
            for key in ("enabled-extensions", "disabled-extensions"):
                try:
                    proc = _run_cmd(["gsettings", "get", "org.gnome.shell", key])
                    if proc.returncode == 0:
                        items = _parse_gvariant_str_list(proc.stdout)
                        if uuid in items:
                            updated = [x for x in items if x != uuid]
                            _run_cmd(["gsettings", "set", "org.gnome.shell", key, _format_gvariant_str_list(updated)])
                except (OSError, subprocess.SubprocessError):
                    pass
        return ActionResult(
            action="uninstall",
            target=uuid,
            ok=True,
            message=f"Removed {uuid} from {user_dir}",
            backend=backend_name,
        )

    for sys_dir in get_system_extensions_dirs():
        if (sys_dir / uuid).exists():
            raise PermissionDeniedError(
                f"Cannot uninstall system extension '{uuid}' (located in {sys_dir}). "
                "Use your distro package manager or disable it instead."
            )
    raise NotFoundError(f"Extension not installed: {uuid}")


class GnomeExtensionsCLIBackend(ExtensionBackend):
    """Uses the official `gnome-extensions` CLI shipped with GNOME Shell."""

    name = "cli"

    def is_available(self) -> bool:
        if not shutil.which("gnome-extensions"):
            return False
        if not has_dbus_session():
            return False
        try:
            proc = _run_cmd(["gnome-extensions", "list"], timeout=4)
            return proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def _list_uuids(self, extra_args: Sequence[str] = ()) -> List[str]:
        proc = _run_cmd(["gnome-extensions", "list", *extra_args])
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()
            raise HawkTuiError(f"`gnome-extensions list` failed: {err}")
        return [line.strip() for line in proc.stdout.splitlines() if line.strip()]

    def list_extensions(self, shell_version: Optional[str] = None) -> List[Extension]:
        fs_map = scan_filesystem_extensions(shell_version)
        all_uuids = self._list_uuids()
        enabled_set = set(self._list_uuids(["--enabled"]))
        user_set = set(self._list_uuids(["--user"]))
        system_set = set(self._list_uuids(["--system"]))
        updates_set = set()
        try:
            updates_set = set(self._list_uuids(["--updates"]))
        except HawkTuiError:
            pass

        results: List[Extension] = []
        seen = set()
        for uuid in all_uuids:
            seen.add(uuid)
            scope = "system" if uuid in system_set else ("user" if uuid in user_set else "user")
            ext = Extension(
                uuid=uuid,
                name=uuid,
                scope=scope,
                enabled=(uuid in enabled_set),
                state="ENABLED" if uuid in enabled_set else "DISABLED",
                can_change=(scope == "user"),
            )
            info_proc = _run_cmd(["gnome-extensions", "info", uuid])
            if info_proc.returncode == 0 and info_proc.stdout.strip():
                info = _parse_gnome_extensions_info(info_proc.stdout, fallback_uuid=uuid)
                ext.name = info.get("name") or ext.name
                ext.description = info.get("description") or ext.description
                ext.url = info.get("url") or ext.url
                if info.get("version"):
                    ext.version = info["version"]
                if info.get("version_name"):
                    ext.version_name = info["version_name"]
                if info.get("path"):
                    ext.path = Path(info["path"])
                if info.get("state"):
                    ext.state = _normalize_state(info["state"])
                if "enabled" in info:
                    ext.enabled = info["enabled"].lower() in ("yes", "true", "1")
                elif ext.state == "ENABLED":
                    ext.enabled = True
                elif ext.state in ("DISABLED", "ERROR", "OUT_OF_DATE", "INITIALIZED"):
                    ext.enabled = False
                if info.get("error"):
                    ext.error = info["error"]
                    ext.has_error = True
                    ext.state = "ERROR"
                if info.get("update_available", "").lower() in ("yes", "true", "1"):
                    ext.update_available = "available"
            if uuid in updates_set and not ext.update_available:
                ext.update_available = "available"
            enrich_extension(ext, fs_map, shell_version)
            results.append(ext)

        # Include any newly extracted user extensions not yet noticed by GNOME Shell
        for uuid, fs_ext in fs_map.items():
            if uuid not in seen:
                fs_ext.state = "INITIALIZED"
                results.append(fs_ext)

        return sorted(results, key=lambda e: e.name.lower())

    def enable(self, uuid: str) -> ActionResult:
        proc = _run_cmd(["gnome-extensions", "enable", uuid])
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip() or "Failed to enable extension"
            if "does not exist" in err.lower():
                raise NotFoundError(f"Extension not found: {uuid}")
            raise HawkTuiError(err)
        return ActionResult(
            action="enable",
            target=uuid,
            ok=True,
            message=f"Enabled {uuid}.",
            backend=self.name,
        )

    def disable(self, uuid: str) -> ActionResult:
        proc = _run_cmd(["gnome-extensions", "disable", uuid])
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip() or "Failed to disable extension"
            if "does not exist" in err.lower():
                raise NotFoundError(f"Extension not found: {uuid}")
            raise HawkTuiError(err)
        return ActionResult(
            action="disable",
            target=uuid,
            ok=True,
            message=f"Disabled {uuid}.",
            backend=self.name,
        )

    def uninstall(self, uuid: str) -> ActionResult:
        proc = _run_cmd(["gnome-extensions", "uninstall", uuid])
        if proc.returncode == 0:
            return ActionResult(
                action="uninstall",
                target=uuid,
                ok=True,
                message=f"Uninstalled {uuid}.",
                backend=self.name,
            )
        err = (proc.stderr or proc.stdout).strip()
        if "system" in err.lower():
            raise PermissionDeniedError(err)
        # Fallback to direct removal if CLI refused due to stale/unloaded extension
        return _remove_user_extension_dir(uuid, self.name)

    def open_prefs(self, uuid: str) -> ActionResult:
        proc = _run_cmd(["gnome-extensions", "prefs", uuid], timeout=10)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip() or "Failed to open preferences"
            raise HawkTuiError(err)
        return ActionResult(
            action="prefs",
            target=uuid,
            ok=True,
            message=f"Opened preferences for {uuid}.",
            backend=self.name,
        )

    def reset(self, uuid: str) -> ActionResult:
        proc = _run_cmd(["gnome-extensions", "reset", uuid])
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip() or "Failed to reset extension"
            raise HawkTuiError(err)
        return ActionResult(
            action="reset",
            target=uuid,
            ok=True,
            message=f"Reset settings for {uuid}.",
            backend=self.name,
        )


class GdbusBackend(ExtensionBackend):
    """Uses `org.gnome.Shell.Extensions` D-Bus interface via `gdbus`."""

    name = "gdbus"

    def _call(self, method: str, *args: str, timeout: int = 6) -> subprocess.CompletedProcess:
        return _run_cmd(
            [
                "gdbus",
                "call",
                "--session",
                "--dest",
                "org.gnome.Shell.Extensions",
                "--object-path",
                "/org/gnome/Shell/Extensions",
                "--method",
                method,
                *args,
            ],
            timeout=timeout,
        )

    def is_available(self) -> bool:
        if not shutil.which("gdbus") or not has_dbus_session():
            return False
        try:
            proc = self._call("org.gnome.Shell.Extensions.ListExtensions", timeout=4)
            return proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def list_extensions(self, shell_version: Optional[str] = None) -> List[Extension]:
        fs_map = scan_filesystem_extensions(shell_version)
        proc = self._call("org.gnome.Shell.Extensions.ListExtensions")
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()
            raise HawkTuiError(f"gdbus ListExtensions failed: {err}")

        entries = _split_gvariant_top_entries(proc.stdout)
        results: List[Extension] = []
        seen = set()
        for uuid, body in entries:
            seen.add(uuid)
            state_raw = _extract_gvariant_field_num(body, "state") or _extract_gvariant_field_str(body, "state")
            state = _normalize_state(state_raw)
            type_raw = _extract_gvariant_field_num(body, "type")
            raw_type = int(float(type_raw)) if type_raw is not None else None
            scope = "system" if raw_type == 1 else "user"
            err_msg = _extract_gvariant_field_str(body, "error") or ""
            has_prefs = bool(_extract_gvariant_field_bool(body, "hasPrefs"))
            has_update = bool(_extract_gvariant_field_bool(body, "hasUpdate"))
            can_change = _extract_gvariant_field_bool(body, "canChange")
            path_str = _extract_gvariant_field_str(body, "path")
            version_str = _extract_gvariant_field_num(body, "version") or _extract_gvariant_field_str(body, "version")
            if version_str and version_str.endswith(".0"):
                version_str = version_str[:-2]
            enabled = state == "ENABLED"
            ext = Extension(
                uuid=uuid,
                name=_extract_gvariant_field_str(body, "name") or uuid,
                description=_extract_gvariant_field_str(body, "description") or "",
                version=version_str,
                version_name=_extract_gvariant_field_str(body, "version-name"),
                state=state,
                enabled=enabled,
                scope=scope,
                path=Path(path_str) if path_str else None,
                url=_extract_gvariant_field_str(body, "url") or "",
                has_prefs=has_prefs,
                has_error=bool(err_msg) or state == "ERROR",
                error=err_msg,
                can_change=(scope == "user") if can_change is None else can_change,
                update_available="available" if has_update else None,
                raw_type=raw_type,
            )
            enrich_extension(ext, fs_map, shell_version)
            results.append(ext)

        for uuid, fs_ext in fs_map.items():
            if uuid not in seen:
                fs_ext.state = "INITIALIZED"
                results.append(fs_ext)

        return sorted(results, key=lambda e: e.name.lower())

    def get_errors(self, uuid: str) -> List[str]:
        proc = self._call("org.gnome.Shell.Extensions.GetExtensionErrors", uuid)
        if proc.returncode != 0:
            return []
        text = proc.stdout.strip()
        if text.startswith("(") and text.endswith(")"):
            text = text[1:-1].strip().rstrip(",")
        return _parse_gvariant_str_list(text)

    def enable(self, uuid: str) -> ActionResult:
        proc = self._call("org.gnome.Shell.Extensions.EnableExtension", uuid)
        if proc.returncode != 0:
            raise HawkTuiError((proc.stderr or proc.stdout).strip() or "EnableExtension failed")
        if "false" in proc.stdout.lower():
            raise NotFoundError(f"Extension could not be enabled (not found or incompatible): {uuid}")
        return ActionResult(action="enable", target=uuid, ok=True, message=f"Enabled {uuid}.", backend=self.name)

    def disable(self, uuid: str) -> ActionResult:
        proc = self._call("org.gnome.Shell.Extensions.DisableExtension", uuid)
        if proc.returncode != 0:
            raise HawkTuiError((proc.stderr or proc.stdout).strip() or "DisableExtension failed")
        if "false" in proc.stdout.lower():
            raise NotFoundError(f"Extension could not be disabled: {uuid}")
        return ActionResult(action="disable", target=uuid, ok=True, message=f"Disabled {uuid}.", backend=self.name)

    def uninstall(self, uuid: str) -> ActionResult:
        proc = self._call("org.gnome.Shell.Extensions.UninstallExtension", uuid)
        if proc.returncode == 0 and "true" in proc.stdout.lower():
            return ActionResult(action="uninstall", target=uuid, ok=True, message=f"Uninstalled {uuid}.", backend=self.name)
        return _remove_user_extension_dir(uuid, self.name)

    def open_prefs(self, uuid: str) -> ActionResult:
        proc = self._call("org.gnome.Shell.Extensions.OpenExtensionPrefs", uuid, "", "{}")
        if proc.returncode != 0:
            raise HawkTuiError((proc.stderr or proc.stdout).strip() or "OpenExtensionPrefs failed")
        return ActionResult(action="prefs", target=uuid, ok=True, message=f"Opened preferences for {uuid}.", backend=self.name)

    def get_master_enabled(self) -> Optional[bool]:
        proc = _run_cmd(
            [
                "gdbus",
                "call",
                "--session",
                "--dest",
                "org.gnome.Shell.Extensions",
                "--object-path",
                "/org/gnome/Shell/Extensions",
                "--method",
                "org.freedesktop.DBus.Properties.Get",
                "org.gnome.Shell.Extensions",
                "UserExtensionsEnabled",
            ]
        )
        if proc.returncode == 0:
            low = proc.stdout.lower()
            if "true" in low:
                return True
            if "false" in low:
                return False
        return _gsettings_get_master_enabled()


class GSettingsBackend(ExtensionBackend):
    """Manages extensions via `org.gnome.shell` GSettings + filesystem metadata.

    Ideal for headless sessions, SSH, TTY, or provisioning before GNOME starts.
    """

    name = "gsettings"

    def is_available(self) -> bool:
        return bool(shutil.which("gsettings"))

    def _get_list(self, key: str) -> List[str]:
        proc = _run_cmd(["gsettings", "get", "org.gnome.shell", key])
        if proc.returncode != 0:
            return []
        return _parse_gvariant_str_list(proc.stdout)

    def _set_list(self, key: str, items: Sequence[str]) -> None:
        proc = _run_cmd(["gsettings", "set", "org.gnome.shell", key, _format_gvariant_str_list(items)])
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip() or f"gsettings set {key} failed"
            raise HawkTuiError(err)

    def list_extensions(self, shell_version: Optional[str] = None) -> List[Extension]:
        fs_map = scan_filesystem_extensions(shell_version)
        enabled = set(self._get_list("enabled-extensions"))
        disabled = set(self._get_list("disabled-extensions"))
        results: List[Extension] = []
        for uuid, ext in fs_map.items():
            if uuid in enabled and uuid not in disabled:
                ext.enabled = True
                ext.state = "ENABLED"
            elif uuid in disabled:
                ext.enabled = False
                ext.state = "DISABLED"
            else:
                ext.enabled = False
                ext.state = "DISABLED"
            results.append(ext)
        return sorted(results, key=lambda e: e.name.lower())

    def enable(self, uuid: str) -> ActionResult:
        fs_map = scan_filesystem_extensions()
        if uuid not in fs_map:
            raise NotFoundError(f"Extension not installed: {uuid}")
        enabled = self._get_list("enabled-extensions")
        disabled = self._get_list("disabled-extensions")
        changed = False
        if uuid not in enabled:
            enabled.append(uuid)
            self._set_list("enabled-extensions", enabled)
            changed = True
        if uuid in disabled:
            disabled = [x for x in disabled if x != uuid]
            self._set_list("disabled-extensions", disabled)
            changed = True
        note = " (changes apply when GNOME Shell loads/restarts)"
        return ActionResult(
            action="enable",
            target=uuid,
            ok=True,
            message=f"Enabled {uuid} via gsettings{note}." if changed else f"{uuid} is already enabled.",
            backend=self.name,
            changed=changed,
        )

    def disable(self, uuid: str) -> ActionResult:
        fs_map = scan_filesystem_extensions()
        if uuid not in fs_map:
            raise NotFoundError(f"Extension not installed: {uuid}")
        enabled = self._get_list("enabled-extensions")
        disabled = self._get_list("disabled-extensions")
        changed = False
        if uuid in enabled:
            enabled = [x for x in enabled if x != uuid]
            self._set_list("enabled-extensions", enabled)
            changed = True
        if uuid not in disabled:
            disabled.append(uuid)
            self._set_list("disabled-extensions", disabled)
            changed = True
        note = " (changes apply when GNOME Shell loads/restarts)"
        return ActionResult(
            action="disable",
            target=uuid,
            ok=True,
            message=f"Disabled {uuid} via gsettings{note}." if changed else f"{uuid} is already disabled.",
            backend=self.name,
            changed=changed,
        )

    def uninstall(self, uuid: str) -> ActionResult:
        return _remove_user_extension_dir(uuid, self.name)


class FilesystemBackend(ExtensionBackend):
    """Pure filesystem fallback: lists metadata and removes user extensions without GNOME tools."""

    name = "fs"

    def is_available(self) -> bool:
        return True

    def list_extensions(self, shell_version: Optional[str] = None) -> List[Extension]:
        fs_map = scan_filesystem_extensions(shell_version)
        for ext in fs_map.values():
            ext.state = "UNKNOWN"
        return sorted(fs_map.values(), key=lambda e: e.name.lower())

    def enable(self, uuid: str) -> ActionResult:
        raise UnsupportedError(
            "No active GNOME backend (`gnome-extensions`, `gdbus`, or `gsettings`) found to enable extensions."
        )

    def disable(self, uuid: str) -> ActionResult:
        raise UnsupportedError(
            "No active GNOME backend (`gnome-extensions`, `gdbus`, or `gsettings`) found to disable extensions."
        )

    def uninstall(self, uuid: str) -> ActionResult:
        return _remove_user_extension_dir(uuid, self.name)

    def get_master_enabled(self) -> Optional[bool]:
        return None

    def set_master_enabled(self, enabled: bool) -> ActionResult:
        raise UnsupportedError(
            "No `gsettings` binary found; cannot modify master extension toggle in pure filesystem mode."
        )


def all_backends() -> List[ExtensionBackend]:
    return [
        GnomeExtensionsCLIBackend(),
        GdbusBackend(),
        GSettingsBackend(),
        FilesystemBackend(),
    ]


def select_backend(preferred: str = "auto") -> Tuple[ExtensionBackend, List[str]]:
    """Return (active_backend, list_of_available_backend_names)."""
    pref = (preferred or os.environ.get("HAWKTUI_BACKEND") or "auto").strip().lower()
    if pref not in VALID_BACKENDS:
        raise HawkTuiError(
            f"Unknown backend '{pref}'. Valid options: {', '.join(VALID_BACKENDS)}",
        )

    candidates = all_backends()
    available = [b for b in candidates if b.is_available()]
    available_names = [b.name for b in available]

    if pref == "auto":
        return (available[0] if available else FilesystemBackend()), available_names

    for b in candidates:
        if b.name == pref:
            if not b.is_available():
                raise UnsupportedError(
                    f"Requested backend '{pref}' is not available on this system. "
                    f"Available backends: {', '.join(available_names) or 'fs'}"
                )
            return b, available_names

    return FilesystemBackend(), available_names
