"""extensions.gnome.org API client, update checker, and safe atomic ZIP installer."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import __default_ego_url__, __version__
from .compat import (
    compare_versions,
    get_user_extensions_dir,
    is_shell_compatible,
    match_shell_version_entry,
    shell_version_key,
)
from .models import (
    ActionResult,
    Extension,
    IncompatibleError,
    NetworkError,
    NotFoundError,
    RemoteExtension,
    UpdateInfo,
)

_EXT_URL_PK_RE = re.compile(r"/extension/(\d+)(?:/|$)")
_USER_AGENT = f"HawkTui/{__version__} (+https://extensions.gnome.org)"


def _resolve_ego_url(base_url: Optional[str] = None) -> str:
    url = base_url or os.environ.get("HAWKTUI_EGO_URL") or __default_ego_url__
    return url.rstrip("/")


class ExtensionStore:
    """Client for extensions.gnome.org (or any compatible mirror/mock)."""

    def __init__(self, base_url: Optional[str] = None, timeout: int = 15) -> None:
        self.base_url = _resolve_ego_url(base_url)
        self.timeout = timeout

    def _get_json(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        url = f"{self.base_url}{path}"
        if params:
            qs = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None and v != ""})
            if qs:
                url = f"{url}?{qs}"
        req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise NotFoundError(f"Resource not found on extension store: {url}") from exc
            raise NetworkError(f"Store HTTP error {exc.code} for {url}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise NetworkError(f"Network error contacting {self.base_url}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise NetworkError(f"Invalid JSON response from {url}: {exc}") from exc

    def _post_json(self, path: str, payload: Any, params: Optional[Dict[str, Any]] = None) -> Any:
        url = f"{self.base_url}{path}"
        if params:
            qs = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None and v != ""})
            if qs:
                url = f"{url}?{qs}"
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "User-Agent": _USER_AGENT,
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise NotFoundError(f"Endpoint not found on extension store: {url}") from exc
            raise NetworkError(f"Store HTTP error {exc.code} for {url}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise NetworkError(f"Network error contacting {self.base_url}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise NetworkError(f"Invalid JSON response from {url}: {exc}") from exc

    def _download_file(self, url: str, dest: Path) -> Path:
        full_url = url if url.startswith(("http://", "https://")) else f"{self.base_url}{url}"
        req = urllib.request.Request(full_url, headers={"User-Agent": _USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=max(self.timeout, 30)) as resp:
                with dest.open("wb") as fh:
                    shutil.copyfileobj(resp, fh)
            return dest
        except urllib.error.HTTPError as exc:
            raise NetworkError(f"Failed to download extension (HTTP {exc.code}): {full_url}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise NetworkError(f"Download failed for {full_url}: {exc}") from exc

    def _to_remote(self, item: Dict[str, Any], shell_version: Optional[str] = None) -> RemoteExtension:
        sv_map = item.get("shell_version_map") or {}
        if not isinstance(sv_map, dict):
            sv_map = {}
        matched_ver, matched_entry = match_shell_version_entry(shell_version, sv_map)
        compatible = bool(matched_entry) if shell_version else bool(sv_map)
        latest_version = None
        download_url = item.get("download_url") or ""
        if isinstance(matched_entry, dict):
            ver = matched_entry.get("version")
            latest_version = None if ver is None else str(ver)
            if not download_url and matched_entry.get("pk"):
                uuid = item.get("uuid", "")
                download_url = f"/download-extension/{urllib.parse.quote(uuid)}.shell-extension.zip?version_tag={matched_entry['pk']}"
        elif item.get("version") is not None:
            latest_version = str(item["version"])

        link = str(item.get("link") or "")
        if link and not link.startswith(("http://", "https://")):
            link = f"{self.base_url}{link}"

        return RemoteExtension(
            uuid=str(item.get("uuid") or ""),
            name=str(item.get("name") or item.get("uuid") or ""),
            pk=item.get("pk"),
            creator=str(item.get("creator") or ""),
            creator_url=str(item.get("creator_url") or ""),
            description=str(item.get("description") or ""),
            link=link,
            icon=str(item.get("icon") or ""),
            downloads=int(item.get("downloads") or 0),
            latest_version=latest_version,
            shell_version_map=sv_map,
            download_url=download_url,
            compatible=compatible,
            matched_shell_version=matched_ver,
        )

    def search(
        self,
        query: str,
        shell_version: Optional[str] = None,
        sort: str = "popularity",
        page: int = 1,
        limit: int = 20,
        compatible_only: bool = True,
    ) -> List[RemoteExtension]:
        sort_map = {
            "popularity": "popularity",
            "popular": "popularity",
            "downloads": "downloads",
            "recent": "recent",
            "name": "name",
        }
        api_sort = sort_map.get(sort.lower(), "popularity")
        params: Dict[str, Any] = {
            "search": query,
            "sort": api_sort,
            "page": max(1, page),
        }
        if compatible_only and shell_version:
            params["shell_version"] = shell_version_key(shell_version) or shell_version

        data = self._get_json("/extension-query/", params=params)
        raw_list = data.get("extensions", []) if isinstance(data, dict) else []
        results: List[RemoteExtension] = []
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            rem = self._to_remote(item, shell_version=shell_version)
            if compatible_only and shell_version and not rem.compatible:
                continue
            results.append(rem)
            if limit > 0 and len(results) >= limit:
                break
        return results

    def get_info(
        self,
        uuid: Optional[str] = None,
        pk: Optional[int] = None,
        shell_version: Optional[str] = None,
    ) -> RemoteExtension:
        params: Dict[str, Any] = {}
        if uuid:
            params["uuid"] = uuid
        elif pk is not None:
            params["pk"] = pk
        else:
            raise ValueError("Either uuid or pk must be provided.")
        if shell_version:
            params["shell_version"] = shell_version_key(shell_version) or shell_version
        data = self._get_json("/extension-info/", params=params)
        if not isinstance(data, dict) or not data.get("uuid"):
            raise NotFoundError(f"Extension not found in store: {uuid or pk}")
        return self._to_remote(data, shell_version=shell_version)

    def resolve_target(self, target: str, shell_version: Optional[str] = None) -> RemoteExtension:
        """Resolve a UUID, numeric PK ID, or extensions.gnome.org URL to a RemoteExtension."""
        t = target.strip()
        if t.isdigit():
            return self.get_info(pk=int(t), shell_version=shell_version)
        m = _EXT_URL_PK_RE.search(t)
        if m:
            return self.get_info(pk=int(m.group(1)), shell_version=shell_version)
        return self.get_info(uuid=t, shell_version=shell_version)

    def check_updates(
        self,
        extensions: List[Extension],
        shell_version: Optional[str] = None,
    ) -> List[UpdateInfo]:
        """Check for updates using batch `/update-info/`, falling back to per-extension queries."""
        ext_map = {e.uuid: e for e in extensions if e.is_user}
        if not ext_map:
            return []

        updates: List[UpdateInfo] = []
        payload: Dict[str, Dict[str, Any]] = {}
        for uuid, ext in ext_map.items():
            ver_num: Any = 0
            if ext.version is not None:
                try:
                    ver_num = int(str(ext.version).strip())
                except ValueError:
                    ver_num = str(ext.version).strip()
            payload[uuid] = {"version": ver_num}

        params = {}
        if shell_version:
            params["shell_version"] = shell_version

        batch_ok = False
        try:
            data = self._post_json("/update-info/", payload, params=params)
            if isinstance(data, dict):
                batch_ok = True
                for uuid, status in data.items():
                    if uuid not in ext_map:
                        continue
                    action = status if isinstance(status, str) else ""
                    if action not in ("upgrade", "downgrade"):
                        continue
                    ext = ext_map[uuid]
                    available_ver = "latest"
                    download_url = ""
                    pk = None
                    try:
                        rem = self.get_info(uuid=uuid, shell_version=shell_version)
                        if rem.latest_version:
                            available_ver = rem.latest_version
                        download_url = rem.download_url
                        pk = rem.pk
                    except (NetworkError, NotFoundError):
                        pass
                    updates.append(
                        UpdateInfo(
                            uuid=uuid,
                            name=ext.name,
                            current_version=ext.display_version,
                            available_version=available_ver,
                            scope=ext.scope,
                            action=action,
                            download_url=download_url,
                            pk=pk,
                        )
                    )
        except (NetworkError, NotFoundError):
            batch_ok = False

        if not batch_ok:
            for uuid, ext in ext_map.items():
                try:
                    rem = self.get_info(uuid=uuid, shell_version=shell_version)
                except (NetworkError, NotFoundError):
                    continue
                if not rem.latest_version:
                    continue
                if compare_versions(ext.version, rem.latest_version) < 0:
                    updates.append(
                        UpdateInfo(
                            uuid=uuid,
                            name=ext.name,
                            current_version=ext.display_version,
                            available_version=rem.latest_version,
                            scope=ext.scope,
                            action="upgrade",
                            download_url=rem.download_url,
                            pk=rem.pk,
                        )
                    )
        return sorted(updates, key=lambda u: u.name.lower())

    def install_remote(
        self,
        target: str,
        shell_version: Optional[str] = None,
        force: bool = False,
        specific_version: Optional[str] = None,
    ) -> Tuple[ActionResult, str]:
        """Download and atomically install an extension from the store.

        Returns (ActionResult, installed_uuid).
        """
        lookup_shell = None if force else shell_version
        rem = self.resolve_target(target, shell_version=lookup_shell)
        if not rem.compatible and not force and shell_version:
            supported = ", ".join(sorted(rem.shell_version_map.keys())) or "unknown"
            raise IncompatibleError(
                f"'{rem.name}' ({rem.uuid}) does not list support for GNOME Shell {shell_version}. "
                f"Supported: {supported}. Re-run with --force to override."
            )

        download_url = rem.download_url
        if specific_version and rem.shell_version_map:
            entry = None
            for k, v in rem.shell_version_map.items():
                if str(v.get("version")) == str(specific_version):
                    entry = v
                    break
            if entry and entry.get("pk"):
                download_url = f"/download-extension/{urllib.parse.quote(rem.uuid)}.shell-extension.zip?version_tag={entry['pk']}"
            else:
                raise NotFoundError(f"Version {specific_version} not found for {rem.uuid}.")

        if not download_url:
            # Fallback to newest entry in shell_version_map when --force is passed
            _, entry = match_shell_version_entry(None, rem.shell_version_map)
            if entry and entry.get("pk"):
                download_url = f"/download-extension/{urllib.parse.quote(rem.uuid)}.shell-extension.zip?version_tag={entry['pk']}"
        if not download_url:
            raise IncompatibleError(
                f"No downloadable build found for '{rem.uuid}'"
                + (f" matching GNOME Shell {shell_version}." if shell_version else ".")
            )

        with tempfile.TemporaryDirectory(prefix="hawktui-") as tmp:
            zip_path = Path(tmp) / f"{rem.uuid}.zip"
            self._download_file(download_url, zip_path)
            result, uuid = install_local_zip(
                zip_path,
                expected_uuid=rem.uuid,
                shell_version=shell_version,
                force=force,
            )
            result.details["source"] = "store"
            result.details["store_url"] = rem.full_url
            return result, uuid


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    """Safely extract a ZIP archive while preventing zip-slip path traversal."""
    dest_resolved = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            member_path = Path(info.filename)
            if member_path.is_absolute() or ".." in member_path.parts:
                raise IncompatibleError(f"Refusing unsafe path in zip archive: {info.filename}")
            target = (dest_resolved / member_path).resolve()
            if target != dest_resolved and dest_resolved not in target.parents:
                raise IncompatibleError(f"Zip archive attempts path traversal: {info.filename}")
        zf.extractall(dest_resolved)


def _locate_extension_root(extracted: Path) -> Path:
    if (extracted / "metadata.json").is_file():
        return extracted
    children = [p for p in extracted.iterdir() if p.is_dir()]
    if len(children) == 1 and (children[0] / "metadata.json").is_file():
        return children[0]
    for child in children:
        if (child / "metadata.json").is_file():
            return child
    raise IncompatibleError("Extension archive does not contain a valid metadata.json file.")


def _compile_schemas_if_present(ext_dir: Path) -> bool:
    schemas_dir = ext_dir / "schemas"
    if not schemas_dir.is_dir():
        return False
    compiler = shutil.which("glib-compile-schemas")
    if not compiler:
        return False
    try:
        proc = subprocess.run(
            [compiler, str(schemas_dir)],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def install_local_zip(
    zip_path: Path,
    expected_uuid: Optional[str] = None,
    shell_version: Optional[str] = None,
    force: bool = False,
) -> Tuple[ActionResult, str]:
    """Validate and atomically install a local `.zip` / `.shell-extension.zip` archive."""
    if not zip_path.is_file():
        raise NotFoundError(f"Extension archive not found: {zip_path}")
    if not zipfile.is_zipfile(zip_path):
        raise IncompatibleError(f"File is not a valid zip archive: {zip_path}")

    user_ext_dir = get_user_extensions_dir()
    user_ext_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="hawktui-stage-") as stage_tmp:
        stage_extract = Path(stage_tmp) / "extract"
        stage_extract.mkdir()
        _safe_extract_zip(zip_path, stage_extract)
        root = _locate_extension_root(stage_extract)

        try:
            meta = json.loads((root / "metadata.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise IncompatibleError(f"Invalid metadata.json in archive: {exc}") from exc

        uuid = str(meta.get("uuid") or "").strip()
        if not uuid:
            raise IncompatibleError("Extension metadata.json is missing required 'uuid' field.")
        if "/" in uuid or "\\" in uuid or ".." in uuid:
            raise IncompatibleError(f"Refusing invalid extension UUID: {uuid}")
        if expected_uuid and uuid != expected_uuid:
            raise IncompatibleError(
                f"Archive UUID '{uuid}' does not match expected UUID '{expected_uuid}'."
            )

        supported = [str(v) for v in (meta.get("shell-version") or [])]
        compat = is_shell_compatible(shell_version, supported)
        if compat is False and not force:
            raise IncompatibleError(
                f"Extension '{uuid}' supports GNOME Shell {', '.join(supported)}, "
                f"not {shell_version}. Use --force to install anyway."
            )

        target_dir = user_ext_dir / uuid
        # Stage sibling directory on same filesystem for atomic swap
        staging_dir = user_ext_dir / f".{uuid}.hawktui-staging"
        backup_dir = user_ext_dir / f".{uuid}.hawktui-backup"

        if staging_dir.exists():
            shutil.rmtree(staging_dir)
        shutil.copytree(root, staging_dir)
        schemas_compiled = _compile_schemas_if_present(staging_dir)

        had_previous = target_dir.exists() or target_dir.is_symlink()
        try:
            if backup_dir.exists():
                shutil.rmtree(backup_dir)
            if had_previous:
                target_dir.rename(backup_dir)
            staging_dir.rename(target_dir)
            if backup_dir.exists():
                shutil.rmtree(backup_dir)
        except OSError:
            if not target_dir.exists() and backup_dir.exists():
                backup_dir.rename(target_dir)
            if staging_dir.exists():
                shutil.rmtree(staging_dir)
            raise

        version_display = str(meta.get("version-name") or meta.get("version") or "-")
        action_verb = "Updated" if had_previous else "Installed"
        return (
            ActionResult(
                action="install",
                target=uuid,
                ok=True,
                message=f"{action_verb} {meta.get('name', uuid)} ({uuid}) v{version_display} to {target_dir}.",
                backend="store/fs",
                details={
                    "name": meta.get("name", uuid),
                    "version": meta.get("version"),
                    "version_name": meta.get("version-name"),
                    "path": str(target_dir),
                    "replaced_existing": had_previous,
                    "schemas_compiled": schemas_compiled,
                    "source": "local",
                },
            ),
            uuid,
        )
