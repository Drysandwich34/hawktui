"""Tests for extensions.gnome.org client, local ZIP install, zip-slip protection, and updates."""

import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.parse
import zipfile
from pathlib import Path
from unittest import mock

from hawktui.models import Extension, IncompatibleError
from hawktui.store import ExtensionStore, install_local_zip


def _build_ext_zip(uuid: str, name: str, version: int, shell_versions, wrap_dir: bool = False) -> bytes:
    buf = io.BytesIO()
    prefix = f"{uuid}/" if wrap_dir else ""
    meta = {
        "uuid": uuid,
        "name": name,
        "description": f"{name} extension",
        "version": version,
        "shell-version": shell_versions,
    }
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(prefix + "metadata.json", json.dumps(meta))
        zf.writestr(prefix + "extension.js", "export default class Ext {}\n")
    return buf.getvalue()


class _FakeHTTPResponse:
    def __init__(self, payload: bytes) -> None:
        self._buf = io.BytesIO(payload)

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _make_fake_urlopen(zip_v2: bytes):
    def fake_urlopen(req, timeout=15):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        method = req.get_method() if hasattr(req, "get_method") else "GET"
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)

        if parsed.path == "/extension-query/":
            data = {
                "extensions": [
                    {
                        "uuid": "cool@example",
                        "name": "Cool Ext",
                        "pk": 42,
                        "creator": "dev",
                        "description": "A cool extension",
                        "link": "/extension/42/cool-ext/",
                        "downloads": 12345,
                        "shell_version_map": {"47": {"pk": 900, "version": 2}},
                    },
                    {
                        "uuid": "old@example",
                        "name": "Old Ext",
                        "pk": 7,
                        "creator": "legacy",
                        "description": "Old GNOME 3 ext",
                        "link": "/extension/7/old-ext/",
                        "downloads": 500,
                        "shell_version_map": {"3.38": {"pk": 100, "version": 1}},
                    },
                ]
            }
            return _FakeHTTPResponse(json.dumps(data).encode("utf-8"))

        if parsed.path == "/extension-info/":
            uuid = qs.get("uuid", [None])[0]
            pk = qs.get("pk", [None])[0]
            if uuid == "cool@example" or pk == "42":
                data = {
                    "uuid": "cool@example",
                    "name": "Cool Ext",
                    "pk": 42,
                    "creator": "dev",
                    "description": "A cool extension",
                    "link": "/extension/42/cool-ext/",
                    "downloads": 12345,
                    "shell_version_map": {"47": {"pk": 900, "version": 2}},
                }
                return _FakeHTTPResponse(json.dumps(data).encode("utf-8"))
            if uuid == "old@example":
                data = {
                    "uuid": "old@example",
                    "name": "Old Ext",
                    "pk": 7,
                    "shell_version_map": {"3.38": {"pk": 100, "version": 1}},
                }
                return _FakeHTTPResponse(json.dumps(data).encode("utf-8"))
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

        if parsed.path.startswith("/download-extension/"):
            return _FakeHTTPResponse(zip_v2)

        if parsed.path == "/update-info/" and method == "POST":
            body = json.loads(req.data.decode("utf-8"))
            resp = {}
            for uuid, info in body.items():
                if uuid == "cool@example" and int(info.get("version", 0)) < 2:
                    resp[uuid] = "upgrade"
            return _FakeHTTPResponse(json.dumps(resp).encode("utf-8"))

        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    return fake_urlopen


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.base_url = "https://mock-ego.invalid"
        self.zip_v2 = _build_ext_zip("cool@example", "Cool Ext", 2, ["46", "47"], wrap_dir=True)
        self.env = {"HOME": str(self.root), "XDG_DATA_HOME": str(self.root / "data")}

    def tearDown(self):
        self.tmp.cleanup()

    def test_search_and_install_from_mock_store(self):
        with mock.patch.dict(os.environ, self.env, clear=False), mock.patch(
            "hawktui.store.urllib.request.urlopen", side_effect=_make_fake_urlopen(self.zip_v2)
        ):
            store = ExtensionStore(base_url=self.base_url)
            results = store.search("cool", shell_version="47", compatible_only=True)
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0].uuid, "cool@example")
            self.assertTrue(results[0].compatible)

            # Install by PK URL
            res, uuid = store.install_remote(
                f"{self.base_url}/extension/42/cool-ext/",
                shell_version="47",
            )
            self.assertTrue(res.ok)
            self.assertEqual(uuid, "cool@example")
            inst_meta = self.root / "data" / "gnome-shell" / "extensions" / "cool@example" / "metadata.json"
            self.assertTrue(inst_meta.is_file())
            self.assertEqual(json.loads(inst_meta.read_text())["version"], 2)

            # Incompatible install should raise without --force
            with self.assertRaises(IncompatibleError):
                store.install_remote("old@example", shell_version="47", force=False)

    def test_check_updates_batch_api(self):
        with mock.patch(
            "hawktui.store.urllib.request.urlopen", side_effect=_make_fake_urlopen(self.zip_v2)
        ):
            store = ExtensionStore(base_url=self.base_url)
            installed = [
                Extension(uuid="cool@example", name="Cool Ext", version="1", scope="user"),
                Extension(uuid="sys@example", name="Sys Ext", version="1", scope="system"),
            ]
            updates = store.check_updates(installed, shell_version="47")
            self.assertEqual(len(updates), 1)
            self.assertEqual(updates[0].uuid, "cool@example")
            self.assertEqual(updates[0].available_version, "2")

    def test_atomic_upgrade_replaces_existing(self):
        with mock.patch.dict(os.environ, self.env, clear=False):
            z1 = self.root / "cool-v1.zip"
            z2 = self.root / "cool-v2.zip"
            z1.write_bytes(_build_ext_zip("cool@example", "Cool Ext", 1, ["47"]))
            z2.write_bytes(self.zip_v2)
            r1, u1 = install_local_zip(z1, shell_version="47")
            self.assertTrue(r1.ok)
            self.assertFalse(r1.details["replaced_existing"])
            r2, u2 = install_local_zip(z2, shell_version="47")
            self.assertTrue(r2.ok)
            self.assertEqual(u1, u2)
            self.assertTrue(r2.details["replaced_existing"])
            meta_path = self.root / "data" / "gnome-shell" / "extensions" / "cool@example" / "metadata.json"
            self.assertEqual(json.loads(meta_path.read_text())["version"], 2)

    def test_zip_slip_rejected(self):
        with mock.patch.dict(os.environ, self.env, clear=False):
            bad_zip = self.root / "evil.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("../escape.txt", "nope")
                zf.writestr("metadata.json", json.dumps({"uuid": "evil@example", "shell-version": ["47"]}))
            with self.assertRaises(IncompatibleError):
                install_local_zip(bad_zip, shell_version="47")


if __name__ == "__main__":
    unittest.main()
