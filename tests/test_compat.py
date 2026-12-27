"""Tests for cross-distro compatibility helpers."""

import tempfile
import unittest
from pathlib import Path

from hawktui.compat import (
    compare_versions,
    detect_distro,
    is_shell_compatible,
    match_shell_version_entry,
    normalize_shell_version,
    parse_os_release,
    shell_version_key,
)


class CompatTests(unittest.TestCase):
    def test_parse_os_release_and_immutable(self):
        with tempfile.TemporaryDirectory() as tmp:
            osr = Path(tmp) / "os-release"
            osr.write_text(
                'NAME="Fedora Linux"\n'
                'ID=fedora\n'
                'VARIANT_ID=silverblue\n'
                'VERSION_ID=41\n'
                'PRETTY_NAME="Fedora Linux 41 (Silverblue)"\n',
                encoding="utf-8",
            )
            parsed = parse_os_release(osr)
            self.assertEqual(parsed["ID"], "fedora")
            distro = detect_distro(osr)
            self.assertEqual(distro.distro_id, "fedora")
            self.assertEqual(distro.version, "41")
            self.assertTrue(distro.is_immutable_hint)

    def test_detect_nixos(self):
        with tempfile.TemporaryDirectory() as tmp:
            osr = Path(tmp) / "os-release"
            osr.write_text('NAME=NixOS\nID=nixos\nVERSION_ID="24.11"\n', encoding="utf-8")
            distro = detect_distro(osr)
            self.assertTrue(distro.is_immutable_hint)
            self.assertEqual(distro.distro_id, "nixos")

    def test_normalize_and_key(self):
        self.assertEqual(normalize_shell_version("GNOME Shell 47.2"), "47.2")
        self.assertEqual(normalize_shell_version("3.38.4"), "3.38.4")
        self.assertEqual(shell_version_key("47.2"), "47")
        self.assertEqual(shell_version_key("40.0"), "40")
        self.assertEqual(shell_version_key("3.38.4"), "3.38")
        self.assertIsNone(normalize_shell_version("no version here"))

    def test_is_shell_compatible(self):
        self.assertTrue(is_shell_compatible("47.2", ["46", "47"]))
        self.assertTrue(is_shell_compatible("47.0", ["47.1"]))
        self.assertFalse(is_shell_compatible("48", ["45", "46", "47"]))
        self.assertTrue(is_shell_compatible("3.38.2", ["3.36", "3.38"]))
        self.assertFalse(is_shell_compatible("3.38.2", ["3.36"]))
        self.assertIsNone(is_shell_compatible(None, ["47"]))

    def test_match_shell_version_entry(self):
        sv_map = {
            "45": {"pk": 100, "version": 10},
            "47": {"pk": 200, "version": 12},
            "47.2": {"pk": 205, "version": 13},
        }
        k, entry = match_shell_version_entry("47.2", sv_map)
        self.assertEqual(k, "47.2")
        self.assertEqual(entry["pk"], 205)

        k2, entry2 = match_shell_version_entry("47.1", sv_map)
        self.assertEqual(k2, "47")
        self.assertEqual(entry2["pk"], 200)

        k3, entry3 = match_shell_version_entry("49", sv_map)
        self.assertIsNone(k3)
        self.assertIsNone(entry3)

    def test_compare_versions(self):
        self.assertEqual(compare_versions("10", "12"), -1)
        self.assertEqual(compare_versions("12", "12"), 0)
        self.assertEqual(compare_versions("15", "12"), 1)
        self.assertEqual(compare_versions("1.2.0", "1.10.0"), -1)


if __name__ == "__main__":
    unittest.main()
