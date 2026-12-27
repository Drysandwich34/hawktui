"""Interactive zero-dependency curses TUI for HawkTui."""

from __future__ import annotations

import curses
import os
import queue
import textwrap
import threading
import time
from pathlib import Path
from typing import Any, Callable, List, Optional, Tuple

from . import __app_name__, __version__
from .compat import detect_distro, get_xdg_config_home
from .models import DoctorReport, Extension, HawkTuiError, RemoteExtension, UpdateInfo
from .service import HawkTuiService

_TABS = ("Installed", "Discover", "Updates", "Doctor")
_FILTER_MODES = ("all", "enabled", "disabled", "user", "system", "updates", "errors")
_INSTALLED_SORTS = ("name", "uuid", "state", "scope", "version")
_DISCOVER_SORTS = ("popularity", "downloads", "recent", "name")
_SPINNER_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")

# Color pair IDs
C_DEFAULT = 0
C_HEADER = 1
C_TAB_ACTIVE = 2
C_TAB_IDLE = 3
C_GREEN = 4
C_RED = 5
C_YELLOW = 6
C_CYAN = 7
C_DIM = 8
C_SELECTED = 9
C_BORDER = 10
C_ACCENT = 11
C_TOAST_OK = 12
C_TOAST_ERR = 13
C_TOAST_WARN = 14


