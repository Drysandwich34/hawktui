"""Tests for multi-backend GNOME extension management and GVariant parsing."""

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hawktui.backends import (
    FilesystemBackend,
    GSettingsBackend,
    GdbusBackend,
    GnomeExtensionsCLIBackend,
    _format_gvariant_str_list,
    _parse_gnome_extensions_info,
    _parse_gvariant_str_list,
    _split_gvariant_top_entries,
)
from hawktui.models import PermissionDeniedError


def _write_ext(base: Path, uuid: str, name: str, version: int = 1, shell_vers=None, prefs: bool = False):
    ext_dir = base / uuid
    ext_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "uuid": uuid,
        "name": name,
        "description": f"Description for {name}",
        "version": version,
        "shell-version": shell_vers or ["46", "47"],
        "url": f"https://example.org/{uuid}",
    }
    (ext_dir / "metadata.json").write_text(json.dumps(meta), encoding="utf-8")
    if prefs:
        (ext_dir / "prefs.js").write_text("// prefs\n", encoding="utf-8")
    return ext_dir


def _make_fake_bin(bin_dir: Path, name: str, script: str) -> Path:
    path = bin_dir / name
    path.write_text("#!/usr/bin/env python3\n" + script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class BackendParsingTests(unittest.TestCase):
    def test_parse_gvariant_list(self):
        self.assertEqual(_parse_gvariant_str_list("@as []"), [])
        self.assertEqual(_parse_gvariant_str_list("['a@b', 'c@d']"), ["a@b", "c@d"])
        self.assertEqual(_format_gvariant_str_list(["a@b", "c@d"]), "['a@b', 'c@d']")
        self.assertEqual(_format_gvariant_str_list([]), "[]")

    def test_parse_gnome_extensions_info(self):
        sample = """dash-to-dock@micxgx.gmail.com
  Name: Dash to Dock
  Description: A dock for the Gnome Shell.
    Second line of description.
  Path: /home/user/.local/share/gnome-shell/extensions/dash-to-dock@micxgx.gmail.com
  URL: https://micheleg.github.io/dash-to-dock/
  Version: 99
  State: ACTIVE
  Enabled: Yes
"""
        parsed = _parse_gnome_extensions_info(sample)
        self.assertEqual(parsed["uuid"], "dash-to-dock@micxgx.gmail.com")
        self.assertEqual(parsed["name"], "Dash to Dock")
        self.assertEqual(parsed["state"], "ACTIVE")
        self.assertEqual(parsed["version"], "99")
        self.assertIn("Second line", parsed["description"])

    def test_split_gvariant_top_entries(self):
        sample = (
            "({'a@b': {'name': <'Alpha'>, 'state': <double 1.0>, 'type': <double 2.0>}, "
            "'c@d': {'name': <'Gamma'>, 'state': <double 2.0>, 'type': <double 1.0>, 'error': <'boom'>}},)"
        )
        entries = _split_gvariant_top_entries(sample)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0][0], "a@b")
        self.assertEqual(entries[1][0], "c@d")


class BackendIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_home = self.root / "data_home"
        self.sys_data = self.root / "sys_data"
        self.bin_dir = self.root / "bin"
        self.state_file = self.root / "gsettings_state.json"
        self.bin_dir.mkdir()

        self.user_ext = self.data_home / "gnome-shell" / "extensions"
        self.sys_ext = self.sys_data / "gnome-shell" / "extensions"
        _write_ext(self.user_ext, "dock@example", "Dash to Dock", version=10, prefs=True)
        _write_ext(self.user_ext, "blur@example", "Blur My Shell", version=5)
        _write_ext(self.sys_ext, "app@system", "AppIndicator", version=2)

        self.state_file.write_text(
            json.dumps(
                {
                    "enabled-extensions": ["dock@example"],
                    "disabled-extensions": ["blur@example"],
                    "disable-user-extensions": False,
                }
            ),
            encoding="utf-8",
        )

        # Fake gsettings binary
        _make_fake_bin(
            self.bin_dir,
            "gsettings",
            f"""
import json, sys
p = {str(self.state_file)!r}
with open(p) as f:
    st = json.load(f)
cmd, schema, key = sys.argv[1], sys.argv[2], sys.argv[3]
if cmd == "get":
    v = st.get(key)
    if isinstance(v, bool):
        print("true" if v else "false")
    elif isinstance(v, list):
        print("[" + ", ".join(repr(x) for x in v) + "]" if v else "@as []")
elif cmd == "set":
    val = sys.argv[4]
    if val in ("true", "false"):
        st[key] = (val == "true")
    else:
        import ast
        st[key] = ast.literal_eval(val)
    with open(p, "w") as f:
        json.dump(st, f)
""",
        )

        # Fake gnome-extensions binary
        _make_fake_bin(
            self.bin_dir,
            "gnome-extensions",
            """
import sys
args = sys.argv[1:]
if args[0] == "list":
    if "--enabled" in args:
        print("dock@example")
    elif "--system" in args:
        print("app@system")
    elif "--user" in args:
        print("dock@example\\nblur@example")
    elif "--updates" in args:
        print("blur@example")
    else:
        print("dock@example\\nblur@example\\napp@system")
elif args[0] == "info":
    u = args[1]
    state = "ACTIVE" if u == "dock@example" else "INACTIVE"
    print(f"{u}\\n  Name: {u}\\n  State: {state}")
elif args[0] in ("enable", "disable", "uninstall", "reset", "prefs"):
    sys.exit(0)
""",
        )

        # Fake gdbus binary
        _make_fake_bin(
            self.bin_dir,
            "gdbus",
            """
import sys
method = sys.argv[-1]
if "ListExtensions" in method:
    print("({'dock@example': {'name': <'Dash to Dock'>, 'state': <double 1.0>, 'type': <double 2.0>, 'hasPrefs': <true>}, 'blur@example': {'name': <'Blur My Shell'>, 'state': <double 3.0>, 'type': <double 2.0>, 'error': <'TypeError: boom'>}},)")
elif "UserExtensionsEnabled" in method:
    print("(<true>,)")
elif "EnableExtension" in sys.argv:
    print("(true,)")
elif "DisableExtension" in sys.argv:
    print("(true,)")
""",
        )

        self.env = {
            "HOME": str(self.root),
            "XDG_DATA_HOME": str(self.data_home),
            "XDG_DATA_DIRS": str(self.sys_data),
            "PATH": str(self.bin_dir) + os.pathsep + os.environ.get("PATH", ""),
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/fake-bus",
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_gsettings_backend_headless_lifecycle(self):
        with mock.patch.dict(os.environ, self.env, clear=False):
            backend = GSettingsBackend()
            self.assertTrue(backend.is_available())
            exts = {e.uuid: e for e in backend.list_extensions(shell_version="47")}
            self.assertTrue(exts["dock@example"].enabled)
            self.assertFalse(exts["blur@example"].enabled)
            self.assertEqual(exts["app@system"].scope, "system")

            res = backend.enable("blur@example")
            self.assertTrue(res.ok)
            exts2 = {e.uuid: e for e in backend.list_extensions(shell_version="47")}
            self.assertTrue(exts2["blur@example"].enabled)

            backend.disable("dock@example")
            exts3 = {e.uuid: e for e in backend.list_extensions(shell_version="47")}
            self.assertFalse(exts3["dock@example"].enabled)

            backend.set_master_enabled(False)
            self.assertFalse(backend.get_master_enabled())

            with self.assertRaises(PermissionDeniedError):
                backend.uninstall("app@system")

    def test_cli_backend(self):
        with mock.patch.dict(os.environ, self.env, clear=False):
            backend = GnomeExtensionsCLIBackend()
            self.assertTrue(backend.is_available())
            exts = {e.uuid: e for e in backend.list_extensions(shell_version="47")}
            self.assertTrue(exts["dock@example"].enabled)
            self.assertTrue(exts["dock@example"].has_prefs)
            self.assertEqual(exts["blur@example"].update_available, "available")
            self.assertEqual(exts["app@system"].scope, "system")

    def test_gdbus_backend(self):
        with mock.patch.dict(os.environ, self.env, clear=False):
            backend = GdbusBackend()
            self.assertTrue(backend.is_available())
            exts = {e.uuid: e for e in backend.list_extensions(shell_version="47")}
            self.assertTrue(exts["dock@example"].enabled)
            self.assertTrue(exts["blur@example"].has_error)
            self.assertIn("TypeError", exts["blur@example"].error)
            self.assertTrue(backend.get_master_enabled())

    def test_filesystem_backend_fallback(self):
        with mock.patch.dict(os.environ, self.env, clear=False):
            fs = FilesystemBackend()
            exts = {e.uuid: e for e in fs.list_extensions(shell_version="47")}
            self.assertEqual(set(exts.keys()), {"dock@example", "blur@example", "app@system"})
            res = fs.uninstall("blur@example")
            self.assertTrue(res.ok)
            self.assertFalse((self.user_ext / "blur@example").exists())


if __name__ == "__main__":
    unittest.main()
