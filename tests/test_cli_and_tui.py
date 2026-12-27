"""End-to-end tests for the headless CLI, JSON/plain output, profiles, and TUI smoke."""

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hawktui.models import ExitCode
from hawktui.service import HawkTuiService
from hawktui.tui import HawkTuiApp


def _setup_sandbox(root: Path):
    data_home = root / "data_home"
    sys_data = root / "sys_data"
    bin_dir = root / "bin"
    state_file = root / "state.json"
    bin_dir.mkdir(parents=True)

    for scope_dir, uuid, name, ver in (
        (data_home / "gnome-shell" / "extensions", "alpha@ext", "Alpha Ext", 3),
        (data_home / "gnome-shell" / "extensions", "beta@ext", "Beta Ext", 1),
        (sys_data / "gnome-shell" / "extensions", "sys@ext", "System Ext", 9),
    ):
        d = scope_dir / uuid
        d.mkdir(parents=True, exist_ok=True)
        (d / "metadata.json").write_text(
            json.dumps({"uuid": uuid, "name": name, "version": ver, "shell-version": ["47"]}),
            encoding="utf-8",
        )

    state_file.write_text(
        json.dumps(
            {
                "enabled-extensions": ["alpha@ext"],
                "disabled-extensions": ["beta@ext"],
                "disable-user-extensions": False,
            }
        ),
        encoding="utf-8",
    )

    gsettings = bin_dir / "gsettings"
    gsettings.write_text(
        f"""#!{sys.executable}
import ast, json, sys
p = {str(state_file)!r}
with open(p) as f: st = json.load(f)
cmd, schema, key = sys.argv[1], sys.argv[2], sys.argv[3]
if cmd == "get":
    v = st.get(key)
    if isinstance(v, bool): print("true" if v else "false")
    elif isinstance(v, list): print("[" + ", ".join(repr(x) for x in v) + "]" if v else "@as []")
elif cmd == "set":
    val = sys.argv[4]
    st[key] = (val == "true") if val in ("true", "false") else ast.literal_eval(val)
    with open(p, "w") as f: json.dump(st, f)
""",
        encoding="utf-8",
    )
    gsettings.chmod(gsettings.stat().st_mode | stat.S_IXUSR)

    env = os.environ.copy()
    env.update(
        {
            "HOME": str(root),
            "XDG_DATA_HOME": str(data_home),
            "XDG_DATA_DIRS": str(sys_data),
            "XDG_CONFIG_HOME": str(root / "config"),
            "PATH": str(bin_dir),
            "PYTHONPATH": str(Path(__file__).resolve().parent.parent / "src"),
            "HAWKTUI_SHELL_VERSION": "47",
            "DBUS_SESSION_BUS_ADDRESS": "",
        }
    )
    return env


class HeadlessCLITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.env = _setup_sandbox(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "hawktui", *args],
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_no_args_non_tty_falls_back_to_headless_list(self):
        proc = self._run("--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(len(data), 3)
        uuids = {item["uuid"] for item in data}
        self.assertEqual(uuids, {"alpha@ext", "beta@ext", "sys@ext"})

    def test_tui_refuses_headless_flag(self):
        proc = self._run("tui", "--headless")
        self.assertEqual(proc.returncode, ExitCode.USAGE)

    def test_enable_disable_toggle_master_and_plain(self):
        proc = self._run("list", "--enabled", "--plain")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("alpha@ext\tenabled\tuser", proc.stdout)
        self.assertNotIn("beta@ext", proc.stdout)

        proc = self._run("enable", "beta@ext", "--json")
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(json.loads(proc.stdout)["ok"])

        proc = self._run("toggle", "alpha@ext", "--json")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(json.loads(proc.stdout)["action"], "disable")

        proc = self._run("master", "off", "--json")
        self.assertEqual(proc.returncode, 0)
        proc = self._run("master", "status", "--json")
        self.assertFalse(json.loads(proc.stdout)["master_enabled"])

    def test_export_import_profile_and_dry_run(self):
        profile_path = self.root / "profile.json"
        proc = self._run("export", str(profile_path), "--json")
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(profile_path.is_file())

        # Flip state so import has real work to do
        self._run("disable", "alpha@ext")
        self._run("enable", "beta@ext")

        dry = self._run("import", str(profile_path), "--dry-run", "--json")
        self.assertEqual(dry.returncode, 0)
        actions = json.loads(dry.stdout)
        self.assertTrue(any(a["action"] == "enable" and a["target"] == "alpha@ext" for a in actions))
        self.assertTrue(any(a["action"] == "disable" and a["target"] == "beta@ext" for a in actions))

        real = self._run("import", str(profile_path), "--json")
        self.assertEqual(real.returncode, 0)
        enabled = json.loads(self._run("list", "--enabled", "--json").stdout)
        self.assertEqual([e["uuid"] for e in enabled], ["alpha@ext"])

    def test_doctor_and_completions(self):
        doc = self._run("doctor", "--json")
        self.assertEqual(doc.returncode, 0)
        rep = json.loads(doc.stdout)
        self.assertEqual(rep["active_backend"], "gsettings")
        self.assertEqual(rep["gnome_shell_version"], "47")
        for sh in ("bash", "zsh", "fish"):
            c = self._run("completion", sh)
            self.assertEqual(c.returncode, 0)
            self.assertIn("hawktui", c.stdout)


class _FakeWindow:
    def __init__(self, height=28, width=100):
        self.h = height
        self.w = width
        self.calls = []

    def getmaxyx(self):
        return self.h, self.w

    def erase(self):
        self.calls.clear()

    def refresh(self):
        pass

    def keypad(self, flag):
        pass

    def timeout(self, ms):
        pass

    def addstr(self, y, x, text, attr=0):
        self.calls.append((y, x, text))


class TUISmokeTests(unittest.TestCase):
    def test_tui_renders_all_tabs_and_handles_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = _setup_sandbox(Path(tmp))
            with mock.patch.dict(os.environ, env, clear=False):
                svc = HawkTuiService(backend="gsettings", shell_version="47")
                win = _FakeWindow(28, 100)
                app = HawkTuiApp(win, svc, no_color=True)
                app.refresh_installed()
                app.refresh_doctor()

                for tab in (0, 1, 2, 3):
                    app.active_tab = tab
                    app.render()
                    joined = " ".join(c[2] for c in win.calls)
                    self.assertIn("HawkTui", joined)

                # Test tiny resize path never crashes
                win.h, win.w = 10, 40
                app.render()
                self.assertIn("too small", " ".join(c[2] for c in win.calls).lower())

                # Test help modal & quit key
                win.h, win.w = 28, 100
                app._handle_key(ord("?"))
                self.assertTrue(app.show_help)
                app.render()
                self.assertIn("Keybindings", " ".join(c[2] for c in win.calls))
                app._handle_key(ord("?"))
                self.assertFalse(app.show_help)
                app._handle_key(ord("q"))
                self.assertFalse(app.running)


if __name__ == "__main__":
    unittest.main()