def _clip(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width == 1:
        return "…"
    return text[: width - 1] + "…"


def _fmt_downloads(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


class HawkTuiApp:
    """Stateful curses application controller."""

    def __init__(self, stdscr: "curses._CursesWindow", service: HawkTuiService, no_color: bool = False) -> None:
        self.stdscr = stdscr
        self.service = service
        self.no_color = no_color or (os.environ.get("NO_COLOR") is not None)
        self.distro = detect_distro()
        self.running = True
        self.active_tab = 0

        # Installed tab state
        self.extensions: List[Extension] = []
        self.filtered_exts: List[Extension] = []
        self.installed_idx = 0
        self.installed_scroll = 0
        self.filter_mode_idx = 0
        self.installed_sort_idx = 0
        self.installed_filter = ""
        self.input_mode: Optional[str] = None  # "filter" or "search"
        self.input_buffer = ""

        # Discover tab state
        self.search_query = ""
        self.discover_sort_idx = 0
        self.discover_results: List[RemoteExtension] = []
        self.discover_idx = 0
        self.discover_scroll = 0
        self.discover_searched = False

        # Updates tab state
        self.updates: List[UpdateInfo] = []
        self.updates_idx = 0
        self.updates_scroll = 0
        self.updates_checked = False

        # Doctor tab state
        self.doctor_report: Optional[DoctorReport] = None
        self.doctor_scroll = 0

        # Modals & status
        self.show_help = False
        self.confirm_prompt: Optional[str] = None
        self.confirm_action: Optional[Callable[[], None]] = None
        self.master_enabled: Optional[bool] = None

        self.toast_msg = ""
        self.toast_level = "info"  # info, ok, warn, err
        self.toast_until = 0.0

        # Background jobs
        self.jobs: "queue.Queue[Tuple[str, Any, Optional[str]]]" = queue.Queue()
        self.busy_label: Optional[str] = None
        self.spinner_idx = 0
        self.use_color = False

    def _init_curses(self) -> None:
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        if hasattr(curses, "set_escdelay"):
            try:
                curses.set_escdelay(25)
            except curses.error:
                pass
        self.stdscr.keypad(True)
        self.stdscr.timeout(100)

        if not self.no_color and curses.has_colors():
            try:
                curses.start_color()
                curses.use_default_colors()
                bg = -1
                curses.init_pair(C_HEADER, curses.COLOR_BLACK, curses.COLOR_CYAN)
                curses.init_pair(C_TAB_ACTIVE, curses.COLOR_BLACK, curses.COLOR_WHITE)
                curses.init_pair(C_TAB_IDLE, curses.COLOR_CYAN, bg)
                curses.init_pair(C_GREEN, curses.COLOR_GREEN, bg)
                curses.init_pair(C_RED, curses.COLOR_RED, bg)
                curses.init_pair(C_YELLOW, curses.COLOR_YELLOW, bg)
                curses.init_pair(C_CYAN, curses.COLOR_CYAN, bg)
                curses.init_pair(C_DIM, curses.COLOR_WHITE, bg)
                curses.init_pair(C_SELECTED, curses.COLOR_BLACK, curses.COLOR_CYAN)
                curses.init_pair(C_BORDER, curses.COLOR_CYAN, bg)
                curses.init_pair(C_ACCENT, curses.COLOR_MAGENTA, bg)
                curses.init_pair(C_TOAST_OK, curses.COLOR_GREEN, bg)
                curses.init_pair(C_TOAST_ERR, curses.COLOR_RED, bg)
                curses.init_pair(C_TOAST_WARN, curses.COLOR_YELLOW, bg)
                self.use_color = True
            except curses.error:
                self.use_color = False

    def _attr(self, pair_id: int, extra: int = 0) -> int:
        if self.use_color and pair_id > 0:
            return curses.color_pair(pair_id) | extra
        return extra

    def _addstr(self, y: int, x: int, text: str, attr: int = 0, max_w: Optional[int] = None) -> None:
        h, w = self.stdscr.getmaxyx()
        if y < 0 or y >= h or x >= w:
            return
        if x < 0:
            text = text[-x:]
            x = 0
        avail = w - x
        if max_w is not None:
            avail = min(avail, max_w)
        if avail <= 0:
            return
        # Avoid writing to the bottom-right corner cell which raises curses.error
        if y == h - 1 and x + avail >= w:
            avail = max(0, w - x - 1)
        if avail <= 0:
            return
        safe = text[:avail].replace("\n", " ").replace("\r", "")
        try:
            self.stdscr.addstr(y, x, safe, attr)
        except curses.error:
            pass

    def _draw_box(self, y: int, x: int, h: int, w: int, title: str = "", focused: bool = False) -> None:
        if h < 2 or w < 2:
            return
        border_attr = self._attr(C_BORDER, curses.A_BOLD if focused else curses.A_DIM)
        horiz = "─" * (w - 2)
        self._addstr(y, x, f"╭{horiz}╮", border_attr)
        self._addstr(y + h - 1, x, f"╰{horiz}╯", border_attr)
        for row in range(y + 1, y + h - 1):
            self._addstr(row, x, "│", border_attr)
            self._addstr(row, x + w - 1, "│", border_attr)
        if title and w > 6:
            lbl = _clip(f" {title} ", w - 4)
            t_attr = self._attr(C_CYAN, curses.A_BOLD) if focused else self._attr(C_DIM, curses.A_BOLD)
            self._addstr(y, x + 2, lbl, t_attr)

    def _toast(self, msg: str, level: str = "info", duration: float = 4.0) -> None:
        self.toast_msg = msg
        self.toast_level = level
        self.toast_until = time.monotonic() + duration

    def _run_bg(self, kind: str, label: str, fn: Callable[[], Any]) -> None:
        if self.busy_label:
            self._toast(f"Busy: {self.busy_label}...", "warn", 2.0)
            return
        self.busy_label = label

        def worker() -> None:
            try:
                result = fn()
                self.jobs.put((kind, result, None))
            except Exception as exc:  # noqa: BLE001
                self.jobs.put((kind, None, str(exc)))

        t = threading.Thread(target=worker, daemon=True)
        t.start()

    def _poll_jobs(self) -> None:
        while True:
            try:
                kind, result, err = self.jobs.get_nowait()
            except queue.Empty:
                break
            self.busy_label = None
            if err:
                self._toast(err, "err", 6.0)
                continue
            if kind == "search":
                self.discover_results = result or []
                self.discover_idx = 0
                self.discover_scroll = 0
                self.discover_searched = True
                self._toast(f"Found {len(self.discover_results)} extension(s).", "ok", 3.0)
            elif kind == "check_updates":
                self.updates = result or []
                self.updates_idx = 0
                self.updates_scroll = 0
                self.updates_checked = True
                self.refresh_installed()
                if self.updates:
                    self._toast(f"{len(self.updates)} update(s) available.", "warn", 4.0)
                else:
                    self._toast("All user extensions are up to date.", "ok", 3.0)
            elif kind == "install":
                res, enable_note = result
                self.refresh_installed()
                self.discover_results = self._mark_installed(self.discover_results)
                self._toast(res.message + enable_note, "ok", 5.0)
            elif kind == "update":
                results = result or []
                ok_count = sum(1 for r in results if r.ok)
                fail_count = len(results) - ok_count
                self.refresh_installed()
                self.updates = [u for u in self.updates if u.uuid not in {r.target for r in results if r.ok}]
                self.updates_idx = min(self.updates_idx, max(0, len(self.updates) - 1))
                if fail_count:
                    self._toast(f"Updated {ok_count}, failed {fail_count}.", "warn", 5.0)
                else:
                    self._toast(f"Updated {ok_count} extension(s).", "ok", 4.0)

    def _mark_installed(self, items: List[RemoteExtension]) -> List[RemoteExtension]:
        inst_map = {e.uuid: e for e in self.extensions}
        for r in items:
            local = inst_map.get(r.uuid)
            if local:
                r.installed = True
                r.installed_version = local.display_version
                r.installed_enabled = local.enabled
            else:
                r.installed = False
                r.installed_version = None
                r.installed_enabled = None
        return items

    def refresh_installed(self) -> None:
        mode = _FILTER_MODES[self.filter_mode_idx]
        sort = _INSTALLED_SORTS[self.installed_sort_idx]
        try:
            self.extensions = self.service.list_extensions(sort=sort)
            self.master_enabled = self.service.get_master_enabled()
        except HawkTuiError as exc:
            self._toast(str(exc), "err", 5.0)
            self.extensions = []
        self.filtered_exts = self._apply_installed_filter(self.extensions, mode, self.installed_filter)
        self.installed_idx = min(self.installed_idx, max(0, len(self.filtered_exts) - 1))

    def _apply_installed_filter(self, exts: List[Extension], mode: str, text: str) -> List[Extension]:
        out = exts
        if mode == "enabled":
            out = [e for e in out if e.enabled]
        elif mode == "disabled":
            out = [e for e in out if not e.enabled]
        elif mode == "user":
            out = [e for e in out if e.is_user]
        elif mode == "system":
            out = [e for e in out if e.is_system]
        elif mode == "updates":
            out = [e for e in out if bool(e.update_available)]
        elif mode == "errors":
            out = [e for e in out if e.has_error]
        if text:
            needle = text.strip().lower()
            out = [
                e for e in out
                if needle in e.name.lower() or needle in e.uuid.lower() or needle in e.description.lower()
            ]
        return out

    def refresh_doctor(self) -> None:
        try:
            self.doctor_report = self.service.doctor()
        except HawkTuiError as exc:
            self._toast(str(exc), "err", 5.0)

    def _ensure_scroll(self, idx: int, scroll: int, visible_rows: int) -> int:
        if visible_rows <= 0:
            return 0
        if idx < scroll:
            return idx
        if idx >= scroll + visible_rows:
            return idx - visible_rows + 1
        return scroll

    def run(self) -> int:
        self._init_curses()
        self.refresh_installed()
        self.refresh_doctor()

        while self.running:
            self._poll_jobs()
            if self.busy_label:
                self.spinner_idx = (self.spinner_idx + 1) % len(_SPINNER_FRAMES)
            self.render()
            try:
                ch = self.stdscr.getch()
            except curses.error:
                ch = -1
            if ch != -1:
                self._handle_key(ch)
        return 0

    # ───────────────────────── Rendering ─────────────────────────

    def render(self) -> None:
        self.stdscr.erase()
        h, w = self.stdscr.getmaxyx()
        if h < 14 or w < 52:
            self._addstr(
                h // 2,
                max(0, (w - 30) // 2),
                "Terminal too small (min 52x14)",
                self._attr(C_YELLOW, curses.A_BOLD),
            )
            self.stdscr.refresh()
            return

        self._render_header(w)
        body_y = 2
        body_h = h - 4

        if self.active_tab == 0:
            self._render_installed(body_y, body_h, w)
        elif self.active_tab == 1:
            self._render_discover(body_y, body_h, w)
        elif self.active_tab == 2:
            self._render_updates(body_y, body_h, w)
        elif self.active_tab == 3:
            self._render_doctor(body_y, body_h, w)

        self._render_footer(h, w)

        if self.show_help:
            self._render_help_modal(h, w)
        elif self.confirm_prompt:
            self._render_confirm_modal(h, w)

        self.stdscr.refresh()

    def _render_header(self, w: int) -> None:
        # Row 0: title bar
        self._addstr(0, 0, " " * w, self._attr(C_HEADER, curses.A_BOLD))
        title = f" ◈ {__app_name__} v{__version__} "
        self._addstr(0, 0, title, self._attr(C_HEADER, curses.A_BOLD))

        shell_lbl = f"GNOME {self.service.shell_version}" if self.service.shell_version else "GNOME ?"
        backend_lbl = self.service.backend.name
        master_lbl = "EXT:ON" if self.master_enabled is True else ("EXT:OFF" if self.master_enabled is False else "EXT:?")
        meta = f" {self.distro.name} │ {shell_lbl} │ {backend_lbl} │ {master_lbl} "
        meta_x = max(len(title) + 1, w - len(meta))
        self._addstr(0, meta_x, _clip(meta, w - meta_x), self._attr(C_HEADER, curses.A_BOLD))

        # Row 1: tabs
        x = 1
        for idx, tab_name in enumerate(_TABS):
            badge = ""
            if idx == 0:
                badge = f" ({len(self.extensions)})"
            elif idx == 2 and self.updates:
                badge = f" ({len(self.updates)})"
            lbl = f" [{idx + 1}] {tab_name}{badge} "
            if idx == self.active_tab:
                self._addstr(1, x, lbl, self._attr(C_TAB_ACTIVE, curses.A_BOLD))
            else:
                self._addstr(1, x, lbl, self._attr(C_TAB_IDLE))
            x += len(lbl) + 1

        if self.busy_label:
            spin = _SPINNER_FRAMES[self.spinner_idx]
            busy = f"{spin} {self.busy_label} "
            self._addstr(1, max(x, w - len(busy) - 1), busy, self._attr(C_YELLOW, curses.A_BOLD))

    def _render_installed(self, y: int, h: int, w: int) -> None:
        left_w = max(30, int(w * 0.48))
        right_x = left_w
        right_w = w - left_w

        mode = _FILTER_MODES[self.filter_mode_idx]
        sort = _INSTALLED_SORTS[self.installed_sort_idx]
        list_title = f"Installed [{mode} · sort:{sort}]"
        if self.installed_filter:
            list_title += f" /{self.installed_filter}"
        self._draw_box(y, 0, h, left_w, title=list_title, focused=(self.input_mode != "filter"))

        # Optional inline filter input line
        inner_y = y + 1
        inner_h = h - 2
        if self.input_mode == "filter":
            self._addstr(
                inner_y,
                2,
                _clip(f"Filter: {self.input_buffer}▏", left_w - 4),
                self._attr(C_YELLOW, curses.A_BOLD),
            )
            inner_y += 1
            inner_h -= 1

        self.installed_scroll = self._ensure_scroll(self.installed_idx, self.installed_scroll, inner_h)

        if not self.filtered_exts:
            self._addstr(inner_y + 1, 3, "No matching extensions.", self._attr(C_DIM))
        else:
            for row_i in range(inner_h):
                idx = self.installed_scroll + row_i
                if idx >= len(self.filtered_exts):
                    break
                ext = self.filtered_exts[idx]
                selected = idx == self.installed_idx
                if ext.has_error:
                    dot = "✖"
                    dot_c = C_RED
                elif ext.enabled:
                    dot = "●"
                    dot_c = C_GREEN
                elif ext.state == "UNKNOWN":
                    dot = "?"
                    dot_c = C_DIM
                else:
                    dot = "○"
                    dot_c = C_DIM

                tags = ""
                if ext.update_available:
                    tags += " ▲"
                if ext.is_system:
                    tags += " [sys]"
                avail_name = max(6, left_w - 6 - len(tags))
                line_txt = f" {dot} {_clip(ext.name, avail_name):<{avail_name}}{tags} "
                if selected:
                    self._addstr(inner_y + row_i, 1, _clip(line_txt, left_w - 2).ljust(left_w - 2), self._attr(C_SELECTED, curses.A_BOLD))
                else:
                    self._addstr(inner_y + row_i, 1, " ", 0)
                    self._addstr(inner_y + row_i, 2, dot, self._attr(dot_c, curses.A_BOLD if ext.enabled or ext.has_error else 0))
                    name_attr = self._attr(C_YELLOW) if ext.update_available else (0 if ext.enabled else self._attr(C_DIM))
                    self._addstr(inner_y + row_i, 4, _clip(ext.name, avail_name), name_attr)
                    if tags:
                        tag_attr = self._attr(C_YELLOW, curses.A_BOLD) if "▲" in tags else self._attr(C_CYAN)
                        self._addstr(inner_y + row_i, left_w - 2 - len(tags), tags, tag_attr)

        # Right inspector panel
        self._draw_box(y, right_x, h, right_w, title="Details", focused=False)
        if not self.filtered_exts:
            self._addstr(y + 2, right_x + 2, "Select an extension to inspect.", self._attr(C_DIM))
            return
        ext = self.filtered_exts[self.installed_idx]
        self._render_ext_details(y + 1, right_x + 2, h - 2, right_w - 4, ext)

    def _render_ext_details(self, y: int, x: int, max_h: int, max_w: int, ext: Extension) -> None:
        if max_w < 10 or max_h < 2:
            return
        row = y
        self._addstr(row, x, _clip(ext.name, max_w), self._attr(C_CYAN, curses.A_BOLD))
        row += 1
        self._addstr(row, x, _clip(ext.uuid, max_w), self._attr(C_DIM))
        row += 2

        state_lbl = "ERROR" if ext.has_error else ("ENABLED" if ext.enabled else ext.state)
        state_c = C_RED if ext.has_error else (C_GREEN if ext.enabled else C_DIM)
        compat_lbl = (
            "compatible" if ext.compatible is True else ("incompatible" if ext.compatible is False else "unknown")
        )
        compat_c = C_GREEN if ext.compatible is True else (C_YELLOW if ext.compatible is False else C_DIM)

        fields = [
            ("State", state_lbl, state_c),
            ("Scope", ext.scope, C_CYAN if ext.is_system else C_DEFAULT),
            ("Version", ext.display_version + (f" -> {ext.update_available}" if ext.update_available else ""), C_YELLOW if ext.update_available else C_DEFAULT),
            ("Compat", compat_lbl, compat_c),
            ("Shell", ", ".join(ext.shell_versions) or "-", C_DEFAULT),
            ("Prefs", "yes (press p)" if ext.has_prefs else "no", C_DEFAULT),
        ]
        if ext.settings_schema:
            fields.append(("Schema", ext.settings_schema, C_DEFAULT))
        if ext.path:
            fields.append(("Path", str(ext.path), C_DIM))
        if ext.url:
            fields.append(("URL", ext.url, C_CYAN))

        for label, value, val_c in fields:
            if row >= y + max_h:
                return
            self._addstr(row, x, f"{label:<8}", self._attr(C_DIM, curses.A_BOLD))
            self._addstr(row, x + 8, _clip(value, max(1, max_w - 8)), self._attr(val_c))
            row += 1

        if ext.error and row + 1 < y + max_h:
            row += 1
            self._addstr(row, x, "Error:", self._attr(C_RED, curses.A_BOLD))
            row += 1
            for line in textwrap.wrap(ext.error, max_w):
                if row >= y + max_h:
                    return
                self._addstr(row, x, line, self._attr(C_RED))
                row += 1

        if ext.description and row + 1 < y + max_h:
            row += 1
            self._addstr(row, x, "Description:", self._attr(C_DIM, curses.A_BOLD))
            row += 1
            for para in ext.description.strip().splitlines():
                for line in textwrap.wrap(para, max_w) or [""]:
                    if row >= y + max_h:
                        return
                    self._addstr(row, x, line, 0)
                    row += 1

    def _render_discover(self, y: int, h: int, w: int) -> None:
        # Search bar box (height 3)
        sort_lbl = _DISCOVER_SORTS[self.discover_sort_idx]
        self._draw_box(
            y,
            0,
            3,
            w,
            title=f"Search extensions.gnome.org [sort:{sort_lbl}] (press / to edit, Enter to search)",
            focused=(self.input_mode == "search"),
        )
        display_q = (self.input_buffer + "▏") if self.input_mode == "search" else (self.search_query or "(press / and type query, e.g. 'dash to dock')")
        q_attr = self._attr(C_YELLOW, curses.A_BOLD) if self.input_mode == "search" else (0 if self.search_query else self._attr(C_DIM))
        self._addstr(y + 1, 2, _clip(display_q, w - 4), q_attr)

        list_y = y + 3
        list_h = h - 3
        left_w = max(30, int(w * 0.48))
        right_w = w - left_w

        self._draw_box(list_y, 0, list_h, left_w, title=f"Results ({len(self.discover_results)})", focused=(self.input_mode != "search"))
        self._draw_box(list_y, left_w, list_h, right_w, title="Store Info", focused=False)

        inner_h = list_h - 2
        self.discover_scroll = self._ensure_scroll(self.discover_idx, self.discover_scroll, inner_h)

        if not self.discover_results:
            msg = "No results found." if self.discover_searched else "Press / to search GNOME Extensions."
            self._addstr(list_y + 2, 3, msg, self._attr(C_DIM))
            return

        for row_i in range(inner_h):
            idx = self.discover_scroll + row_i
            if idx >= len(self.discover_results):
                break
            rem = self.discover_results[idx]
            selected = idx == self.discover_idx
            dl = _fmt_downloads(rem.downloads)
            badge = "✓" if rem.installed else ("•" if rem.compatible else "!")
            badge_c = C_GREEN if rem.installed else (C_CYAN if rem.compatible else C_YELLOW)
            avail = max(6, left_w - 6 - len(dl) - 1)
            line_txt = f" {badge} {_clip(rem.name, avail):<{avail}} {dl} "
            if selected:
                self._addstr(list_y + 1 + row_i, 1, _clip(line_txt, left_w - 2).ljust(left_w - 2), self._attr(C_SELECTED, curses.A_BOLD))
            else:
                self._addstr(list_y + 1 + row_i, 2, badge, self._attr(badge_c, curses.A_BOLD))
                self._addstr(list_y + 1 + row_i, 4, _clip(rem.name, avail), 0)
                self._addstr(list_y + 1 + row_i, left_w - 2 - len(dl), dl, self._attr(C_DIM))

        # Detail panel
        rem = self.discover_results[self.discover_idx]
        row = list_y + 1
        dx = left_w + 2
        dw = right_w - 4
        self._addstr(row, dx, _clip(rem.name, dw), self._attr(C_CYAN, curses.A_BOLD))
        row += 1
        self._addstr(row, dx, _clip(rem.uuid, dw), self._attr(C_DIM))
        row += 2

        fields = [
            ("Creator", rem.creator or "-", C_DEFAULT),
            ("Version", rem.latest_version or "-", C_DEFAULT),
            ("Downloads", f"{rem.downloads:,}", C_DEFAULT),
            ("Compat", "compatible" if rem.compatible else "unlisted for shell", C_GREEN if rem.compatible else C_YELLOW),
            ("Installed", f"yes (v{rem.installed_version})" if rem.installed else "no", C_GREEN if rem.installed else C_DIM),
            ("URL", rem.full_url or "-", C_CYAN),
        ]
        for label, value, val_c in fields:
            if row >= list_y + list_h - 1:
                return
            self._addstr(row, dx, f"{label:<10}", self._attr(C_DIM, curses.A_BOLD))
            self._addstr(row, dx + 10, _clip(value, max(1, dw - 10)), self._attr(val_c))
            row += 1

        if rem.description and row + 1 < list_y + list_h - 1:
            row += 1
            self._addstr(row, dx, "Description:", self._attr(C_DIM, curses.A_BOLD))
            row += 1
            for para in rem.description.strip().splitlines():
                for line in textwrap.wrap(para, dw) or [""]:
                    if row >= list_y + list_h - 1:
                        return
                    self._addstr(row, dx, line, 0)
                    row += 1

    def _render_updates(self, y: int, h: int, w: int) -> None:
        self._draw_box(y, 0, h, w, title=f"Available Updates ({len(self.updates)})", focused=True)
        inner_h = h - 2
        if not self.updates:
            msg = (
                "All user extensions are up to date."
                if self.updates_checked
                else "Press 'c' or 'r' to check extensions.gnome.org for updates."
            )
            self._addstr(y + 2, 3, msg, self._attr(C_GREEN if self.updates_checked else C_DIM))
            return

        self.updates_scroll = self._ensure_scroll(self.updates_idx, self.updates_scroll, inner_h)
        for row_i in range(inner_h):
            idx = self.updates_scroll + row_i
            if idx >= len(self.updates):
                break
            upd = self.updates[idx]
            selected = idx == self.updates_idx
            ver_diff = f"{upd.current_version} -> {upd.available_version}"
            line = f" ▲ {upd.name} ({upd.uuid})   {ver_diff}"
            if selected:
                self._addstr(y + 1 + row_i, 1, _clip(line, w - 2).ljust(w - 2), self._attr(C_SELECTED, curses.A_BOLD))
            else:
                self._addstr(y + 1 + row_i, 2, "▲", self._attr(C_YELLOW, curses.A_BOLD))
                self._addstr(y + 1 + row_i, 4, _clip(f"{upd.name} ({upd.uuid})", max(10, w - 24)), 0)
                self._addstr(y + 1 + row_i, max(16, w - len(ver_diff) - 3), ver_diff, self._attr(C_YELLOW))

    def _render_doctor(self, y: int, h: int, w: int) -> None:
        self._draw_box(y, 0, h, w, title="Environment Diagnostics (Doctor)", focused=True)
        if not self.doctor_report:
            self._addstr(y + 2, 3, "Loading diagnostics...", self._attr(C_DIM))
            return
        rep = self.doctor_report
        lines: List[Tuple[str, int]] = [
            (f"Distro / OS:      {rep.distro.pretty_name}", C_DEFAULT),
            (f"Python:           {rep.python_version}", C_DEFAULT),
            (f"Session:          {rep.session_type}  (desktop: {rep.desktop})", C_DEFAULT),
            (f"D-Bus Session:    {'connected' if rep.has_dbus_session else 'unavailable (headless)'}", C_GREEN if rep.has_dbus_session else C_YELLOW),
            (f"GNOME Shell:      {rep.gnome_shell_version or 'not detected'} ({rep.gnome_shell_version_source})", C_GREEN if rep.gnome_shell_version else C_YELLOW),
            (f"Active Backend:   {rep.active_backend}  (available: {', '.join(rep.available_backends)})", C_CYAN),
            (f"Master Toggle:    {'on' if rep.master_enabled is True else ('off' if rep.master_enabled is False else 'unknown')}", C_GREEN if rep.master_enabled else C_YELLOW),
            (f"Extensions:       {rep.installed_count} installed, {rep.enabled_count} enabled, {rep.error_count} errors", C_DEFAULT),
            ("", C_DEFAULT),
            (f"User Dir:         {rep.user_extensions_dir} [{'writable' if rep.user_extensions_dir_writable else 'read-only'}]", C_GREEN if rep.user_extensions_dir_writable else C_RED),
        ]
        for sd in rep.system_extensions_dirs:
            st = f"{sd['count']} ext" if sd["exists"] else "missing"
            lines.append((f"System Dir:       {sd['path']} ({st})", C_DIM))
        lines.append(("", C_DEFAULT))
        lines.append(("Detected Tools:", C_CYAN))
        for name, path in rep.tools.items():
            lines.append((f"  {name:<22} {path or 'not found'}", C_GREEN if path else C_DIM))
        if rep.warnings:
            lines.append(("", C_DEFAULT))
            lines.append(("Warnings:", C_YELLOW))
            for wn in rep.warnings:
                for wl in textwrap.wrap(f"! {wn}", max(20, w - 6)):
                    lines.append((wl, C_YELLOW))
        if rep.notes:
            lines.append(("", C_DEFAULT))
            lines.append(("Notes:", C_CYAN))
            for nt in rep.notes:
                for nl in textwrap.wrap(f"· {nt}", max(20, w - 6)):
                    lines.append((nl, C_DIM))

        inner_h = h - 2
        self.doctor_scroll = max(0, min(self.doctor_scroll, max(0, len(lines) - inner_h)))
        for row_i in range(inner_h):
            idx = self.doctor_scroll + row_i
            if idx >= len(lines):
                break
            text, col = lines[idx]
            self._addstr(y + 1 + row_i, 3, _clip(text, w - 6), self._attr(col))

    def _render_footer(self, h: int, w: int) -> None:
        # Toast line
        toast_y = h - 2
        if self.toast_msg and time.monotonic() < self.toast_until:
            c_map = {"ok": C_TOAST_OK, "err": C_TOAST_ERR, "warn": C_TOAST_WARN, "info": C_CYAN}
            self._addstr(toast_y, 1, _clip(self.toast_msg, w - 2), self._attr(c_map.get(self.toast_level, C_CYAN), curses.A_BOLD))
        elif self.active_tab == 0 and self.installed_filter:
            self._addstr(toast_y, 1, _clip(f"Filter active: '{self.installed_filter}' (Esc or / to clear)", w - 2), self._attr(C_DIM))

        # Key hints bar
        if self.input_mode == "filter":
            hints = " Type to filter  Enter Keep  Esc Clear "
        elif self.input_mode == "search":
            hints = " Type query  Enter Search  Esc Cancel "
        elif self.active_tab == 0:
            hints = " j/k Move  Space Toggle  / Filter  f Mode  s Sort  c Updates  u Update  d Remove  p Prefs  m Master  e Export  ? Help  q Quit "
        elif self.active_tab == 1:
            hints = " / Search  j/k Move  s Sort  i/Enter Install  I Force  Tab Next  ? Help  q Quit "
        elif self.active_tab == 2:
            hints = " j/k Move  c Check  u/Enter Update  U Update All  Tab Next  ? Help  q Quit "
        else:
            hints = " j/k Scroll  r Refresh  Tab Next  ? Help  q Quit "

        self._addstr(h - 1, 0, " " * max(0, w - 1), self._attr(C_HEADER))
        self._addstr(h - 1, 0, _clip(hints, w - 1), self._attr(C_HEADER))

    def _render_help_modal(self, h: int, w: int) -> None:
        mw = min(64, w - 4)
        mh = min(19, h - 4)
        my = (h - mh) // 2
        mx = (w - mw) // 2
        for r in range(my, my + mh):
            self._addstr(r, mx, " " * mw, 0)
        self._draw_box(my, mx, mh, mw, title="HawkTui Keybindings", focused=True)
        entries = [
            ("1–4 / Tab", "Switch tabs (Installed, Discover, Updates, Doctor)"),
            ("j/k or ↑/↓", "Move selection / scroll"),
            ("Space / Enter", "Toggle extension (or install/update)"),
            ("/", "Filter installed list or search store"),
            ("f", "Cycle filter (all/enabled/disabled/user/sys/upd/err)"),
            ("s", "Cycle sort order"),
            ("c / r", "Check updates / refresh view"),
            ("u / U", "Update selected / update all"),
            ("i / I", "Install selected from store / force install"),
            ("d / x", "Uninstall user extension"),
            ("p", "Open extension preferences"),
            ("m", "Toggle master user-extensions switch"),
            ("e", "Export profile JSON to XDG config dir"),
            ("? / q / Esc", "Toggle help / quit / close modal"),
        ]
        for i, (k, desc) in enumerate(entries):
            if my + 2 + i >= my + mh - 1:
                break
            self._addstr(my + 2 + i, mx + 3, f"{k:<15}", self._attr(C_CYAN, curses.A_BOLD))
            self._addstr(my + 2 + i, mx + 18, _clip(desc, mw - 21), 0)

    def _render_confirm_modal(self, h: int, w: int) -> None:
        mw = min(58, w - 4)
        mh = 7
        my = (h - mh) // 2
        mx = (w - mw) // 2
        for r in range(my, my + mh):
            self._addstr(r, mx, " " * mw, 0)
        self._draw_box(my, mx, mh, mw, title="Confirm", focused=True)
        lines = textwrap.wrap(self.confirm_prompt or "", mw - 6)
        for i, line in enumerate(lines[:2]):
            self._addstr(my + 2 + i, mx + 3, line, self._attr(C_YELLOW, curses.A_BOLD))
        self._addstr(my + 5, mx + 3, "[y] Yes    [n / Esc] Cancel", self._attr(C_CYAN))

    # ───────────────────────── Input Handling ─────────────────────────

    def _handle_key(self, ch: int) -> None:
        if self.confirm_prompt:
            if ch in (ord("y"), ord("Y")):
                action = self.confirm_action
                self.confirm_prompt = None
                self.confirm_action = None
                if action:
                    action()
            elif ch in (ord("n"), ord("N"), 27, ord("q")):
                self.confirm_prompt = None
                self.confirm_action = None
                self._toast("Cancelled.", "info", 2.0)
            return

        if self.show_help:
            if ch in (ord("?"), 27, ord("q"), ord(" ")):
                self.show_help = False
            return

        if self.input_mode:
            self._handle_text_input(ch)
            return

        if ch in (ord("q"), ord("Q")):
            self.running = False
            return
        if ch == ord("?"):
            self.show_help = True
            return
        if ch == ord("1"):
            self.active_tab = 0
            return
        if ch == ord("2"):
            self.active_tab = 1
            return
        if ch == ord("3"):
            self.active_tab = 2
            return
        if ch == ord("4"):
            self.active_tab = 3
            self.refresh_doctor()
            return
        if ch == ord("\t"):
            self.active_tab = (self.active_tab + 1) % len(_TABS)
            if self.active_tab == 3:
                self.refresh_doctor()
            return
        if ch == curses.KEY_BTAB:
            self.active_tab = (self.active_tab - 1) % len(_TABS)
            if self.active_tab == 3:
                self.refresh_doctor()
            return
        if ch == ord("m"):
            self._toggle_master()
            return

        if self.active_tab == 0:
            self._handle_installed_key(ch)
        elif self.active_tab == 1:
            self._handle_discover_key(ch)
        elif self.active_tab == 2:
            self._handle_updates_key(ch)
        elif self.active_tab == 3:
            self._handle_doctor_key(ch)

    def _handle_text_input(self, ch: int) -> None:
        if ch == 27:  # Escape
            if self.input_mode == "filter":
                self.installed_filter = ""
                self.filtered_exts = self._apply_installed_filter(
                    self.extensions,
                    _FILTER_MODES[self.filter_mode_idx],
                    self.installed_filter,
                )
                self.installed_idx = 0
            self.input_mode = None
            self.input_buffer = ""
            return
        if ch in (curses.KEY_ENTER, 10, 13):
            mode = self.input_mode
            val = self.input_buffer.strip()
            self.input_mode = None
            self.input_buffer = ""
            if mode == "filter":
                self.installed_filter = val
                self.filtered_exts = self._apply_installed_filter(
                    self.extensions,
                    _FILTER_MODES[self.filter_mode_idx],
                    self.installed_filter,
                )
                self.installed_idx = 0
            elif mode == "search":
                self.search_query = val
                if val:
                    self._start_search()
            return
        if ch in (curses.KEY_BACKSPACE, 127, 8):
            self.input_buffer = self.input_buffer[:-1]
        elif 32 <= ch <= 126:
            self.input_buffer += chr(ch)

        if self.input_mode == "filter":
            self.installed_filter = self.input_buffer
            self.filtered_exts = self._apply_installed_filter(
                self.extensions,
                _FILTER_MODES[self.filter_mode_idx],
                self.installed_filter,
            )
            self.installed_idx = 0

    def _handle_installed_key(self, ch: int) -> None:
        n = len(self.filtered_exts)
        if ch in (ord("j"), curses.KEY_DOWN) and n:
            self.installed_idx = min(n - 1, self.installed_idx + 1)
        elif ch in (ord("k"), curses.KEY_UP) and n:
            self.installed_idx = max(0, self.installed_idx - 1)
        elif ch == ord("g"):
            self.installed_idx = 0
        elif ch == ord("G") and n:
            self.installed_idx = n - 1
        elif ch == ord("/"):
            self.input_mode = "filter"
            self.input_buffer = self.installed_filter
        elif ch == 27 and self.installed_filter:
            self.installed_filter = ""
            self.refresh_installed()
        elif ch == ord("f"):
            self.filter_mode_idx = (self.filter_mode_idx + 1) % len(_FILTER_MODES)
            self.refresh_installed()
        elif ch == ord("s"):
            self.installed_sort_idx = (self.installed_sort_idx + 1) % len(_INSTALLED_SORTS)
            self.refresh_installed()
        elif ch == ord("r"):
            self.refresh_installed()
            self._toast("Refreshed installed extensions.", "info", 2.0)
        elif ch == ord("c"):
            self._start_check_updates()
        elif ch in (ord(" "), ord("\n"), ord("\r"), curses.KEY_ENTER) and n:
            ext = self.filtered_exts[self.installed_idx]
            try:
                res = self.service.toggle(ext.uuid)
                self.refresh_installed()
                self._toast(res.message, "ok", 3.5)
            except HawkTuiError as exc:
                self._toast(str(exc), "err", 5.0)
        elif ch in (ord("d"), ord("x")) and n:
            ext = self.filtered_exts[self.installed_idx]
            if ext.is_system:
                self._toast("Cannot uninstall system extension; disable it instead.", "warn", 4.0)
                return
            self.confirm_prompt = f"Uninstall '{ext.name}' ({ext.uuid})?"
            self.confirm_action = lambda uuid=ext.uuid: self._do_uninstall(uuid)
        elif ch == ord("u") and n:
            ext = self.filtered_exts[self.installed_idx]
            self._start_update([ext.uuid])
        elif ch == ord("U"):
            self._start_update(None)
        elif ch == ord("p") and n:
            ext = self.filtered_exts[self.installed_idx]
            try:
                res = self.service.open_prefs(ext.uuid)
                self._toast(res.message, "ok", 3.0)
            except HawkTuiError as exc:
                self._toast(str(exc), "err", 5.0)
        elif ch == ord("e"):
            out = get_xdg_config_home() / "hawktui" / "profile.json"
            try:
                self.service.export_profile(out_path=out)
                self._toast(f"Exported profile to {out}", "ok", 4.5)
            except HawkTuiError as exc:
                self._toast(str(exc), "err", 5.0)

    def _handle_discover_key(self, ch: int) -> None:
        n = len(self.discover_results)
        if ch == ord("/"):
            self.input_mode = "search"
            self.input_buffer = self.search_query
        elif ch in (ord("j"), curses.KEY_DOWN) and n:
            self.discover_idx = min(n - 1, self.discover_idx + 1)
        elif ch in (ord("k"), curses.KEY_UP) and n:
            self.discover_idx = max(0, self.discover_idx - 1)
        elif ch == ord("s"):
            self.discover_sort_idx = (self.discover_sort_idx + 1) % len(_DISCOVER_SORTS)
            if self.search_query:
                self._start_search()
        elif ch in (ord("i"), ord("\n"), ord("\r"), curses.KEY_ENTER) and n:
            rem = self.discover_results[self.discover_idx]
            self._start_install(rem.uuid, force=False)
        elif ch == ord("I") and n:
            rem = self.discover_results[self.discover_idx]
            self.confirm_prompt = f"Force-install '{rem.name}' ignoring GNOME Shell version check?"
            self.confirm_action = lambda uuid=rem.uuid: self._start_install(uuid, force=True)

    def _handle_updates_key(self, ch: int) -> None:
        n = len(self.updates)
        if ch in (ord("j"), curses.KEY_DOWN) and n:
            self.updates_idx = min(n - 1, self.updates_idx + 1)
        elif ch in (ord("k"), curses.KEY_UP) and n:
            self.updates_idx = max(0, self.updates_idx - 1)
        elif ch in (ord("c"), ord("r")):
            self._start_check_updates()
        elif ch in (ord("u"), ord("\n"), ord("\r"), curses.KEY_ENTER) and n:
            upd = self.updates[self.updates_idx]
            self._start_update([upd.uuid])
        elif ch == ord("U") and n:
            self._start_update([u.uuid for u in self.updates])

    def _handle_doctor_key(self, ch: int) -> None:
        if ch in (ord("j"), curses.KEY_DOWN):
            self.doctor_scroll += 1
        elif ch in (ord("k"), curses.KEY_UP):
            self.doctor_scroll = max(0, self.doctor_scroll - 1)
        elif ch == ord("r"):
            self.service.refresh_backend()
            self.refresh_doctor()
            self._toast("Diagnostics refreshed.", "info", 2.0)

    def _toggle_master(self) -> None:
        want = True if self.master_enabled is None else (not self.master_enabled)
        try:
            res = self.service.set_master_enabled(want)
            self.master_enabled = want
            self._toast(res.message, "ok", 3.5)
        except HawkTuiError as exc:
            self._toast(str(exc), "err", 5.0)

    def _do_uninstall(self, uuid: str) -> None:
        try:
            res = self.service.uninstall(uuid)
            self.refresh_installed()
            self.discover_results = self._mark_installed(self.discover_results)
            self._toast(res.message, "ok", 4.0)
        except HawkTuiError as exc:
            self._toast(str(exc), "err", 5.0)

    def _start_search(self) -> None:
        query = self.search_query
        sort = _DISCOVER_SORTS[self.discover_sort_idx]
        self._run_bg(
            "search",
            f"Searching '{query}'",
            lambda: self.service.search(query=query, sort=sort, limit=30, compatible_only=False),
        )

    def _start_check_updates(self) -> None:
        self._run_bg("check_updates", "Checking updates", self.service.check_updates)

    def _start_install(self, uuid: str, force: bool) -> None:
        def do_it():
            res = self.service.install(uuid, enable=False, force=force)
            return res, ""

        self._run_bg("install", f"Installing {uuid}", do_it)

    def _start_update(self, uuids: Optional[List[str]]) -> None:
        lbl = f"Updating {len(uuids)} extension(s)" if uuids else "Updating all outdated"
        self._run_bg("update", lbl, lambda: self.service.update(uuids=uuids))


def run_tui(service: HawkTuiService, no_color: bool = False) -> int:
    """Launch the interactive curses TUI."""
    return curses.wrapper(lambda stdscr: HawkTuiApp(stdscr, service, no_color=no_color).run())
