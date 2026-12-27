"""Command-line interface (headless-first + interactive TUI launcher) for HawkTui."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional, Sequence

from . import __app_name__, __cli_name__, __version__
from .backends import VALID_BACKENDS
from .formatter import (
    Palette,
    dumps_json,
    format_actions,
    format_doctor,
    format_errors,
    format_extension_detail,
    format_extensions_table,
    format_remote_list,
    format_updates_table,
    generate_completion,
    should_use_color,
)
from .models import ActionResult, ExitCode, HawkTuiError
from .service import HawkTuiService


def _add_shared_flags(parser: argparse.ArgumentParser, suppress_defaults: bool = False) -> None:
    d = argparse.SUPPRESS if suppress_defaults else False
    dn = argparse.SUPPRESS if suppress_defaults else None
    da = argparse.SUPPRESS if suppress_defaults else "auto"

    grp = parser.add_argument_group("global options")
    grp.add_argument(
        "--headless",
        action="store_true",
        default=d,
        help="Force non-interactive headless mode (never start TUI or prompt).",
    )
    grp.add_argument(
        "--json",
        action="store_true",
        default=d,
        help="Output machine-readable JSON to stdout.",
    )
    grp.add_argument(
        "--plain",
        action="store_true",
        default=d,
        help="Output plain tab-separated text (no borders or ANSI escapes).",
    )
    grp.add_argument(
        "--no-color",
        action="store_true",
        default=d,
        help="Disable ANSI colors (also respects NO_COLOR env var).",
    )
    grp.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        default=d,
        help="Suppress non-essential output.",
    )
    grp.add_argument(
        "-y",
        "--yes",
        action="store_true",
        default=d,
        help="Automatically confirm prompts.",
    )
    grp.add_argument(
        "--backend",
        choices=VALID_BACKENDS,
        default=da,
        help="Force backend: auto, cli, gdbus, gsettings, or fs.",
    )
    grp.add_argument(
        "--shell-version",
        default=dn,
        metavar="VER",
        help="Override detected GNOME Shell version (e.g. 47).",
    )
    grp.add_argument(
        "--ego-url",
        default=dn,
        metavar="URL",
        help="Custom extensions.gnome.org base URL or mirror.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=__cli_name__,
        description=(
            f"{__app_name__} — Cross-distro GNOME Shell extension manager.\n"
            "Run with no arguments in a terminal to launch the interactive TUI,\n"
            "or use subcommands / --headless for scriptable non-interactive control."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"{__app_name__} {__version__}",
    )
    _add_shared_flags(parser, suppress_defaults=False)

    sub_global = argparse.ArgumentParser(add_help=False)
    _add_shared_flags(sub_global, suppress_defaults=True)

    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    sub.add_parser("tui", parents=[sub_global], help="Launch the interactive terminal UI.")

    p_list = sub.add_parser("list", aliases=["ls"], parents=[sub_global], help="List installed extensions.")
    p_list.add_argument("--enabled", action="store_true", help="Show only enabled extensions.")
    p_list.add_argument("--disabled", action="store_true", help="Show only disabled extensions.")
    p_list.add_argument("--user", action="store_true", help="Show only user-installed extensions.")
    p_list.add_argument("--system", action="store_true", help="Show only system extensions.")
    p_list.add_argument("--errors", action="store_true", help="Show only extensions with errors.")
    p_list.add_argument("--updates", action="store_true", help="Check remote updates and flag outdated items.")
    p_list.add_argument("--filter", default="", metavar="TEXT", help="Filter by name, UUID, or description.")
    p_list.add_argument(
        "--sort",
        choices=("name", "uuid", "state", "scope", "version"),
        default="name",
        help="Sort order (default: name).",
    )

    p_info = sub.add_parser("info", parents=[sub_global], help="Show detailed info for an extension.")
    p_info.add_argument("target", help="Extension UUID (or PK/URL with --remote).")
    p_info.add_argument("--remote", action="store_true", help="Fetch info from extensions.gnome.org.")

    p_en = sub.add_parser("enable", parents=[sub_global], help="Enable one or more extensions.")
    p_en.add_argument("uuids", nargs="*", help="Extension UUID(s).")
    p_en.add_argument("--all", action="store_true", help="Enable all installed extensions.")

    p_dis = sub.add_parser("disable", parents=[sub_global], help="Disable one or more extensions.")
    p_dis.add_argument("uuids", nargs="*", help="Extension UUID(s).")
    p_dis.add_argument("--all", action="store_true", help="Disable all installed extensions.")

    p_tog = sub.add_parser("toggle", parents=[sub_global], help="Toggle one or more extensions.")
    p_tog.add_argument("uuids", nargs="+", help="Extension UUID(s).")

    p_master = sub.add_parser(
        "master",
        parents=[sub_global],
        help="Control GNOME's master user-extensions switch.",
    )
    p_master.add_argument(
        "state",
        nargs="?",
        choices=("on", "off", "toggle", "status"),
        default="status",
        help="Desired state (default: status).",
    )

    p_search = sub.add_parser("search", parents=[sub_global], help="Search extensions.gnome.org.")
    p_search.add_argument("query", nargs="+", help="Search query words.")
    p_search.add_argument(
        "--sort",
        choices=("popularity", "downloads", "recent", "name"),
        default="popularity",
        help="Sort order (default: popularity).",
    )
    p_search.add_argument("--page", type=int, default=1, help="Result page (default: 1).")
    p_search.add_argument("--limit", type=int, default=20, help="Max results to return (default: 20).")
    p_search.add_argument(
        "--all-versions",
        action="store_true",
        help="Include extensions without a matching GNOME Shell version.",
    )

    p_inst = sub.add_parser(
        "install",
        parents=[sub_global],
        help="Install extension(s) by UUID, PK ID, store URL, or local .zip.",
    )
    p_inst.add_argument("targets", nargs="+", help="UUID(s), PK ID(s), URL(s), or local zip path(s).")
    p_inst.add_argument("--enable", action="store_true", help="Enable after installing.")
    p_inst.add_argument("--force", action="store_true", help="Ignore GNOME Shell version mismatch.")
    p_inst.add_argument("--ext-version", default=None, metavar="VER", help="Install specific remote version.")

    p_rm = sub.add_parser(
        "uninstall",
        aliases=["remove", "rm"],
        parents=[sub_global],
        help="Uninstall user extension(s).",
    )
    p_rm.add_argument("uuids", nargs="+", help="Extension UUID(s).")
    p_rm.add_argument("--dry-run", action="store_true", help="Show what would be removed without deleting.")

    p_upd = sub.add_parser(
        "update",
        aliases=["upgrade"],
        parents=[sub_global],
        help="Check or apply updates for user extensions.",
    )
    p_upd.add_argument("uuids", nargs="*", help="Optional specific UUID(s) to update.")
    p_upd.add_argument("--check", "--dry-run", dest="check_only", action="store_true", help="Only check for updates.")
    p_upd.add_argument("--force", action="store_true", help="Ignore GNOME Shell version mismatch.")

    p_prefs = sub.add_parser("prefs", parents=[sub_global], help="Open preferences dialog for an extension.")
    p_prefs.add_argument("uuid", help="Extension UUID.")

    p_errs = sub.add_parser("errors", parents=[sub_global], help="Show extension error logs.")
    p_errs.add_argument("uuid", nargs="?", help="Optional extension UUID.")

    p_exp = sub.add_parser("export", parents=[sub_global], help="Export extension profile JSON.")
    p_exp.add_argument("file", nargs="?", default="-", help="Output file path, or '-' for stdout.")
    p_exp.add_argument("--include-settings", action="store_true", help="Include dconf dump when available.")

    p_imp = sub.add_parser("import", parents=[sub_global], help="Apply a declarative extension profile JSON.")
    p_imp.add_argument("file", help="Profile JSON file path.")
    p_imp.add_argument("--dry-run", action="store_true", help="Preview changes without modifying state.")
    p_imp.add_argument("--install-missing", action="store_true", help="Install missing extensions from store.")
    p_imp.add_argument("--prune", action="store_true", help="Uninstall user extensions not listed in profile.")
    p_imp.add_argument("--force", action="store_true", help="Ignore GNOME Shell version mismatch when installing.")
    p_imp.add_argument("--include-settings", action="store_true", help="Restore dconf extension settings if present.")

    sub.add_parser("doctor", parents=[sub_global], help="Run cross-distro environment diagnostics.")

    p_comp = sub.add_parser("completion", parents=[sub_global], help="Generate shell completion script.")
    p_comp.add_argument("shell", choices=("bash", "zsh", "fish"), help="Target shell.")

    return parser


def _confirm_if_interactive(prompt: str, args: argparse.Namespace) -> bool:
    if args.yes or args.headless or args.json or not sys.stdin.isatty():
        return True
    try:
        answer = input(f"{prompt} [y/N]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return answer in ("y", "yes")


def _emit_actions(results: Sequence[ActionResult], args: argparse.Namespace, color: bool) -> int:
    ok_all = all(r.ok for r in results)
    if args.json:
        payload = results[0].to_dict() if len(results) == 1 else [r.to_dict() for r in results]
        print(dumps_json(payload))
    elif not args.quiet or not ok_all:
        print(format_actions(results, plain=args.plain, color=color))
    return ExitCode.OK if ok_all else ExitCode.ERROR


def _launch_tui(service: HawkTuiService, args: argparse.Namespace) -> int:
    if args.headless:
        raise HawkTuiError(
            "Cannot launch interactive TUI with --headless. Run a subcommand such as `hawktui list`.",
            exit_code=ExitCode.USAGE,
        )
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise HawkTuiError(
            "Interactive TUI requires a terminal (TTY). Use subcommands (e.g. `hawktui list --json`) "
            "or `--headless` for non-interactive usage.",
            exit_code=ExitCode.USAGE,
        )
    from .tui import run_tui

    return run_tui(service, no_color=args.no_color)


def _handle_command(args: argparse.Namespace) -> int:
    if args.command == "completion":
        print(generate_completion(args.shell), end="")
        return ExitCode.OK

    color = should_use_color(no_color=args.no_color or args.plain or args.json)
    service = HawkTuiService(
        backend=args.backend,
        shell_version=args.shell_version,
        ego_url=args.ego_url,
    )

    # No subcommand: launch TUI if interactive TTY and not --headless, else headless list.
    if args.command is None:
        if not args.headless and not args.json and not args.plain and sys.stdin.isatty() and sys.stdout.isatty():
            return _launch_tui(service, args)
        exts = service.list_extensions()
        if args.json:
            print(dumps_json([e.to_dict() for e in exts]))
        else:
            print(format_extensions_table(exts, plain=args.plain, color=color))
        return ExitCode.OK

    cmd = args.command

    if cmd == "tui":
        return _launch_tui(service, args)

    if cmd in ("list", "ls"):
        if args.updates:
            try:
                service.check_updates()
            except HawkTuiError as exc:
                if not args.quiet and not args.json:
                    print(f"Warning: could not check updates: {exc}", file=sys.stderr)
        exts = service.list_extensions(
            enabled_only=args.enabled,
            disabled_only=args.disabled,
            user_only=args.user,
            system_only=args.system,
            errors_only=args.errors,
            updates_only=args.updates,
            sort=args.sort,
            filter_text=args.filter,
        )
        if args.json:
            print(dumps_json([e.to_dict() for e in exts]))
        else:
            print(format_extensions_table(exts, plain=args.plain, color=color))
        return ExitCode.OK

    if cmd == "info":
        if args.remote:
            rem = service.store.resolve_target(args.target, shell_version=service.shell_version)
            if args.json:
                print(dumps_json(rem.to_dict()))
            elif args.plain:
                print(
                    f"uuid\t{rem.uuid}\nname\t{rem.name}\ncreator\t{rem.creator}\n"
                    f"version\t{rem.latest_version or '-'}\ndownloads\t{rem.downloads}\n"
                    f"compatible\t{'true' if rem.compatible else 'false'}\nurl\t{rem.full_url}"
                )
            else:
                pal = Palette(color)
                print(pal.bold(rem.name))
                print(pal.dim("─" * min(72, max(20, len(rem.name)))))
                print(f"  UUID:        {rem.uuid}")
                print(f"  Creator:     {rem.creator or '-'}")
                print(f"  Latest Ver:  {rem.latest_version or '-'}")
                print(f"  Downloads:   {rem.downloads:,}")
                print(f"  Compatible:  {'yes' if rem.compatible else 'no'}")
                print(f"  Shell Vers:  {', '.join(sorted(rem.shell_version_map.keys())) or '-'}")
                print(f"  URL:         {rem.full_url or '-'}")
                if rem.description:
                    print(f"\n  {rem.description.strip()}")
            return ExitCode.OK

        ext = service.get_info(args.target)
        if args.json:
            print(dumps_json(ext.to_dict()))
        else:
            print(format_extension_detail(ext, plain=args.plain, color=color))
        return ExitCode.OK

    if cmd in ("enable", "disable"):
        targets = list(args.uuids)
        if args.all:
            targets = [e.uuid for e in service.list_extensions()]
        if not targets:
            raise HawkTuiError(f"Specify at least one UUID or pass --all.", exit_code=ExitCode.USAGE)
        results = []
        fn = service.enable if cmd == "enable" else service.disable
        for uuid in targets:
            try:
                results.append(fn(uuid))
            except HawkTuiError as exc:
                results.append(ActionResult(action=cmd, target=uuid, ok=False, message=str(exc), backend=service.backend.name))
        return _emit_actions(results, args, color)

    if cmd == "toggle":
        results = []
        for uuid in args.uuids:
            try:
                results.append(service.toggle(uuid))
            except HawkTuiError as exc:
                results.append(ActionResult(action="toggle", target=uuid, ok=False, message=str(exc), backend=service.backend.name))
        return _emit_actions(results, args, color)

    if cmd == "master":
        current = service.get_master_enabled()
        if args.state == "status":
            if args.json:
                print(dumps_json({"master_enabled": current}))
            elif args.plain:
                print("unknown" if current is None else ("on" if current else "off"))
            else:
                pal = Palette(color)
                txt = pal.green("on") if current is True else (pal.red("off") if current is False else pal.dim("unknown"))
                print(f"User extensions master switch: {txt}")
            return ExitCode.OK
        if args.state == "toggle":
            target_state = True if current is None else (not current)
        else:
            target_state = args.state == "on"
        res = service.set_master_enabled(target_state)
        return _emit_actions([res], args, color)

    if cmd == "search":
        query = " ".join(args.query)
        items = service.search(
            query=query,
            sort=args.sort,
            page=args.page,
            limit=args.limit,
            compatible_only=not args.all_versions,
        )
        if args.json:
            print(dumps_json([r.to_dict() for r in items]))
        else:
            print(format_remote_list(items, plain=args.plain, color=color))
        return ExitCode.OK

    if cmd == "install":
        results = []
        last_code = ExitCode.OK
        for target in args.targets:
            try:
                results.append(
                    service.install(
                        target,
                        enable=args.enable,
                        force=args.force,
                        version=args.ext_version,
                    )
                )
            except HawkTuiError as exc:
                last_code = exc.exit_code
                results.append(ActionResult(action="install", target=target, ok=False, message=str(exc), backend="store"))
        rc = _emit_actions(results, args, color)
        return rc if rc == ExitCode.OK else (int(last_code) if len(results) == 1 else rc)

    if cmd in ("uninstall", "remove", "rm"):
        results = []
        for uuid in args.uuids:
            if args.dry_run:
                results.append(
                    ActionResult(
                        action="uninstall",
                        target=uuid,
                        ok=True,
                        message=f"[dry-run] Would uninstall {uuid}.",
                        backend=service.backend.name,
                        changed=False,
                    )
                )
                continue
            if not _confirm_if_interactive(f"Uninstall extension '{uuid}'?", args):
                results.append(
                    ActionResult(
                        action="uninstall",
                        target=uuid,
                        ok=True,
                        message=f"Cancelled uninstall of {uuid}.",
                        backend=service.backend.name,
                        changed=False,
                    )
                )
                continue
            try:
                results.append(service.uninstall(uuid))
            except HawkTuiError as exc:
                results.append(ActionResult(action="uninstall", target=uuid, ok=False, message=str(exc), backend=service.backend.name))
        return _emit_actions(results, args, color)

    if cmd in ("update", "upgrade"):
        if args.check_only:
            updates = service.check_updates()
            if args.uuids:
                want = set(args.uuids)
                updates = [u for u in updates if u.uuid in want]
            if args.json:
                print(dumps_json([u.to_dict() for u in updates]))
            else:
                print(format_updates_table(updates, plain=args.plain, color=color))
            return ExitCode.OK

        results = service.update(uuids=args.uuids or None, force=args.force)
        if not results:
            if args.json:
                print(dumps_json([]))
            elif not args.quiet:
                print(Palette(color).green("All user extensions are up to date."))
            return ExitCode.OK
        return _emit_actions(results, args, color)

    if cmd == "prefs":
        if args.headless or args.json:
            ext = service.get_info(args.uuid)
            payload = {
                "uuid": ext.uuid,
                "has_prefs": ext.has_prefs,
                "settings_schema": ext.settings_schema or None,
                "path": str(ext.path) if ext.path else None,
            }
            if args.json:
                print(dumps_json(payload))
            else:
                print(
                    f"{ext.uuid}\t{'yes' if ext.has_prefs else 'no'}\t{ext.settings_schema or '-'}"
                )
            return ExitCode.OK
        res = service.open_prefs(args.uuid)
        return _emit_actions([res], args, color)

    if cmd == "errors":
        errs = service.get_errors(args.uuid)
        if args.json:
            print(dumps_json(errs))
        else:
            print(format_errors(errs, plain=args.plain, color=color))
        return ExitCode.OK

    if cmd == "export":
        out_path = None if args.file in (None, "-") else Path(args.file).expanduser()
        profile = service.export_profile(out_path=out_path, include_settings=args.include_settings)
        if out_path is None:
            print(dumps_json(profile))
        elif not args.quiet:
            if args.json:
                print(dumps_json({"action": "export", "file": str(out_path), "ok": True, "count": len(profile["extensions"])}))
            else:
                print(Palette(color).green(f"✓ Exported {len(profile['extensions'])} extension(s) to {out_path}"))
        return ExitCode.OK

    if cmd == "import":
        results = service.import_profile(
            Path(args.file).expanduser(),
            dry_run=args.dry_run,
            install_missing=args.install_missing,
            prune=args.prune,
            force=args.force,
            include_settings=args.include_settings,
        )
        if not results:
            if args.json:
                print(dumps_json([]))
            elif not args.quiet:
                print(Palette(color).green("Profile already in sync; no changes needed."))
            return ExitCode.OK
        return _emit_actions(results, args, color)

    if cmd == "doctor":
        report = service.doctor()
        if args.json:
            print(dumps_json(report.to_dict()))
        else:
            print(format_doctor(report, plain=args.plain, color=color))
        return ExitCode.OK

    raise HawkTuiError(f"Unknown command: {cmd}", exit_code=ExitCode.USAGE)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(_handle_command(args))
    except HawkTuiError as exc:
        if getattr(args, "json", False):
            print(dumps_json({"ok": False, "error": str(exc), "exit_code": int(exc.exit_code)}))
        else:
            print(f"hawktui: error: {exc}", file=sys.stderr)
        return int(exc.exit_code)
    except KeyboardInterrupt:
        return 130
