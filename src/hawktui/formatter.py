"""Output formatting (human table, plain TSV, JSON, ANSI colors) and shell completions."""

from __future__ import annotations

import json
import os
import shutil
import sys
from typing import Any, Dict, List, Optional, Sequence

from .models import ActionResult, DoctorReport, Extension, RemoteExtension, UpdateInfo


def should_use_color(no_color: bool = False, stream: Any = None) -> bool:
    if no_color:
        return False
    if os.environ.get("NO_COLOR") is not None:
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    target = stream if stream is not None else sys.stdout
    return hasattr(target, "isatty") and bool(target.isatty())


class Palette:
    """Minimal ANSI color helper that cleanly becomes no-op without color support."""

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def _wrap(self, code: str, text: str) -> str:
        if not self.enabled:
            return text
        return f"\033[{code}m{text}\033[0m"

    def bold(self, text: str) -> str:
        return self._wrap("1", text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def green(self, text: str) -> str:
        return self._wrap("32", text)

    def red(self, text: str) -> str:
        return self._wrap("31", text)

    def yellow(self, text: str) -> str:
        return self._wrap("33", text)

    def cyan(self, text: str) -> str:
        return self._wrap("36", text)

    def magenta(self, text: str) -> str:
        return self._wrap("35", text)


def _truncate(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width <= 1:
        return text[:width]
    return text[: width - 1] + "…"


def _term_width() -> int:
    try:
        return shutil.get_terminal_size((100, 24)).columns
    except OSError:
        return 100


def dumps_json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False)


def format_extensions_table(
    extensions: Sequence[Extension],
    *,
    plain: bool = False,
    color: bool = False,
) -> str:
    if plain:
        lines = []
        for e in extensions:
            state = "enabled" if e.enabled else ("error" if e.has_error else e.state.lower())
            upd = e.update_available or "-"
            lines.append(f"{e.uuid}\t{state}\t{e.scope}\t{e.display_version}\t{upd}\t{e.name}")
        return "\n".join(lines)

    pal = Palette(color)
    if not extensions:
        return pal.dim("No extensions found.")

    cols = _term_width()
    state_w = 10
    scope_w = 6
    ver_w = 8
    uuid_w = min(38, max(22, int(cols * 0.34)))
    name_w = max(16, cols - (state_w + scope_w + ver_w + uuid_w + 10))

    header = (
        f"{'STATE':<{state_w}}  {'NAME':<{name_w}}  {'UUID':<{uuid_w}}  "
        f"{'VER':<{ver_w}}  {'SCOPE':<{scope_w}}"
    )
    out = [pal.bold(header), pal.dim("─" * min(cols, len(header)))]
    for e in extensions:
        if e.has_error:
            badge_raw = "✖ error"
            badge = pal.red(f"{badge_raw:<{state_w}}")
        elif e.enabled:
            badge_raw = "● on"
            badge = pal.green(f"{badge_raw:<{state_w}}")
        elif e.state == "UNKNOWN":
            badge_raw = "? unknown"
            badge = pal.dim(f"{badge_raw:<{state_w}}")
        else:
            badge_raw = "○ off"
            badge = pal.dim(f"{badge_raw:<{state_w}}")

        name_txt = _truncate(e.name, name_w)
        if e.update_available:
            suffix = " ▲"
            name_txt = _truncate(e.name, max(1, name_w - len(suffix))) + suffix
        uuid_txt = _truncate(e.uuid, uuid_w)
        ver_txt = _truncate(e.display_version, ver_w)
        scope_txt = pal.cyan(f"{e.scope:<{scope_w}}") if e.is_system else f"{e.scope:<{scope_w}}"

        name_col = f"{name_txt:<{name_w}}"
        if e.update_available:
            name_col = pal.yellow(name_col)

        out.append(f"{badge}  {name_col}  {pal.dim(f'{uuid_txt:<{uuid_w}}')}  {ver_txt:<{ver_w}}  {scope_txt}")
    return "\n".join(out)


def format_extension_detail(
    ext: Extension,
    *,
    plain: bool = False,
    color: bool = False,
) -> str:
    if plain:
        pairs = [
            ("uuid", ext.uuid),
            ("name", ext.name),
            ("state", ext.state),
            ("enabled", "true" if ext.enabled else "false"),
            ("scope", ext.scope),
            ("version", ext.display_version),
            ("compatible", "-" if ext.compatible is None else ("true" if ext.compatible else "false")),
            ("shell_versions", ",".join(ext.shell_versions) or "-"),
            ("has_prefs", "true" if ext.has_prefs else "false"),
            ("settings_schema", ext.settings_schema or "-"),
            ("path", str(ext.path) if ext.path else "-"),
            ("url", ext.url or "-"),
            ("update_available", ext.update_available or "-"),
            ("error", ext.error or "-"),
            ("description", (ext.description or "").replace("\n", " ")),
        ]
        return "\n".join(f"{k}\t{v}" for k, v in pairs)

    pal = Palette(color)
    state_str = (
        pal.red(f"ERROR ({ext.error})")
        if ext.has_error
        else (pal.green("ENABLED") if ext.enabled else pal.dim(ext.state))
    )
    compat_str = (
        pal.green("compatible")
        if ext.compatible is True
        else (pal.yellow("incompatible") if ext.compatible is False else pal.dim("unknown"))
    )

    lines = [
        pal.bold(ext.name),
        pal.dim("─" * min(72, max(20, len(ext.name)))),
        f"  UUID:        {ext.uuid}",
        f"  State:       {state_str}",
        f"  Scope:       {ext.scope}",
        f"  Version:     {ext.display_version}"
        + (pal.yellow(f"  (update: {ext.update_available})") if ext.update_available else ""),
        f"  Compat:      {compat_str}"
        + (f"  [{', '.join(ext.shell_versions)}]" if ext.shell_versions else ""),
        f"  Prefs:       {'yes' if ext.has_prefs else 'no'}",
    ]
    if ext.settings_schema:
        lines.append(f"  Schema:      {ext.settings_schema}")
    if ext.path:
        lines.append(f"  Path:        {ext.path}")
    if ext.url:
        lines.append(f"  URL:         {ext.url}")
    if ext.description:
        lines.append("")
        for dline in ext.description.strip().splitlines():
            lines.append(f"  {dline}")
    return "\n".join(lines)


def format_remote_list(
    items: Sequence[RemoteExtension],
    *,
    plain: bool = False,
    color: bool = False,
) -> str:
    if plain:
        lines = []
        for r in items:
            comp = "yes" if r.compatible else "no"
            inst = "installed" if r.installed else "-"
            lines.append(f"{r.uuid}\t{r.pk or '-'}\t{r.downloads}\t{r.latest_version or '-'}\t{comp}\t{inst}\t{r.name}")
        return "\n".join(lines)

    pal = Palette(color)
    if not items:
        return pal.dim("No matching extensions found.")

    cols = _term_width()
    dl_w = 8
    ver_w = 6
    uuid_w = min(36, max(20, int(cols * 0.34)))
    status_w = 10
    name_w = max(16, cols - (dl_w + ver_w + uuid_w + status_w + 10))
    header = f"{'NAME':<{name_w}}  {'UUID':<{uuid_w}}  {'VER':<{ver_w}}  {'DL':>{dl_w}}  {'STATUS':<{status_w}}"
    out = [pal.bold(header), pal.dim("─" * min(cols, len(header)))]
    for r in items:
        if r.installed:
            st = pal.green(f"{'installed':<{status_w}}")
        elif r.compatible:
            st = pal.cyan(f"{'compat':<{status_w}}")
        else:
            st = pal.yellow(f"{'unlisted':<{status_w}}")
        dl_txt = _format_compact_number(r.downloads)
        out.append(
            f"{_truncate(r.name, name_w):<{name_w}}  "
            f"{pal.dim(f'{_truncate(r.uuid, uuid_w):<{uuid_w}}')}  "
            f"{_truncate(r.latest_version or '-', ver_w):<{ver_w}}  "
            f"{dl_txt:>{dl_w}}  {st}"
        )
    return "\n".join(out)


def _format_compact_number(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def format_updates_table(
    updates: Sequence[UpdateInfo],
    *,
    plain: bool = False,
    color: bool = False,
) -> str:
    if plain:
        return "\n".join(
            f"{u.uuid}\t{u.current_version}\t{u.available_version}\t{u.action}\t{u.name}"
            for u in updates
        )
    pal = Palette(color)
    if not updates:
        return pal.green("All user extensions are up to date.")
    out = [pal.bold(f"{len(updates)} update(s) available:"), ""]
    for u in updates:
        arrow = pal.yellow(f"{u.current_version} -> {u.available_version}")
        out.append(f"  ▲ {pal.bold(u.name)} ({pal.dim(u.uuid)}): {arrow}")
    return "\n".join(out)


def format_actions(
    results: Sequence[ActionResult],
    *,
    plain: bool = False,
    color: bool = False,
) -> str:
    if plain:
        return "\n".join(
            f"{r.action}\t{r.target}\t{'ok' if r.ok else 'err'}\t{r.backend}\t{r.message}"
            for r in results
        )
    pal = Palette(color)
    lines = []
    for r in results:
        mark = pal.green("✓") if r.ok else pal.red("✖")
        lines.append(f"{mark} {r.message}")
    return "\n".join(lines)


def format_doctor(
    report: DoctorReport,
    *,
    plain: bool = False,
    color: bool = False,
) -> str:
    if plain:
        rows = [
            ("app_version", report.app_version),
            ("python_version", report.python_version),
            ("distro", report.distro.pretty_name),
            ("session_type", report.session_type),
            ("desktop", report.desktop),
            ("dbus_session", "yes" if report.has_dbus_session else "no"),
            ("gnome_shell", report.gnome_shell_version or "unavailable"),
            ("gnome_shell_source", report.gnome_shell_version_source),
            ("active_backend", report.active_backend),
            ("available_backends", ",".join(report.available_backends)),
            ("master_enabled", "-" if report.master_enabled is None else ("on" if report.master_enabled else "off")),
            ("user_extensions_dir", report.user_extensions_dir),
            ("user_dir_writable", "yes" if report.user_extensions_dir_writable else "no"),
            ("installed_count", str(report.installed_count)),
            ("enabled_count", str(report.enabled_count)),
            ("error_count", str(report.error_count)),
        ]
        return "\n".join(f"{k}\t{v}" for k, v in rows)

    pal = Palette(color)
    shell_txt = (
        f"{report.gnome_shell_version} ({report.gnome_shell_version_source})"
        if report.gnome_shell_version
        else pal.yellow("not detected")
    )
    master_txt = (
        pal.green("on")
        if report.master_enabled is True
        else (pal.red("off") if report.master_enabled is False else pal.dim("unknown"))
    )
    lines = [
        pal.bold(f"HawkTui {report.app_version} — Environment Diagnostics"),
        pal.dim("─" * 52),
        f"  Distro / OS:     {report.distro.pretty_name}",
        f"  Python:          {report.python_version}",
        f"  Session:         {report.session_type}  (desktop: {report.desktop})",
        f"  D-Bus Session:   {pal.green('connected') if report.has_dbus_session else pal.yellow('unavailable (headless)')}",
        f"  GNOME Shell:     {shell_txt}",
        f"  Active Backend:  {pal.cyan(report.active_backend)}  (available: {', '.join(report.available_backends)})",
        f"  Master Toggle:   {master_txt}",
        f"  Extensions:      {report.installed_count} installed, {report.enabled_count} enabled, {report.error_count} errors",
        "",
        pal.bold("Directories"),
        f"  User:            {report.user_extensions_dir} "
        + (pal.green("[writable]") if report.user_extensions_dir_writable else pal.red("[read-only]")),
    ]
    for sd in report.system_extensions_dirs:
        status = f"{sd['count']} ext" if sd["exists"] else "missing"
        lines.append(f"  System:          {sd['path']} ({status})")

    lines.append("")
    lines.append(pal.bold("Tools"))
    for name, path in report.tools.items():
        status = pal.green(path) if path else pal.dim("not found")
        lines.append(f"  {name:<22} {status}")

    if report.warnings:
        lines.append("")
        lines.append(pal.yellow(pal.bold("Warnings")))
        for w in report.warnings:
            lines.append(f"  ! {w}")
    if report.notes:
        lines.append("")
        lines.append(pal.bold("Notes"))
        for n in report.notes:
            lines.append(f"  · {n}")
    return "\n".join(lines)


def format_errors(
    errors: Dict[str, List[str]],
    *,
    plain: bool = False,
    color: bool = False,
) -> str:
    if plain:
        lines = []
        for uuid, errs in errors.items():
            for e in errs:
                lines.append(f"{uuid}\t{e}")
        return "\n".join(lines)
    pal = Palette(color)
    if not errors:
        return pal.green("No extension errors reported.")
    out = []
    for uuid, errs in errors.items():
        out.append(pal.red(pal.bold(f"✖ {uuid}")))
        for e in errs:
            for eline in str(e).splitlines():
                out.append(f"    {eline}")
    return "\n".join(out)


def generate_completion(shell: str) -> str:
    s = shell.lower().strip()
    cmds = (
        "tui list ls info enable disable toggle master search install "
        "uninstall remove rm update upgrade prefs errors export import doctor completion"
    )
    if s == "bash":
        return f"""_hawktui_complete() {{
    local cur prev commands
    COMPREPLY=()
    cur="${{COMP_WORDS[COMP_CWORD]}}"
    prev="${{COMP_WORDS[COMP_CWORD-1]}}"
    commands="{cmds}"
    if [[ ${{COMP_CWORD}} -eq 1 ]]; then
        COMPREPLY=( $(compgen -W "${{commands}} --help --version --headless --json --plain --no-color --quiet --yes --shell-version --backend --ego-url" -- "${{cur}}") )
        return 0
    fi
    case "${{prev}}" in
        master)
            COMPREPLY=( $(compgen -W "on off toggle status" -- "${{cur}}") )
            return 0
            ;;
        completion)
            COMPREPLY=( $(compgen -W "bash zsh fish" -- "${{cur}}") )
            return 0
            ;;
        --backend)
            COMPREPLY=( $(compgen -W "auto cli gdbus gsettings fs" -- "${{cur}}") )
            return 0
            ;;
        --sort)
            COMPREPLY=( $(compgen -W "name uuid state scope version popularity downloads recent" -- "${{cur}}") )
            return 0
            ;;
    esac
}}
complete -F _hawktui_complete hawktui
"""
    if s == "zsh":
        return """#compdef hawktui
_hawktui() {
    local -a commands
    commands=(
        'tui:Launch interactive terminal UI'
        'list:List installed GNOME extensions'
        'info:Show details for an extension'
        'enable:Enable extension(s)'
        'disable:Disable extension(s)'
        'toggle:Toggle extension(s) on/off'
        'master:Control master user-extensions switch'
        'search:Search extensions.gnome.org'
        'install:Install from store or local zip'
        'uninstall:Uninstall user extension(s)'
        'update:Check or apply extension updates'
        'prefs:Open extension preferences'
        'errors:Show extension errors'
        'export:Export declarative profile JSON'
        'import:Apply declarative profile JSON'
        'doctor:Run cross-distro environment diagnostics'
        'completion:Generate shell completion script'
    )
    if (( CURRENT == 2 )); then
        _describe 'command' commands
    fi
}
_hawktui "$@"
"""
    if s == "fish":
        return """set -l cmds tui list ls info enable disable toggle master search install uninstall remove rm update upgrade prefs errors export import doctor completion
complete -c hawktui -f -n "not __fish_seen_subcommand_from $cmds" -a "$cmds"
complete -c hawktui -l json -d "Output machine-readable JSON"
complete -c hawktui -l plain -d "Output tab-separated plain text"
complete -c hawktui -l headless -d "Force non-interactive headless mode"
complete -c hawktui -l no-color -d "Disable ANSI colors"
complete -c hawktui -s y -l yes -d "Assume yes for confirmations"
complete -c hawktui -l backend -a "auto cli gdbus gsettings fs" -d "Select backend"
complete -c hawktui -l shell-version -d "Override GNOME Shell version"
complete -c hawktui -n "__fish_seen_subcommand_from master" -a "on off toggle status"
complete -c hawktui -n "__fish_seen_subcommand_from completion" -a "bash zsh fish"
"""
    raise ValueError(f"Unsupported shell '{shell}'. Choose from: bash, zsh, fish.")
