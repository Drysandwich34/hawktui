"""Unified HawkTuiService combining backends, store, profiles, and diagnostics."""

from __future__ import annotations

import platform
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__
from .backends import ExtensionBackend, select_backend
from .compat import (
    detect_desktop,
    detect_distro,
    detect_gnome_shell_version,
    detect_session_type,
    detect_tools,
    get_system_extensions_dirs,
    get_user_extensions_dir,
    has_dbus_session,
    is_dir_writable,
)
from .models import (
    ActionResult,
    DoctorReport,
    Extension,
    HawkTuiError,
    NotFoundError,
    RemoteExtension,
    UpdateInfo,
)
from .profiles import apply_dconf_settings, build_profile, load_profile, save_profile
from .store import ExtensionStore, install_local_zip


class HawkTuiService:
    """High-level facade used identically by both the headless CLI and interactive TUI."""

    def __init__(
        self,
        backend: str = "auto",
        shell_version: Optional[str] = None,
        ego_url: Optional[str] = None,
    ) -> None:
        self._preferred_backend = backend
        self._shell_override = shell_version
        self.backend: ExtensionBackend
        self.available_backends: List[str]
        self.backend, self.available_backends = select_backend(backend)
        self.shell_version, self.shell_version_source = detect_gnome_shell_version(shell_version)
        self.store = ExtensionStore(base_url=ego_url)
        self._update_cache: Dict[str, UpdateInfo] = {}

    def refresh_backend(self) -> None:
        self.backend, self.available_backends = select_backend(self._preferred_backend)
        self.shell_version, self.shell_version_source = detect_gnome_shell_version(self._shell_override)

    def list_extensions(
        self,
        *,
        enabled_only: bool = False,
        disabled_only: bool = False,
        user_only: bool = False,
        system_only: bool = False,
        errors_only: bool = False,
        updates_only: bool = False,
        sort: str = "name",
        filter_text: str = "",
    ) -> List[Extension]:
        exts = self.backend.list_extensions(shell_version=self.shell_version)
        for ext in exts:
            upd = self._update_cache.get(ext.uuid)
            if upd:
                ext.update_available = upd.available_version

        filtered = exts
        if enabled_only:
            filtered = [e for e in filtered if e.enabled]
        if disabled_only:
            filtered = [e for e in filtered if not e.enabled]
        if user_only:
            filtered = [e for e in filtered if e.is_user]
        if system_only:
            filtered = [e for e in filtered if e.is_system]
        if errors_only:
            filtered = [e for e in filtered if e.has_error]
        if updates_only:
            filtered = [e for e in filtered if bool(e.update_available)]
        if filter_text:
            needle = filter_text.strip().lower()
            filtered = [
                e
                for e in filtered
                if needle in e.uuid.lower()
                or needle in e.name.lower()
                or needle in e.description.lower()
            ]

        key_map = {
            "name": lambda e: (e.name.lower(), e.uuid.lower()),
            "uuid": lambda e: e.uuid.lower(),
            "state": lambda e: (0 if e.enabled else 1, e.name.lower()),
            "scope": lambda e: (0 if e.is_user else 1, e.name.lower()),
            "version": lambda e: (e.display_version, e.name.lower()),
        }
        return sorted(filtered, key=key_map.get(sort.lower(), key_map["name"]))

    def get_info(self, uuid: str) -> Extension:
        ext = self.backend.get_info(uuid, shell_version=self.shell_version)
        upd = self._update_cache.get(ext.uuid)
        if upd:
            ext.update_available = upd.available_version
        return ext

    def get_errors(self, uuid: Optional[str] = None) -> Dict[str, List[str]]:
        if uuid:
            errs = list(self.backend.get_errors(uuid))
            try:
                ext = self.get_info(uuid)
                if ext.error and ext.error not in errs:
                    errs.insert(0, ext.error)
            except NotFoundError:
                pass
            return {uuid: errs} if errs else {}

        result: Dict[str, List[str]] = {}
        for ext in self.list_extensions():
            errs = list(self.backend.get_errors(ext.uuid))
            if ext.error and ext.error not in errs:
                errs.insert(0, ext.error)
            if errs:
                result[ext.uuid] = errs
        return result

    def enable(self, uuid: str) -> ActionResult:
        return self.backend.enable(uuid)

    def disable(self, uuid: str) -> ActionResult:
        return self.backend.disable(uuid)

    def toggle(self, uuid: str) -> ActionResult:
        ext = self.get_info(uuid)
        if ext.enabled:
            return self.disable(uuid)
        return self.enable(uuid)

    def uninstall(self, uuid: str) -> ActionResult:
        self._update_cache.pop(uuid, None)
        return self.backend.uninstall(uuid)

    def open_prefs(self, uuid: str) -> ActionResult:
        return self.backend.open_prefs(uuid)

    def reset(self, uuid: str) -> ActionResult:
        return self.backend.reset(uuid)

    def get_master_enabled(self) -> Optional[bool]:
        return self.backend.get_master_enabled()

    def set_master_enabled(self, enabled: bool) -> ActionResult:
        return self.backend.set_master_enabled(enabled)

    def search(
        self,
        query: str,
        *,
        sort: str = "popularity",
        page: int = 1,
        limit: int = 20,
        compatible_only: bool = True,
    ) -> List[RemoteExtension]:
        results = self.store.search(
            query=query,
            shell_version=self.shell_version,
            sort=sort,
            page=page,
            limit=limit,
            compatible_only=compatible_only,
        )
        installed_map = {e.uuid: e for e in self.list_extensions()}
        for rem in results:
            local = installed_map.get(rem.uuid)
            if local:
                rem.installed = True
                rem.installed_version = local.display_version
                rem.installed_enabled = local.enabled
        return results

    def install(
        self,
        target: str,
        *,
        enable: bool = False,
        force: bool = False,
        version: Optional[str] = None,
    ) -> ActionResult:
        path_candidate = Path(target).expanduser()
        if path_candidate.is_file() or target.endswith(".zip"):
            result, uuid = install_local_zip(
                path_candidate,
                shell_version=self.shell_version,
                force=force,
            )
        else:
            result, uuid = self.store.install_remote(
                target,
                shell_version=self.shell_version,
                force=force,
                specific_version=version,
            )

        self._update_cache.pop(uuid, None)

        if enable:
            try:
                en_res = self.enable(uuid)
                result.details["enabled"] = True
                result.message += f" {en_res.message}"
            except HawkTuiError as exc:
                result.details["enabled"] = False
                result.details["enable_warning"] = str(exc)
                result.message += f" (Note: could not enable immediately: {exc})"
        return result

    def check_updates(self) -> List[UpdateInfo]:
        exts = self.list_extensions(user_only=True)
        updates = self.store.check_updates(exts, shell_version=self.shell_version)
        self._update_cache = {u.uuid: u for u in updates}
        return updates

    def update(
        self,
        uuids: Optional[List[str]] = None,
        *,
        force: bool = False,
    ) -> List[ActionResult]:
        if uuids:
            targets = list(uuids)
        else:
            updates = self.check_updates()
            targets = [u.uuid for u in updates]
        if not targets:
            return []
        results: List[ActionResult] = []
        for uuid in targets:
            try:
                res = self.install(uuid, force=force)
                res.action = "update"
                results.append(res)
            except HawkTuiError as exc:
                results.append(
                    ActionResult(
                        action="update",
                        target=uuid,
                        ok=False,
                        message=str(exc),
                        backend=self.backend.name,
                    )
                )
        return results

    def export_profile(
        self,
        out_path: Optional[Path] = None,
        *,
        include_settings: bool = False,
    ) -> Dict[str, Any]:
        exts = self.list_extensions()
        profile = build_profile(
            extensions=exts,
            master_enabled=self.get_master_enabled(),
            shell_version=self.shell_version,
            include_settings=include_settings,
        )
        if out_path is not None:
            save_profile(profile, out_path)
        return profile

    def import_profile(
        self,
        path: Path,
        *,
        dry_run: bool = False,
        install_missing: bool = False,
        prune: bool = False,
        force: bool = False,
        include_settings: bool = False,
    ) -> List[ActionResult]:
        profile = load_profile(path)
        results: List[ActionResult] = []
        installed = {e.uuid: e for e in self.list_extensions()}

        desired_enabled = set(profile.get("enabled") or [])
        desired_disabled = set(profile.get("disabled") or [])
        if isinstance(profile.get("extensions"), list):
            for entry in profile["extensions"]:
                if isinstance(entry, dict) and entry.get("uuid"):
                    if entry.get("enabled"):
                        desired_enabled.add(entry["uuid"])
                    else:
                        desired_disabled.add(entry["uuid"])
        desired_disabled -= desired_enabled
        desired_all = desired_enabled | desired_disabled

        # Install missing extensions if requested
        if install_missing:
            for uuid in sorted(desired_all):
                if uuid in installed:
                    continue
                if dry_run:
                    results.append(
                        ActionResult(
                            action="install",
                            target=uuid,
                            ok=True,
                            message=f"[dry-run] Would install {uuid}",
                            backend=self.backend.name,
                            changed=False,
                        )
                    )
                    continue
                try:
                    res = self.install(uuid, force=force)
                    results.append(res)
                    installed[uuid] = Extension(uuid=uuid, name=uuid, scope="user", enabled=False)
                except HawkTuiError as exc:
                    results.append(
                        ActionResult(action="install", target=uuid, ok=False, message=str(exc), backend="store")
                    )

        # Apply master toggle if present
        if "master_enabled" in profile and profile["master_enabled"] is not None:
            want_master = bool(profile["master_enabled"])
            cur_master = self.get_master_enabled()
            if cur_master != want_master:
                if dry_run:
                    results.append(
                        ActionResult(
                            action="master",
                            target="user-extensions",
                            ok=True,
                            message=f"[dry-run] Would set master toggle to {'on' if want_master else 'off'}",
                            backend=self.backend.name,
                            changed=False,
                        )
                    )
                else:
                    try:
                        results.append(self.set_master_enabled(want_master))
                    except HawkTuiError as exc:
                        results.append(
                            ActionResult(action="master", target="user-extensions", ok=False, message=str(exc))
                        )

        # Enable desired
        for uuid in sorted(desired_enabled):
            if uuid not in installed:
                results.append(
                    ActionResult(
                        action="enable",
                        target=uuid,
                        ok=False,
                        message=f"Not installed (use --install-missing to fetch): {uuid}",
                        backend=self.backend.name,
                        changed=False,
                    )
                )
                continue
            if installed[uuid].enabled:
                continue
            if dry_run:
                results.append(
                    ActionResult(
                        action="enable",
                        target=uuid,
                        ok=True,
                        message=f"[dry-run] Would enable {uuid}",
                        backend=self.backend.name,
                        changed=False,
                    )
                )
                continue
            try:
                results.append(self.enable(uuid))
            except HawkTuiError as exc:
                results.append(ActionResult(action="enable", target=uuid, ok=False, message=str(exc)))

        # Disable desired
        for uuid in sorted(desired_disabled):
            if uuid not in installed or not installed[uuid].enabled:
                continue
            if dry_run:
                results.append(
                    ActionResult(
                        action="disable",
                        target=uuid,
                        ok=True,
                        message=f"[dry-run] Would disable {uuid}",
                        backend=self.backend.name,
                        changed=False,
                    )
                )
                continue
            try:
                results.append(self.disable(uuid))
            except HawkTuiError as exc:
                results.append(ActionResult(action="disable", target=uuid, ok=False, message=str(exc)))

        # Optionally prune unlisted user extensions
        if prune:
            for uuid, ext in sorted(installed.items()):
                if not ext.is_user or uuid in desired_all:
                    continue
                if dry_run:
                    results.append(
                        ActionResult(
                            action="uninstall",
                            target=uuid,
                            ok=True,
                            message=f"[dry-run] Would prune {uuid}",
                            backend=self.backend.name,
                            changed=False,
                        )
                    )
                    continue
                try:
                    results.append(self.uninstall(uuid))
                except HawkTuiError as exc:
                    results.append(ActionResult(action="uninstall", target=uuid, ok=False, message=str(exc)))

        # Optionally apply dconf settings
        if include_settings and profile.get("dconf_extensions"):
            if dry_run:
                results.append(
                    ActionResult(
                        action="settings",
                        target="dconf",
                        ok=True,
                        message="[dry-run] Would load dconf extension settings",
                        backend="dconf",
                        changed=False,
                    )
                )
            else:
                ok = apply_dconf_settings(profile)
                results.append(
                    ActionResult(
                        action="settings",
                        target="dconf",
                        ok=ok,
                        message="Loaded dconf extension settings." if ok else "Could not load dconf settings (`dconf` missing or failed).",
                        backend="dconf",
                    )
                )

        return results

    def doctor(self) -> DoctorReport:
        distro = detect_distro()
        tools = detect_tools()
        session = detect_session_type()
        desktop = detect_desktop()
        dbus_ok = has_dbus_session()
        user_dir = get_user_extensions_dir()
        sys_dirs = [
            {
                "path": str(d),
                "exists": d.is_dir(),
                "count": len([p for p in d.iterdir() if p.is_dir()]) if d.is_dir() else 0,
            }
            for d in get_system_extensions_dirs()
        ]
        exts = self.list_extensions()
        warnings: List[str] = []
        notes: List[str] = []

        if self.shell_version is None:
            warnings.append(
                "GNOME Shell version could not be detected. Pass --shell-version <ver> "
                "or set HAWKTUI_SHELL_VERSION for accurate store compatibility checks."
            )
        if not dbus_ok:
            notes.append(
                "No D-Bus session bus detected (headless/SSH/TTY). "
                "HawkTui falls back to gsettings or filesystem mode."
            )
        if not tools.get("glib-compile-schemas"):
            notes.append(
                "`glib-compile-schemas` not found; extensions with custom GSettings schemas "
                "may need it installed (glib2 / libglib2.0-bin)."
            )
        if not tools.get("dconf"):
            notes.append("`dconf` not found; profile --include-settings export/import is unavailable.")
        if distro.is_immutable_hint:
            notes.append(
                f"Detected immutable/atomic distro ({distro.pretty_name}). "
                "User-scoped extensions in XDG_DATA_HOME work without modifying the base image."
            )
        if session == "wayland":
            notes.append(
                "Wayland session detected: newly installed extensions typically require logging out "
                "and back in to be loaded by GNOME Shell."
            )
        err_count = sum(1 for e in exts if e.has_error)
        if err_count:
            warnings.append(f"{err_count} installed extension(s) report errors. Run `hawktui errors`.")

        return DoctorReport(
            app_version=__version__,
            python_version=platform.python_version(),
            distro=distro,
            session_type=session,
            desktop=desktop,
            has_dbus_session=dbus_ok,
            gnome_shell_version=self.shell_version,
            gnome_shell_version_source=self.shell_version_source,
            active_backend=self.backend.name,
            available_backends=list(self.available_backends),
            tools=tools,
            user_extensions_dir=str(user_dir),
            user_extensions_dir_exists=user_dir.is_dir(),
            user_extensions_dir_writable=is_dir_writable(user_dir),
            system_extensions_dirs=sys_dirs,
            master_enabled=self.get_master_enabled(),
            installed_count=len(exts),
            enabled_count=sum(1 for e in exts if e.enabled),
            error_count=err_count,
            warnings=warnings,
            notes=notes,
        )
