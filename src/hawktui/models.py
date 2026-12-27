"""Data models, exceptions, and exit codes for HawkTui."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import Any, Dict, List, Optional


class ExitCode(IntEnum):
    """Consistent, script-friendly exit codes for headless CLI usage."""

    OK = 0
    ERROR = 1
    USAGE = 2
    NOT_FOUND = 3
    INCOMPATIBLE = 4
    NETWORK = 5
    PERMISSION = 6
    UNSUPPORTED = 7


class HawkTuiError(Exception):
    """Base error carrying a structured CLI exit code."""

    exit_code: ExitCode = ExitCode.ERROR

    def __init__(self, message: str, exit_code: Optional[ExitCode] = None) -> None:
        super().__init__(message)
        if exit_code is not None:
            self.exit_code = exit_code


class NotFoundError(HawkTuiError):
    exit_code = ExitCode.NOT_FOUND


class IncompatibleError(HawkTuiError):
    exit_code = ExitCode.INCOMPATIBLE


class NetworkError(HawkTuiError):
    exit_code = ExitCode.NETWORK


class PermissionDeniedError(HawkTuiError):
    exit_code = ExitCode.PERMISSION


class UnsupportedError(HawkTuiError):
    exit_code = ExitCode.UNSUPPORTED


@dataclass
class Extension:
    """Represents an installed GNOME Shell extension."""

    uuid: str
    name: str
    description: str = ""
    version: Optional[str] = None
    version_name: Optional[str] = None
    state: str = "UNKNOWN"  # ENABLED, DISABLED, INITIALIZED, ERROR, OUT_OF_DATE, DOWNLOADING, UNINSTALLED, UNKNOWN
    enabled: bool = False
    scope: str = "user"  # "user" or "system"
    path: Optional[Path] = None
    url: str = ""
    shell_versions: List[str] = field(default_factory=list)
    settings_schema: str = ""
    gettext_domain: str = ""
    has_prefs: bool = False
    has_error: bool = False
    error: str = ""
    can_change: bool = True
    compatible: Optional[bool] = None
    update_available: Optional[str] = None
    raw_type: Optional[int] = None  # 1 = system, 2 = per-user

    @property
    def display_version(self) -> str:
        if self.version_name:
            return str(self.version_name)
        if self.version is not None and str(self.version) != "":
            return str(self.version)
        return "-"

    @property
    def is_user(self) -> bool:
        return self.scope == "user"

    @property
    def is_system(self) -> bool:
        return self.scope == "system"

    @property
    def short_description(self) -> str:
        first_line = (self.description or "").strip().splitlines()
        return first_line[0].strip() if first_line else ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "uuid": self.uuid,
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "version_name": self.version_name,
            "display_version": self.display_version,
            "state": self.state,
            "enabled": self.enabled,
            "scope": self.scope,
            "path": str(self.path) if self.path else None,
            "url": self.url,
            "shell_versions": list(self.shell_versions),
            "settings_schema": self.settings_schema,
            "gettext_domain": self.gettext_domain,
            "has_prefs": self.has_prefs,
            "has_error": self.has_error,
            "error": self.error,
            "can_change": self.can_change,
            "compatible": self.compatible,
            "update_available": self.update_available,
        }


@dataclass
class RemoteExtension:
    """Represents an extension listing from extensions.gnome.org."""

    uuid: str
    name: str
    pk: Optional[int] = None
    creator: str = ""
    creator_url: str = ""
    description: str = ""
    link: str = ""
    icon: str = ""
    downloads: int = 0
    latest_version: Optional[str] = None
    shell_version_map: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    download_url: str = ""
    compatible: bool = False
    matched_shell_version: Optional[str] = None
    installed: bool = False
    installed_version: Optional[str] = None
    installed_enabled: Optional[bool] = None

    @property
    def full_url(self) -> str:
        if not self.link:
            return ""
        if self.link.startswith("http://") or self.link.startswith("https://"):
            return self.link
        return f"https://extensions.gnome.org{self.link}"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "uuid": self.uuid,
            "name": self.name,
            "pk": self.pk,
            "creator": self.creator,
            "description": self.description,
            "url": self.full_url,
            "downloads": self.downloads,
            "latest_version": self.latest_version,
            "shell_versions": sorted(self.shell_version_map.keys()),
            "download_url": self.download_url,
            "compatible": self.compatible,
            "matched_shell_version": self.matched_shell_version,
            "installed": self.installed,
            "installed_version": self.installed_version,
            "installed_enabled": self.installed_enabled,
        }


@dataclass
class UpdateInfo:
    """Describes an available update for an installed extension."""

    uuid: str
    name: str
    current_version: str
    available_version: str
    scope: str = "user"
    action: str = "upgrade"  # "upgrade" or "downgrade"
    download_url: str = ""
    pk: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "uuid": self.uuid,
            "name": self.name,
            "current_version": self.current_version,
            "available_version": self.available_version,
            "scope": self.scope,
            "action": self.action,
            "download_url": self.download_url,
            "pk": self.pk,
        }


@dataclass
class ActionResult:
    """Structured result for mutating commands (enable/disable/install/etc.)."""

    action: str
    target: str
    ok: bool
    message: str = ""
    backend: str = ""
    changed: bool = True
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "action": self.action,
            "target": self.target,
            "ok": self.ok,
            "message": self.message,
            "backend": self.backend,
            "changed": self.changed,
        }
        if self.details:
            data["details"] = self.details
        return data


@dataclass
class DistroInfo:
    """Detected OS / Linux distribution metadata."""

    name: str
    distro_id: str
    version: str = ""
    pretty_name: str = ""
    platform: str = ""
    is_immutable_hint: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "id": self.distro_id,
            "version": self.version,
            "pretty_name": self.pretty_name,
            "platform": self.platform,
            "is_immutable_hint": self.is_immutable_hint,
        }


@dataclass
class DoctorReport:
    """Environment diagnostics for cross-distro troubleshooting."""

    app_version: str
    python_version: str
    distro: DistroInfo
    session_type: str
    desktop: str
    has_dbus_session: bool
    gnome_shell_version: Optional[str]
    gnome_shell_version_source: str
    active_backend: str
    available_backends: List[str]
    tools: Dict[str, Optional[str]]
    user_extensions_dir: str
    user_extensions_dir_exists: bool
    user_extensions_dir_writable: bool
    system_extensions_dirs: List[Dict[str, Any]]
    master_enabled: Optional[bool]
    installed_count: int
    enabled_count: int
    error_count: int
    warnings: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "app_version": self.app_version,
            "python_version": self.python_version,
            "distro": self.distro.to_dict(),
            "session_type": self.session_type,
            "desktop": self.desktop,
            "has_dbus_session": self.has_dbus_session,
            "gnome_shell_version": self.gnome_shell_version,
            "gnome_shell_version_source": self.gnome_shell_version_source,
            "active_backend": self.active_backend,
            "available_backends": list(self.available_backends),
            "tools": dict(self.tools),
            "user_extensions_dir": self.user_extensions_dir,
            "user_extensions_dir_exists": self.user_extensions_dir_exists,
            "user_extensions_dir_writable": self.user_extensions_dir_writable,
            "system_extensions_dirs": list(self.system_extensions_dirs),
            "master_enabled": self.master_enabled,
            "installed_count": self.installed_count,
            "enabled_count": self.enabled_count,
            "error_count": self.error_count,
            "warnings": list(self.warnings),
            "notes": list(self.notes),
        }
